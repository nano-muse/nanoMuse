package io.github.nanomuse.sync

import io.github.nanomuse.chat.chatImageMime
import java.util.UUID

/**
 * What a pull changed locally, for the UI: chats that got rows, and whether any chat row
 * changed. [replied] are the chats that got another device's assistant line — the reply
 * that clears the "kwai is working…" line (C9); [skipped] how many older messages a tail
 * page left on the relay.
 */
data class PullResult(
    val applied: Int,
    val touchedSessions: Set<String>,
    val cursor: Long,
    val replied: Set<String> = emptySet(),
    val skipped: Int = 0,
)

/**
 * The conversation sync of contract C7, apart from Android: a [SyncStore] for the ids, the
 * phone's [LocalChats], and the relay behind [SyncApi]. [ConversationSync] decides *when* to
 * call [push] and [pull]; this class decides *what* goes and what is applied, so the rules can
 * be tested with a fake relay.
 *
 * - Every local chat gets a `cid` the first time a push looks at it; the main chat is `main`.
 * - A push sends the person's messages and each turn's final reply ([Transcript]) that the relay
 *   has not accepted yet, tombstones for rows that are gone (an edit, a regenerate), and the
 *   chats whose title changed. A chat deleted here goes as a tombstone plus `DELETE`.
 * - A pull applies changes in `seq` order: new chats are created, known ones merge by `mid`,
 *   tombstones delete. The first remote `main` is adopted as this phone's main chat.
 * - `main_exists` moves the local main chat under the relay's cid and retries only its
 *   pending messages. A new main cid never reopens previously acknowledged history.
 *
 * Contract C8 (0.1.37) on top: a push is the whole eligible history, oldest first (the first
 * conversation's scripted opening included, see [LocalChats.prelude]); the person's row goes
 * out at send (the caller pushes then — [Transcript] already lets a lone user row through);
 * the main chat is the union of the local rows and the relay's, placed by time, one row per
 * `mid`, this phone's own echoes skipped; pulled side chats are ordinary, continuable chats;
 * rows written elsewhere remember their device for the "From Pixel 8" caption ([captions]).
 *
 * Contract C9 (0.1.38): main first. With [sideChats] off only the main chat
 * goes up and only `scope=main` comes down; side chats stay on the phone, and side rows that
 * arrive anyway are ignored. The first pull of an account — and the one right after the
 * side-chat switch is turned on — asks for the tail (`since=0&tail=300`): the newest rows
 * and their chats, applied as one write, so a fresh sign-in shows the chat at once instead
 * of replaying the account's whole history. Presence rides apart from the data: [working]
 * says a turn started or ended here; the rows this phone did not write are [remoteRows],
 * which no "interrupted — continue" detection may ever treat as this phone's unfinished turn.
 *
 * Contract C10 (0.1.39): the account's conversations only. A mapping remembers the account
 * it was first pushed to or pulled from ([SyncConversation.owner]); a chat with no mapping
 * has no owner. Signed in as B, the push takes B's and the ownerless (which become B's on
 * that push) and never A's; a pull never touches A's; the list the drawer shows leaves A's
 * out ([hidden]). A change of account keeps every mapping — switching back shows A's again —
 * and starts the cursor over; the home conversation follows the account ([ensureAccount]).
 */
