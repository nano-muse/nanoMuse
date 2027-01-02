package io.github.nanomuse.sync

import android.content.Context
import androidx.room.withTransaction
import com.openminis.app.MinisApp
import com.openminis.app.R
import com.openminis.app.data.db.AppDatabase
import com.openminis.app.data.db.ChatSessionEntity
import com.openminis.app.data.db.MessageEntity
import com.openminis.app.data.repository.ChatRepository
import io.github.nanomuse.home.MainChat
import java.util.UUID

/** A local chat, as much of it as sync needs. Times in milliseconds. */
data class LocalSession(val id: String, val title: String?, val createdAt: Long, val updatedAt: Long)

/** A partial transcript is never evidence of a local edit or deletion. */
internal class IncompleteHistory : IllegalStateException("Incomplete local chat history")

/** The phone's chats as the engine reads and writes them; [RoomChats] on the phone, a map in tests. */
interface LocalChats {
    /** C12 ownership also applies when the sync mapping is stale or predates account tracking. */
    suspend fun excludedSessions(account: String): Set<String> = emptySet()
    suspend fun sessions(): List<LocalSession>
    suspend fun session(id: String): LocalSession?
    /** A complete snapshot in display order, or a failure. */
    suspend fun messages(sessionId: String): List<LocalMessage>
    suspend fun hasMessages(sessionId: String): Boolean = messages(sessionId).isNotEmpty()
    /** The main chat's persisted id; null while the home is still an unsaved draft. */
    suspend fun mainSessionId(): String?
    /**
     * The home conversation changes (contract C10: it follows the account): [id] becomes the
     * main chat; null leaves the home on an unsaved draft until the person writes. In tests,
     * the field.
     */
    suspend fun setMainSession(id: String?)
    /** A chat that arrived from another device; with [main] it becomes the home conversation. Returns its id. */
    suspend fun createSession(title: String?, createdAt: Long, updatedAt: Long, main: Boolean): String
    suspend fun renameSession(id: String, title: String?, updatedAt: Long)
    suspend fun deleteSession(id: String)
    suspend fun clearMessages(sessionId: String)
    /** A message from another device, placed by [createdAt] among the chat's rows. Returns the row id. */
    suspend fun insertMessage(sessionId: String, role: String, text: String, attachments: List<Attachment>, createdAt: Long): String
    suspend fun deleteMessage(id: String)
    /**
     * What the chat showed on the app's own behalf before its first row — the scripted opening
     * of the first conversation, which is never written to the database — so the other devices
     * see that conversation from its first word (contract C8). Empty for every other chat; the
     * ids must be the same on every call, since they are mapped to mids like rows.
     */
    suspend fun prelude(sessionId: String): List<TranscriptItem> = emptyList()
    /**
     * Runs [block] as one write to the chats' database, so a pulled page — three hundred rows
     * on a fresh device (C9) — lands at once instead of three hundred times. In tests, just the block.
     */
    /** Read a local attachment/screenshot file for blob upload (≤ 16 MiB); null if missing or unreadable. */
    suspend fun readMedia(localPath: String): Pair<ByteArray, String>? = null
    /** Session-aware media lookup so `minis://...` and `/var/minis/...` resolve inside the chat's sandbox. */
    suspend fun readMedia(sessionId: String?, localPath: String): Pair<ByteArray, String>? = readMedia(localPath)
    /** Save a downloaded media blob into local session storage for rendering. */
    suspend fun saveMedia(sessionId: String, name: String, mime: String, bytes: ByteArray): SyncedMedia? = null
    suspend fun <T> transaction(block: suspend () -> T): T = block()
}

/** The OpenMinis database, read and written through its own DAO — no schema change, no upstream call that would push again. */
class RoomChats(private val context: Context, private val repo: ChatRepository) : LocalChats {
    private val dao get() = repo.dao
    private val db get() = AppDatabase.getInstance(context).openHelper.writableDatabase

    override suspend fun excludedSessions(account: String): Set<String> {
        check(io.github.nanomuse.account.AccountData.key(context) == account) { "Sync account changed" }
        return SyncDatabase.get(context).dao().owners().filter { it.owner != account }.mapTo(hashSetOf()) { it.sessionId }
    }

    // Routine, goal and feed sessions stay here. The engine applies C12 in both directions.
    override suspend fun sessions(): List<LocalSession> = dao.listSessions().filter { it.source != "scheduled" }.map { it.local() }

    override suspend fun session(id: String): LocalSession? = dao.getSession(id)?.local()

    override suspend fun hasMessages(sessionId: String): Boolean = dao.messageCountForSession(sessionId) > 0

    override suspend fun messages(sessionId: String): List<LocalMessage> {
        // in safe mode the loader answers with no rows; read as "every row is gone" that would tombstone the chat
        check(!com.openminis.app.crash.CrashFrequencyDetector.isSafeMode()) { "safe mode: the chats cannot be read" }
        val rows = ArrayList<LocalMessage>()
        dao.withMessageReadTransaction {
            // The UI reader can skip a row too large for CursorWindow. Compare against an
            // ID-only query in the same snapshot, including any rows beyond a skipped page.
            val remaining = dao.messageIdsForSession(sessionId).toHashSet()
            if (remaining.isEmpty() && dao.getSession(sessionId) == null) throw IncompleteHistory()
            repo.visitMessagePages(sessionId) { page ->
                for (row in page) {
                    if (row.sessionId != sessionId || !remaining.remove(row.id)) throw IncompleteHistory()
                    rows += LocalMessage(row.id, row.sessionId, row.role, row.partsJson, row.createdAt)
                }
            }
            if (remaining.isNotEmpty()) throw IncompleteHistory()
        }
        return rows
    }

    override suspend fun mainSessionId(): String? = MainChat.persisted(context)?.takeIf { dao.getSession(it) != null }

    override suspend fun setMainSession(id: String?) {
        if (id == null) MainChat.clear(context) else MainChat.set(context, id)
    }

    override suspend fun createSession(title: String?, createdAt: Long, updatedAt: Long, main: Boolean): String {
        // a model for the row: the one the newest chat uses, else the first the person has
        val modelId = dao.listSessions().firstOrNull()?.modelId
            ?: (context.applicationContext as? MinisApp)?.providerRepositoryOrNull?.allVisibleEntries()?.firstOrNull()?.model?.id
            ?: "unknown"
        val session = ChatSessionEntity(
            id = UUID.randomUUID().toString(),
            title = title?.takeIf { it.isNotBlank() },
            modelId = modelId,
            createdAt = createdAt,
            updatedAt = updatedAt,
            source = "sync",
        )
        dao.insertSession(session)
        io.github.nanomuse.account.AccountData.claimNow(context, session.id) // C12: the account's, from its first row
        if (main) MainChat.set(context, session.id)
        return session.id
    }

    override suspend fun renameSession(id: String, title: String?, updatedAt: Long) {
        dao.updateSessionTitle(id, title.orEmpty(), updatedAt)
    }

    override suspend fun deleteSession(id: String) {
        io.github.nanomuse.hands.HandsRunMemory.shared.clear(id)
        dao.deleteMessages(id)
        dao.deleteSession(id)
        runCatching { com.openminis.app.data.storage.MediaStore(context).deleteSessionMedia(id) }
        runCatching { java.io.File(context.filesDir, "minis-sessions/$id").deleteRecursively() }
        io.github.nanomuse.guard.Grants.clearSession(id)
    }

    override suspend fun clearMessages(sessionId: String) {
        io.github.nanomuse.hands.HandsRunMemory.shared.clear(sessionId)
        dao.deleteMessages(sessionId)
        dao.updateLastMessage(sessionId, null, System.currentTimeMillis())
    }

    override suspend fun insertMessage(sessionId: String, role: String, text: String, attachments: List<Attachment>, createdAt: Long): String {
        val partsJson = Transcript.partsJson(role, text, attachments) { name ->
            context.getString(R.string.nm_sync_attachment_note, name)
        }
        // in time order: rows that came later move down one place
        val after = db.query("SELECT sort_order FROM messages WHERE session_id = ? AND created_at > ? ORDER BY sort_order ASC LIMIT 1", arrayOf<Any>(sessionId, createdAt))
        val sortOrder = after.use { c -> if (c.moveToFirst()) c.getInt(0) else -1 }
        val order = if (sortOrder >= 0) {
            db.execSQL("UPDATE messages SET sort_order = sort_order + 1 WHERE session_id = ? AND sort_order >= ?", arrayOf<Any>(sessionId, sortOrder))
            sortOrder
        } else {
            dao.nextSortOrder(sessionId)
        }
        val row = MessageEntity(
            id = UUID.randomUUID().toString(),
            sessionId = sessionId,
            role = role,
            partsJson = partsJson,
            createdAt = createdAt,
            sortOrder = order,
        )
        dao.insertMessage(row)
        if (sortOrder < 0) {
            // the newest row: the drawer's preview and order follow it
            val session = dao.getSession(sessionId)
            val stamp = maxOf(createdAt, session?.updatedAt ?: 0L)
            dao.updateLastMessage(sessionId, ChatRepository.extractTextPreview(partsJson), stamp)
        }
        return row.id
    }