class SyncEngine(
    private val store: SyncStore,
    private val chats: LocalChats,
    private val api: SyncApi,
    private val deviceId: String,
    private val account: String,
    private val now: () -> Long = { System.currentTimeMillis() },
    private val newId: () -> String = { UUID.randomUUID().toString() },
    /** Settings → Data controls → "Also sync side chats": per device, on by default (C9). */
    private val sideChats: () -> Boolean = { DEFAULT_SIDE_CHATS },
    /** Multi-device media/screenshot sync: default ON. */
    private val mediaEnabled: () -> Boolean = { true },
    /** The signed-in account is not the last one (C10): the caller drops what it cached of the old one. */
    private val onAccountChanged: suspend () -> Unit = {},
    /** The app logs a failed snapshot and continues with unaffected chats. */
    private val onIncompleteHistory: (IllegalStateException) -> Unit = { throw it },
) {
    private var excluded = emptySet<String>()

    /** The cursor last applied, or null before the first pull of this account. */
    suspend fun cursor(): Long? = store.meta(SyncStore.CURSOR)?.toLongOrNull()

    /** This account's, or nobody's yet. */
    private fun SyncConversation.mine(): Boolean = sessionId !in excluded && (owner == null || owner == account)

    /** The main chat, unless it was synced under another account (then this account has none yet). */
    private suspend fun mainSessionId(): String? =
        chats.mainSessionId()?.takeIf { it !in excluded && store.conversation(it)?.mine() != false }

    /**
     * A different account than the last one (C10): the mappings stay, so switching back finds
     * every chat as it was; the cursor starts over (a fresh tail pull); the home conversation
     * is this account's main chat when the phone has one, else a draft — never the other
     * account's chat; the caller clears what it cached of the old account.
     */
    private suspend fun ensureAccount() {
        excluded = chats.excludedSessions(account)
        val previous = store.meta(SyncStore.ACCOUNT)
        if (previous == account) return
        store.putMeta(SyncStore.ACCOUNT, account)
        store.putMeta(SyncStore.CURSOR, null)
        store.putMeta(SyncStore.SIDE_CURSOR, null)
        val current = chats.mainSessionId()
        if (current != null && (current in excluded || store.conversation(current)?.mine() == false)) {
            val own = store.conversations().firstOrNull { it.kind == "main" && it.owner == account && it.mine() && !it.deleted && chats.session(it.sessionId) != null }
            chats.setMainSession(own?.sessionId)
        }
        // the first sign-in on a fresh store is not a change of account: nothing of anyone else's is cached
        if (previous != null) onAccountChanged()
    }

    /** A sign-in: the account-scoped state is this account's before anything else runs (C10), the switch on or off. */
    suspend fun accountSignedIn() = ensureAccount()

    // ── push ──────────────────────────────────────────────────────────────

    /** Sends what the relay does not have yet. Returns how many changes it accepted. */
    suspend fun push(): Int {
        ensureAccount()
        // adoption first: a phone that never pulled must not seed a second main chat
        if (cursor() == null || (sideChats() && store.meta(SyncStore.CURSOR_SCOPE) != SyncApi.SCOPE_ALL)) pull()
        return pushOnce(retry = true)
    }

    private suspend fun pushOnce(retry: Boolean, missingParents: Set<String> = emptySet()): Int {
        val mainId = mainSessionId()
        val convs = mutableListOf<OutConversation>()
        val msgs = mutableListOf<OutMessage>()
        val pending = mutableListOf<SyncMessage>()
        val titles = mutableMapOf<String, Pair<SyncConversation, String?>>()
        val gone = mutableListOf<SyncMessage>()
        // C10: another account's chats are not pushed into this one — not their rows, not
        // their titles, not their tombstones; they wait, unseen, for that account to sign in
        val allLive = chats.sessions().filter { it.id !in excluded && store.conversation(it.id)?.mine() != false }
        val liveIds = allLive.map { it.id }.toSet()
        val side = sideChats()
        // C9: with side chats off, only the main chat is this phone's business here — a side
        // chat gets no cid, no rows go up, and one synced earlier is left as it is
        val liveSessions = if (side) allLive else allLive.filter { it.id == mainId || store.conversation(it.id)?.kind == "main" }

        for (s in liveSessions) {
            val knownList = store.messages(s.id)
            val pulledIds = knownList.filter { it.device.isNotBlank() }.map { it.messageId }.toSet()
            val rows: List<LocalMessage>
            val local: List<TranscriptItem>
            try {
                rows = chats.messages(s.id)
                local = Transcript.items(rows.filter { it.id !in pulledIds })
            } catch (e: IncompleteHistory) {
                onIncompleteHistory(e)
                continue
            }
            var map = store.conversation(s.id)
            if (map == null) {
                map = SyncConversation(
                    sessionId = s.id,
                    cid = newId(),
                    kind = if (s.id == mainId) "main" else "side",
                    device = deviceId,
                    deviceName = "",
                    pushedTitle = null,
                    pushed = false,
                    owner = account,
                )
                store.putConversation(map)
            } else if (map.owner == null) {
                // a mapping from before C10: the account it goes to now is the one it is of
                map = map.copy(owner = account)
                store.putConversation(map)
            }
            val known = knownList.associateBy { it.messageId }
            val presentIds = rows.map { it.id }.toSet()
            // An explicitly deleted home stays dormant until the person speaks again.
            val replacingHome = map.kind == "main" && map.deleted
            if (replacingHome && local.none { it.role == "user" }) continue
            // the first conversation's scripted opening rides ahead of the rows (C8: the whole history)
            val items = chats.prelude(s.id) + local
            val itemIds = items.map { it.messageId }.toSet()
            val fresh = mutableListOf<SyncMessage>()
            for (item in items) {
                val m = known[item.messageId] ?: SyncMessage(item.messageId, newId(), s.id, pushed = false).also { fresh += it }
                if (m.pushed) continue
                pending += m
                msgs += OutMessage(
                    mid = m.mid, cid = map.cid, role = item.role,
                    text = item.text.take(TEXT_MAX), attachments = item.attachments,
                    createdAt = item.createdAt / 1000,
                )
            }
            store.putMessages(fresh)
            // rows that are gone (edited, regenerated, cut): their mids become tombstones
            for (m in known.values) {
                // A row filtered out of the transcript still exists. Only a physical cut counts.
                if (m.messageId in itemIds || m.messageId in presentIds) continue
                if (!m.pushed) {
                    // never reached the relay: forget it quietly
                    gone += m
                    continue
                }
                gone += m
                msgs += OutMessage(mid = m.mid, cid = map.cid, role = "user", text = "", createdAt = now() / 1000, deleted = true)
            }
            // the main chat has no title of its own on this phone: it is named once, never renamed from here
            val titleChanged = map.kind != "main" && map.pushedTitle != s.title
            // An ordinary append needs no title update. In particular, never replace a new
            // main's title with the old phone's, even when its pending message is newer.
            val restore = map.cid in missingParents && msgs.any { it.cid == map.cid && !it.deleted }
            if (!map.pushed || titleChanged || restore) {
                val title = if (replacingHome || (restore && !titleChanged)) null else s.title
                convs += OutConversation(map.cid, map.kind, title, s.createdAt / 1000, s.updatedAt / 1000)
                // Remember the local name even when recovery intentionally sent a blank
                // header. Only a later user rename should publish a title again.
                titles[map.cid] = map to s.title
            }
        }
        // chats deleted here: a tombstone, then the relay's delete route (side chats only while the switch is on).
        // #1041: NEVER auto-tombstone the permanent `main` home conversation merely because a local
        // session id was swapped or absent during startup/migration; drop the stale local map quietly instead.
        // A filtered session is not a deletion. Check the unfiltered local key before removing mappings.
        val missingMaps = store.conversations().filter { it.mine() && it.sessionId !in liveIds && chats.session(it.sessionId) == null }
        for (staleMain in missingMaps.filter { it.kind == "main" }) detachMissingMain(staleMain)
        val deletedMaps = missingMaps.filter { side && it.kind != "main" }
        for (map in deletedMaps) {
            if (!map.pushed) {
                // the relay never saw it; nothing to tell
                store.removeMessagesOf(map.sessionId)
                store.removeConversation(map.sessionId)
                continue
            }
            if (!map.deleted) store.putConversation(map.copy(deleted = true))
            convs += OutConversation(map.cid, map.kind, map.pushedTitle, now() / 1000, now() / 1000, deleted = true)
        }

        if (convs.isEmpty() && msgs.isEmpty()) return 0

        val preparedMsgs = if (mediaEnabled()) {
            val sessionByCid = store.conversations().associate { it.cid to it.sessionId }
            uploadAttachments(msgs, sessionByCid)
        } else msgs

        var accepted = 0
        val rejected = mutableListOf<Rejection>()
        // The relay caps both arrays independently. Post all parents before their children,
        // sharing the last conversation batch with the first message batch when possible.
        suspend fun send(parents: List<OutConversation>, rows: List<OutMessage>) {
            val r = api.push(deviceId, parents, rows)
            accepted += r.accepted
            rejected += r.rejected
        }
        val parents = convs.chunked(BATCH)
        for (batch in parents.dropLast(1)) send(batch, emptyList())
        // Oldest first across every chat, then the tombstones dated now.
        val ordered = preparedMsgs.sortedBy { it.createdAt }
        val batches = if (ordered.isEmpty()) listOf(emptyList()) else ordered.chunked(BATCH)
        batches.forEachIndexed { i, batch ->
            send(if (i == 0) parents.lastOrNull().orEmpty() else emptyList(), batch)
        }
        val rejectedCids = rejected.filter { it.mid == null }.mapNotNull { it.cid }.toSet()
        val unknown = rejected.filter { it.reason == "unknown_cid" }.mapNotNull { it.mid }.toSet()
        val missing = msgs.filter { !it.deleted && it.mid in unknown && it.cid !in rejectedCids }.map { it.cid }.toSet()
        // A replacement main may have been created after another device cleared the cloud.
        // Only the pending rows of the rejected parent need retrying. Later batches can
        // report unknown_cid for its children instead of repeating main_exists.
        val redirect = rejected.firstOrNull { it.reason == "main_exists" && !it.cidMain.isNullOrBlank() }?.let { clash ->
            val cid = clash.cidMain ?: return@let null
            val local = if (clash.cid == null) store.conversation(mainId.orEmpty()) else store.conversationByCid(clash.cid)
            if (local == null || local.kind != "main" || !local.mine() || local.cid == cid) return@let null
            local to cid
        }

        // what the relay took is pushed; what it refused for good is dropped rather than retried forever
        store.putMessages(pending.map { it.copy(pushed = it.sessionId != redirect?.first?.sessionId && it.mid !in unknown) })
        store.removeMessages(gone.map { it.messageId })
        for ((cid, pair) in titles) {
            if (cid in rejectedCids) continue
            val (map, title) = pair
            store.putConversation(map.copy(pushed = true, pushedTitle = title, deleted = false))
        }
        for (map in deletedMaps) {
            if (!map.pushed) continue
            runCatching { api.deleteConversation(map.cid) }
            store.removeMessagesOf(map.sessionId)
            store.removeConversation(map.sessionId)
        }
        if (redirect != null) rehome(redirect.first, redirect.second, "", "")
        if (retry && (redirect != null || missing.isNotEmpty())) {
            // Another phone could already have started a new main. Adopt it first, then
            // restore only parents still missing. A second refusal stays pending.
            if (missing.isNotEmpty()) pull()
            return accepted + pushOnce(retry = false, missingParents = missing)
        }
        return accepted
    }

    private suspend fun uploadAttachments(messages: List<OutMessage>, sessionByCid: Map<String, String>): List<OutMessage> {
        val uploaded = HashSet<String>()
        return messages.map { m ->
            if (m.deleted || m.attachments.isEmpty()) return@map m
            val sid = sessionByCid[m.cid]
            val enriched = m.attachments.map { a ->
                if (!a.sha256.isNullOrBlank() || a.localPath.isNullOrBlank()) return@map a
                val loaded = runCatching { chats.readMedia(sid, a.localPath) }.getOrNull() ?: return@map a
                val (bytes, inferredMime) = loaded
                val declared = a.mime.takeIf { it.startsWith("image/") || it.startsWith("audio/") || it.startsWith("video/") }
                    ?: inferredMime
                val mime = chatImageMime(bytes, declared)
                if (!mime.startsWith("image/") && !mime.startsWith("audio/") && !mime.startsWith("video/")) {
                    return@map a.copy(size = bytes.size.toLong())
                }
                val sha = sha256Hex(bytes)
                val ok = sha in uploaded || api.uploadBlob(sha, mime, bytes).also { if (it) uploaded += sha }
                if (ok) a.copy(mime = mime, size = bytes.size.toLong(), sha256 = sha) else a.copy(mime = mime, size = bytes.size.toLong())
            }
            m.copy(attachments = enriched)
        }
    }

    private fun sha256Hex(bytes: ByteArray): String =
        java.security.MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }

    /** Change the conversation mapping only. The message IDs and acknowledgements belong to the local chat. */
    private suspend fun rehome(local: SyncConversation, cid: String, device: String, deviceName: String, title: String? = null) {
        store.putConversation(local.copy(cid = cid, kind = "main", device = device, deviceName = deviceName, pushed = true, pushedTitle = title, deleted = false))
    }

    // The local session vanished but the permanent home still exists on the relay. Its
    // old mids would suppress the replacement's tail, including this device's own messages.
    private suspend fun detachMissingMain(known: SyncConversation) {
        store.putMeta(SyncStore.CURSOR, null)
        store.removeMessagesOf(known.sessionId)
        store.removeConversation(known.sessionId)
    }

    // ── pull ──────────────────────────────────────────────────────────────

    // The mapping database is separate from Room's chats. Commit its changes only after the
    // local write succeeds, or a later push could delete a chat or message that never landed.
    private suspend fun <T> applyLocally(block: suspend () -> T): T =
        store.transaction { chats.transaction(block) }

    /**
     * Fetches and applies everything after the stored cursor — or, before there is one, the
     * tail of the scope (C9): the newest [TAIL] messages and their chats, in one page. Each
     * page is written as one transaction.
     */
    suspend fun pull(): PullResult {
        ensureAccount()
        for (known in store.conversations()) {
            if (known.kind == "main" && known.mine() && chats.session(known.sessionId) == null) {
                detachMissingMain(known)
            }
        }
        val scope = if (sideChats()) SyncApi.SCOPE_ALL else SyncApi.SCOPE_MAIN
        // A legacy cursor may predate scope tracking. Like a main-only cursor, it can
        // already have passed older side rows. Adopt the all-chat tail once before pushing.
        val widened = scope == SyncApi.SCOPE_ALL && store.meta(SyncStore.CURSOR_SCOPE) != SyncApi.SCOPE_ALL
        val start = cursor()
        var tail = if (start == null || widened) TAIL else 0
        var cursor = if (tail > 0) 0L else start ?: 0L
        // A tail is only a snapshot. It can omit deletions and even new main turns
        // when a busy side chat fills it. Replay the gap before committing the new cursor.
        val replayFrom = if (widened && start != null) {
            store.meta(SyncStore.SIDE_CURSOR)?.toLongOrNull() ?: start
        } else null
        var applied = 0
        var skipped = 0
        val touched = mutableSetOf<String>()
        val replied = mutableSetOf<String>()
        // #1041: track conversations that started this pull completely empty so a device
        // recovering from a local DB wipe/reinstall restores ALL its own non-deleted messages
        // across every page of the pull (not just the first one).
        val emptyAtPullStart = mutableSetOf<String>()
        while (true) {
            val incoming = api.changes(cursor, PAGE, scope, tail)
            if (sideChats() != (scope == SyncApi.SCOPE_ALL)) break
            val page = if (start == null && tail > 0 && scope == SyncApi.SCOPE_ALL) {
                withMissingHomeTail(incoming)
            } else incoming
            if (sideChats() != (scope == SyncApi.SCOPE_ALL)) break
            skipped += page.skipped
            applied += applyLocally {
                var n = 0
                for (c in page.conversations) {
                    if (applyConversation(c, touched)) n++
                }
                for (conv in store.conversations()) {
                    if (conv.mine() && !conv.deleted && conv.sessionId !in emptyAtPullStart &&
                        store.messages(conv.sessionId).isEmpty() && !chats.hasMessages(conv.sessionId)
                    ) {
                        emptyAtPullStart += conv.sessionId
                    }
                }
                n
            }
            // Download & save blobs one-by-one outside the DB transaction so large pages
            // never hold every blob ByteArray in RAM at once, and reinstall restores own-device media.
            val materialized = if (mediaEnabled()) materializeBlobs(page.messages, emptyAtPullStart) else emptyMap()
            applied += applyLocally {
                var n = 0
                for (m in page.messages) {
                    if (applyMessage(m, touched, replied, materialized[m.mid], emptyAtPullStart)) n++
                }
                n
            }
            if (sideChats() != (scope == SyncApi.SCOPE_ALL)) break
            if (tail > 0 && replayFrom != null && page.cursor > replayFrom) {
                cursor = replayFrom
                tail = 0
                continue
            }
            tail = 0
            cursor = maxOf(cursor, page.cursor)
            store.putMeta(SyncStore.CURSOR, cursor.toString())
            if (scope == SyncApi.SCOPE_ALL) store.putMeta(SyncStore.SIDE_CURSOR, cursor.toString())
            store.putMeta(SyncStore.CURSOR_SCOPE, scope)
            if (!page.more || (page.conversations.isEmpty() && page.messages.isEmpty())) break
        }
        return PullResult(applied, touched, cursor, replied, skipped)
    }

    // On a fresh install the 300 newest rows across all chats can be entirely side
    // messages. The extra main-only request cannot advance the all-scope cursor.
    private suspend fun withMissingHomeTail(page: Changes): Changes {
        if (page.skipped == 0) return page
        val home = page.conversations.firstOrNull { it.kind == "main" && !it.deleted } ?: return page
        if (page.messages.any { it.cid == home.cid && !it.deleted }) return page
        val known = store.conversationByCid(home.cid)
        if (known != null && !known.mine()) return page
        val local = known?.sessionId ?: mainSessionId()
        if (local != null && chats.hasMessages(local)) return page
        val main = api.changes(0L, PAGE, SyncApi.SCOPE_MAIN, TAIL)
        val seen = page.messages.mapTo(mutableSetOf()) { it.mid }
        val extra = main.messages.filter { it.cid == home.cid && it.mid !in seen }
        return page.copy(messages = extra + page.messages, skipped = (page.skipped - extra.size).coerceAtLeast(0))
    }

    private suspend fun applyConversation(c: RemoteConversation, touched: MutableSet<String>): Boolean {
        // C9: side chats are not this phone's business while the switch is off — none should
        // arrive with scope=main; one that does makes no chat here and changes none
        if (c.kind != "main" && !sideChats()) return false
        var known = store.conversationByCid(c.cid)
        // C10: a cid of another account's chat (it cannot happen — cids are per account — but if it did, not ours to change)
        if (known != null && !known.mine()) return false
        if (known != null && known.owner == null) {
            // a mapping from before C10, found again under this account: it is this account's
            known = known.copy(owner = account)
            store.putConversation(known)
        }
        if (c.deleted) {
            if (known == null) return false
            val mainId = mainSessionId()
            if (known.sessionId == mainId) {
                // The home stays, but the relay permanently refuses rows under the old cid.
                // Reserve its replacement locally. A replayed deletion must not clear the
                // next message, and the virtual welcome is not a new message.
                val introIds = chats.prelude(known.sessionId).map { it.messageId }.toSet()
                val remove = store.messages(known.sessionId).filterNot { it.messageId in introIds }
                chats.clearMessages(known.sessionId)
                store.removeMessages(remove.map { it.messageId })
                store.putConversation(known.copy(
                    cid = newId(), device = deviceId, deviceName = "", pushed = false,
                    pushedTitle = chats.session(known.sessionId)?.title, deleted = true,
                ))
            } else {
                chats.deleteSession(known.sessionId)
                store.removeMessagesOf(known.sessionId)
                store.removeConversation(known.sessionId)
            }
            touched += known.sessionId
            return true
        }
        if (known != null) {
            val s = chats.session(known.sessionId) ?: return false // gone here; the next push says so
            // The echo of our own untitled recovery header must not erase the name
            // on this phone or make the next push treat it as an edit.
            if (c.device == deviceId && c.title.isNullOrBlank() && known.pushedTitle != null) return false
            var renamed = false
            if (c.title != known.pushedTitle && c.title != s.title) {
                // another device renamed it
                chats.renameSession(s.id, c.title, maxOf(s.updatedAt, c.updatedAt * 1000))
                touched += s.id
                renamed = true
            }
            if (c.title != known.pushedTitle) store.putConversation(known.copy(pushedTitle = c.title))
            return renamed
        }
        if (c.kind == "main") {
            // C10: a home conversation synced under another account is not this account's
            // main chat — this account's arrives as a new chat and becomes the home
            val mainId = mainSessionId()
            if (mainId != null) {
                val mine = store.conversation(mainId)
                if (mine == null) {
                    // first sight of the account's main chat: ours is it from now on
                    store.putConversation(SyncConversation(mainId, c.cid, "main", c.device, c.deviceName, pushedTitle = c.title, pushed = true, owner = account))
                } else if (mine.cid != c.cid) {
                    rehome(mine, c.cid, c.device, c.deviceName, c.title)
                }
                touched += mainId
                return true
            }
            val id = chats.createSession(c.title, c.createdAt * 1000, c.updatedAt * 1000, main = true)
            store.putConversation(SyncConversation(id, c.cid, "main", c.device, c.deviceName, pushedTitle = c.title, pushed = true, owner = account))
            touched += id
            return true
        }
        val id = chats.createSession(c.title, c.createdAt * 1000, c.updatedAt * 1000, main = false)
        store.putConversation(SyncConversation(id, c.cid, "side", c.device, c.deviceName, pushedTitle = c.title, pushed = true, owner = account))
        touched += id
        return true
    }

    private suspend fun materializeBlobs(
        messages: List<RemoteMessage>,
        emptyAtPullStart: Set<String>,
    ): Map<String, List<Attachment>> {
        val out = HashMap<String, List<Attachment>>()
        val savedBySessionSha = HashMap<Pair<String, String>, SyncedMedia>()
        for (m in messages) {
            if (m.deleted || m.attachments.isEmpty()) continue
            if (m.role != "user" && m.role != "assistant") continue
            if (store.messageByMid(m.mid) != null) continue
            val conv = store.conversationByCid(m.cid) ?: continue
            if (conv.deleted || !conv.mine()) continue
            if (conv.kind != "main" && !sideChats()) continue
            if (m.device == deviceId && conv.sessionId !in emptyAtPullStart) continue
            val updated = m.attachments.map { a ->
                val sha = a.sha256?.takeIf { it.length == 64 } ?: return@map a
                val cacheKey = conv.sessionId to sha
                val cached = savedBySessionSha[cacheKey]
                if (cached != null) return@map a.copy(savedMedia = cached)
                val blob = runCatching { api.downloadBlob(sha) }.getOrNull() ?: return@map a
                val (bytes, downloadedMime) = blob
                val declared = a.mime.takeIf { it.isNotBlank() && it != "application/octet-stream" } ?: downloadedMime
                val mime = chatImageMime(bytes, declared)
                val saved = runCatching { chats.saveMedia(conv.sessionId, a.name, mime, bytes) }.getOrNull()
                if (saved != null) {
                    savedBySessionSha[cacheKey] = saved
                    a.copy(savedMedia = saved)
                } else {
                    a
                }
            }
            out[m.mid] = updated
        }
        return out
    }

    private suspend fun applyMessage(
        m: RemoteMessage,
        touched: MutableSet<String>,
        replied: MutableSet<String>,
        materializedAttachments: List<Attachment>? = null,
        emptyAtPullStart: Set<String> = emptySet(),
    ): Boolean {
        val known = store.messageByMid(m.mid)
        if (m.deleted) {
            if (known == null) return false
            val parent = store.conversation(known.sessionId) ?: return false
            if (!parent.mine() || parent.cid != m.cid) return false
            if (!sideChats() && parent.kind == "side") return false // C9: side chats rest while off
            chats.deleteMessage(known.messageId)
            store.removeMessages(listOf(known.messageId))
            touched += known.sessionId
            return true
        }
        if (known != null) return false // ours, or seen before: never a second row for one mid
        if (m.role != "user" && m.role != "assistant") return false
        val conv = store.conversationByCid(m.cid) ?: return false
        if (conv.deleted || !conv.mine()) return false
        if (conv.kind != "main" && !sideChats()) return false // C9: a side row while the switch is off
        // #1041: ignore own echoes when we already have local history (prevents resurrecting a
        // locally edited/deleted turn), EXCEPT when the local conversation started this pull
        // completely empty (e.g. reinstall/DB reset with the same device id).
        if (m.device == deviceId && conv.sessionId !in emptyAtPullStart) return false
        val materialized = materializedAttachments ?: m.attachments
        // by time among the chat's rows, not at the end (C8)
        val id = chats.insertMessage(conv.sessionId, m.role, m.text, materialized, m.createdAt * 1000)
        store.putMessages(listOf(SyncMessage(id, m.mid, conv.sessionId, pushed = true, device = m.device, deviceName = m.deviceName)))
        touched += conv.sessionId
        if (m.role == "assistant") replied += conv.sessionId
        return true
    }

    // ── the switch and the delete ─────────────────────────────────────────

    /** The person turned the switch: the relay first, then what this phone remembers. */
    suspend fun setEnabled(on: Boolean): SyncState {
        val state = api.setEnabled(on)
        if (on) {
            // the relay's store is empty again: everything of this phone goes out
            ensureAccount()
            store.markAllUnpushed()
            store.putMeta(SyncStore.CURSOR, null)
        }
        return state
    }

    /**
     * "Also sync side chats" was turned on (C9): the next pull starts from zero with the tail
     * of the whole scope — idempotent by `mid` and `cid`, so what is here already stays as it
     * is — and the next push backfills the side chats, oldest first. Turning it off needs
     * nothing here: [sideChats] is read on every push and pull.
     */
    suspend fun sideChatsTurnedOn() {
        ensureAccount()
        store.putMeta(SyncStore.CURSOR_SCOPE, SyncApi.SCOPE_MAIN)
    }

    /** Toggle multi-device media/screenshot sync without disturbing synced text. */
    suspend fun setMediaEnabled(on: Boolean): SyncState = api.setMediaEnabled(on)

    /** "Delete synced conversations": the relay's store goes, the switch and the local chats stay. */
    suspend fun wipe() {
        api.wipe()
    }

    /** The relay's view of the switch and the counts. */
    suspend fun state(): SyncState = api.state()

    // ── presence (C9) ─────────────────────────────────────────────────────

    /**
     * A turn started ([on]) or ended on local chat [sessionId]: the account's other devices
     * hear it. Only for a chat the relay knows; false when nothing was sent. Errors are the
     * caller's to ignore — presence is never retried.
     */
    suspend fun working(sessionId: String, on: Boolean): Boolean {
        val map = store.conversation(sessionId) ?: return false
        if (!map.pushed || map.deleted || !map.mine()) return false
        if (map.kind != "main" && !sideChats()) return false
        api.working(deviceId, map.cid, on)
        return true
    }

    /**
     * The run in local chat [sessionId] moved to a step (relay 0.31): the other devices hear
     * [state] (`working` or `waiting`) and [detail], the step's own words. Same rules and the
     * same best effort as [working]; false when nothing was sent.
     */
    suspend fun step(sessionId: String, state: String, detail: String): Boolean {
        val map = store.conversation(sessionId) ?: return false
        if (!map.pushed || map.deleted || !map.mine()) return false
        if (map.kind != "main" && !sideChats()) return false
        api.working(deviceId, map.cid, state, detail)
        return true
    }

    /** The local chat a relay `cid` stands for, if this phone has it under this account. */
    suspend fun sessionOf(cid: String): String? = store.conversationByCid(cid)?.takeIf { it.mine() }?.sessionId

    /** Which local rows were written on another device, and that device's name — the "From Pixel 8" caption. */
    suspend fun captions(): Map<String, String> = captions(store, deviceId, account)

    /** The local rows another device wrote, and which device (C9: never this phone's unfinished turn). */
    suspend fun remoteRows(): Map<String, String> = remoteRows(store, deviceId, account)

    /** The local chats synced under another account — on the phone, not in this account's list (C10). */
    suspend fun hidden(): Set<String> = hidden(store, account)

    companion object {
        const val DEFAULT_SIDE_CHATS = true

        /** The session ids whose mapping belongs to an account other than [account] (C10); nothing while signed out ([account] null). */
        suspend fun hidden(store: SyncStore, account: String?): Set<String> {
            account ?: return emptySet()
            return store.conversations().filter { it.owner != null && it.owner != account }.map { it.sessionId }.toSet()
        }

        /** Local row id → the id of the device that wrote it, for the rows that came from the account's other devices (C9). */
        suspend fun remoteRows(store: SyncStore, deviceId: String, account: String? = null): Map<String, String> {
            val hidden = hidden(store, account)
            return store.pulledMessages()
                .filter { it.device.isNotBlank() && it.device != deviceId && it.sessionId !in hidden }
                .associate { it.messageId to it.device }
        }

        /**
         * Local row id → the name of the device it came from, for rows pulled from the account's
         * other devices (contract C8: a caption per message, no badge per chat — the main chat
         * is everyone's and a side chat is the same chat everywhere).
         */
        suspend fun captions(store: SyncStore, deviceId: String, account: String? = null): Map<String, String> {
            val hidden = hidden(store, account)
            return store.pulledMessages()
                .filter { it.device.isNotBlank() && it.device != deviceId && it.deviceName.isNotBlank() && it.sessionId !in hidden }
                .associate { it.messageId to it.deviceName }
        }

        /** The relay keeps 16 KB; sending more only to have it cut gains nothing. */
        const val TEXT_MAX = 16_384
        /** The relay's ceiling per POST. */
        const val BATCH = 200
        const val PAGE = 500
        /** The first pull of an account asks for this many of the newest messages (C9). */
        const val TAIL = 300
    }
}