    override suspend fun deleteMessage(id: String) {
        db.execSQL("DELETE FROM messages WHERE id = ?", arrayOf(id))
    }

    override suspend fun readMedia(localPath: String): Pair<ByteArray, String>? =
        readMedia(sessionId = null, localPath = localPath)

    override suspend fun readMedia(sessionId: String?, localPath: String): Pair<ByteArray, String>? {
        val file = resolveLocalMediaFile(sessionId, localPath) ?: return null
        if (!file.exists() || !file.isFile) return null
        val len = file.length()
        if (len <= 0L || len > MAX_SYNC_MEDIA_BYTES) return null
        val bytes = runCatching { file.readBytes() }.getOrNull() ?: return null
        return bytes to Transcript.inferMime(file.name)
    }

    private fun resolveLocalMediaFile(sessionId: String?, rawPath: String): java.io.File? {
        val trimmed = rawPath.trim().substringBefore('?').substringBefore('#')
        if (trimmed.isEmpty()) return null
        val store = com.openminis.app.data.storage.MediaStore(context)
        fun lookupSandbox(linuxPath: String): java.io.File? =
            (if (!sessionId.isNullOrBlank()) {
                com.openminis.app.sandbox.PRootKernel.resolveSessionHostPath(sessionId, linuxPath, context)
            } else null)?.takeIf { it.isFile }
                ?: com.openminis.app.sandbox.PRootKernel.resolveHostPath(linuxPath)?.takeIf { it.isFile }

        return when {
            trimmed.startsWith("minis://") -> {
                val stripped = trimmed.removePrefix("minis://")
                val decoded = runCatching { java.net.URLDecoder.decode(stripped, "UTF-8") }.getOrDefault(stripped)
                val candidates = listOf(decoded, stripped).distinct()
                candidates.firstNotNullOfOrNull { cand ->
                    val linuxPath = if (cand.startsWith("/")) cand else "/var/minis/$cand"
                    lookupSandbox(linuxPath)
                }
            }
            trimmed.startsWith("file://") -> {
                val path = runCatching { java.net.URLDecoder.decode(trimmed.removePrefix("file://"), "UTF-8") }
                    .getOrDefault(trimmed.removePrefix("file://"))
                java.io.File(path).takeIf { it.isFile }
            }
            trimmed.startsWith("/var/minis/") -> {
                lookupSandbox(trimmed) ?: java.io.File(trimmed).takeIf { it.isFile }
            }
            trimmed.startsWith("/") -> java.io.File(trimmed).takeIf { it.isFile }
            else -> java.io.File(store.mediaBaseDir, trimmed).takeIf { it.isFile }
        }
    }

    override suspend fun saveMedia(sessionId: String, name: String, mime: String, bytes: ByteArray): SyncedMedia? {
        if (bytes.isEmpty() || bytes.size > MAX_SYNC_MEDIA_BYTES) return null
        val store = com.openminis.app.data.storage.MediaStore(context)
        val ref = runCatching { store.saveMedia(bytes, mime, sessionId, name) }.getOrNull() ?: return null
        val hostPath = java.io.File(store.mediaBaseDir, ref.relativePath).absolutePath
        return SyncedMedia(ref.id, ref.relativePath, hostPath, name, mime)
    }

    override suspend fun <T> transaction(block: suspend () -> T): T =
        AppDatabase.getInstance(context).withTransaction { block() }

    companion object {
        private const val MAX_SYNC_MEDIA_BYTES = 16 * 1024 * 1024
    }

    // the first conversation's opening ("what should I call you?") lives in the view model only;
    // it goes out as one assistant line dated just before the chat, under a fixed id
    override suspend fun prelude(sessionId: String): List<TranscriptItem> {
        val intro = io.github.nanomuse.onboarding.FirstConversation.introOf(context, sessionId) ?: return emptyList()
        val at = dao.getSession(sessionId)?.createdAt ?: return emptyList()
        return listOf(TranscriptItem("nm-intro:$sessionId", "assistant", intro, emptyList(), at - 1000))
    }

    // a blank title and none are the same thing to the relay
    private fun ChatSessionEntity.local() = LocalSession(id, title?.takeIf { it.isNotBlank() }, createdAt, updatedAt)
}
