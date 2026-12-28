package io.github.nanomuse.sync

import android.content.Context
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.ProcessLifecycleOwner
import com.openminis.app.agent.SoulFile
import com.openminis.app.agent.SoulMDParser
import com.openminis.app.agent.SoulMetadata
import com.openminis.app.agent.SoulStore
import com.openminis.app.logging.AppLogger
import io.github.nanomuse.cloud.NanoMuseCloud
import io.github.nanomuse.hub.Hub
import io.github.nanomuse.sysfiles.SystemFiles
import java.io.File
import java.security.MessageDigest
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import org.json.JSONObject

/**
 * Multi-device sync for living Markdown documents (`SOUL.md`, `USER.md`, `GLOBAL.md` <-> `memory`)
 * via nanoMuse Cloud `/v1/me/docs` and Hub `{"type": "docs"}` frames.
 *
 * `SOUL.md` syncs ONLY its Markdown body so local YAML frontmatter (`icon` data URLs, `name`,
 * `style`, `lang`) is preserved cleanly across devices (`name` and face already sync via
 * [io.github.nanomuse.cloud.ProfileSync]).
 */
object DocsSync {
    private const val TAG = "DocsSync"
    private const val PREFS = "nanomuse_docs_sync"
    private const val KEY_SINCE_REV = "since_rev"
    private const val PUSH_DELAY_MS = 1_800L
    private val SYNCED_NAMES = listOf("soul", "user", "memory")
    private val BULLET_RE = Regex("^\\s*(?:[-*•]|\\d+[.)])\\s+(.*)$")

    private val defaultSoulBody: String by lazy {
        SoulMDParser.parse(SoulStore.DEFAULT_CONTENT).body.trim()
    }

    private val worker = Executors.newSingleThreadScheduledExecutor { r ->
        Thread(r, "nm-docs-sync").apply { isDaemon = true }
    }
    private val pendingPushes = ConcurrentHashMap<String, ScheduledFuture<*>>()
    @Volatile private var app: Context? = null
    @Volatile private var applying = false
    @Volatile private var unsupported = false

    private fun prefs(context: Context) = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun init(context: Context) {
        app = context.applicationContext
        pullSoon(context)
        ProcessLifecycleOwner.get().lifecycle.addObserver(
            LifecycleEventObserver { _, event ->
                if (event == Lifecycle.Event.ON_START) pullSoon(context)
            },
        )
    }

    fun forget(context: Context) {
        for (f in pendingPushes.values) f.cancel(false)
        pendingPushes.clear()
        unsupported = false
        prefs(context).edit().clear().apply()
    }

    fun onFrame(context: Context, frame: JSONObject) {
        val device = frame.optString("device", "")
        if (device.isNotBlank() && device == Hub.deviceId(context)) return
        val rev = frame.optInt("rev", 0)
        val seen = prefs(context).getInt(KEY_SINCE_REV, 0)
        if (rev > 0 && rev <= seen) return
        pullSoon(context)
    }

    fun pullSoon(context: Context) {
        val ctx = context.applicationContext
        app = ctx
        if (unsupported || !NanoMuseCloud.isSignedIn(ctx)) return
        val expected = NanoMuseCloud.account(ctx)?.accountId ?: return
        worker.execute {
            if (NanoMuseCloud.signedIn.value == false || NanoMuseCloud.account(ctx)?.accountId != expected) return@execute
            runCatching { syncAllBlocking(ctx) }
                .onFailure { AppLogger.warning(TAG, "syncAll failed: ${it.message}") }
        }
    }

    fun changed(docName: String) {
        if (applying || unsupported || docName !in SYNCED_NAMES) return
        val ctx = app ?: return
        if (!NanoMuseCloud.isSignedIn(ctx)) return
        pendingPushes.remove(docName)?.cancel(false)
        val future = worker.schedule(
            {
                pendingPushes.remove(docName)
                runCatching { pushDocBlocking(ctx, docName) }
                    .onFailure { AppLogger.warning(TAG, "push $docName failed: ${it.message}") }
            },
            PUSH_DELAY_MS,
            TimeUnit.MILLISECONDS,
        )
        pendingPushes[docName] = future
    }

    private fun syncAllBlocking(context: Context) {
        val expectedAccount = NanoMuseCloud.account(context)?.accountId?.takeIf { it.isNotBlank() } ?: return
        if (unsupported || !NanoMuseCloud.isSignedIn(context)) return
        val pulled = pullBlocking(context, force = true)
        if (!pulled) return
        if (NanoMuseCloud.account(context)?.accountId != expectedAccount) return
        val p = prefs(context)
        for (name in SYNCED_NAMES) {
            if (NanoMuseCloud.account(context)?.accountId != expectedAccount) return
            val local = readLocal(context, name) ?: continue
            if (local.untouched || local.text.isBlank()) continue
            val hash = sha256Hex(local.text)
            if (p.getString("hash_$name", "") == hash && p.getInt("rev_$name", 0) > 0) continue
            pushDocBlocking(context, name)
        }
    }

    private fun pullBlocking(context: Context, force: Boolean): Boolean {
        val expectedAccount = NanoMuseCloud.account(context)?.accountId?.takeIf { it.isNotBlank() } ?: return false
        val p = prefs(context)
        val since = if (force) 0 else p.getInt(KEY_SINCE_REV, 0)
        val reply = try {
            NanoMuseCloud.docs(context, sinceRev = since, meta = false)
        } catch (e: NanoMuseCloud.CloudException) {
            if (NanoMuseCloud.account(context)?.accountId != expectedAccount) return false
            if (e.status == 404 || e.status == 405) {
                unsupported = true
                AppLogger.info(TAG, "relay does not expose /v1/me/docs yet; skipping")
                return false
            }
            throw e
        }
        // Guard against account switch or sign-out while the network call was in flight.
        if (NanoMuseCloud.account(context)?.accountId != expectedAccount) return false
        val rev = reply.optInt("rev", 0)
        if (rev > p.getInt(KEY_SINCE_REV, 0)) {
            p.edit().putInt(KEY_SINCE_REV, rev).apply()
        }
        val arr = reply.optJSONArray("docs") ?: return true
        for (i in 0 until arr.length()) {
            if (NanoMuseCloud.account(context)?.accountId != expectedAccount) return false
            val item = arr.optJSONObject(i) ?: continue
            val name = item.optString("name", "")
            if (name !in SYNCED_NAMES || !item.has("content")) continue
            val remoteText = item.optString("content", "")
            val remoteRev = item.optInt("rev", 0)
            val remoteSha = item.optString("sha256", "").ifBlank { sha256Hex(remoteText) }
            val remoteMs = (item.optDouble("updated_at", 0.0) * 1000.0).toLong()
            p.edit().putInt("rev_$name", remoteRev).apply()

            val local = readLocal(context, name)
            val localHash = if (local == null || local.untouched) "" else sha256Hex(local.text)
            if (localHash == remoteSha) {
                p.edit().putString("hash_$name", remoteSha).apply()
                continue
            }
            val lastSyncedHash = p.getString("hash_$name", "")
            if (name == "memory" && local != null && !local.untouched && local.text.isNotBlank() && lastSyncedHash != localHash) {
                val merged = mergeMemoryMarkdown(local.text, remoteText)
                writeLocal(context, "memory", merged)
                p.edit().putString("hash_memory", remoteSha).apply()
                continue
            }
            if (local != null && !local.untouched && local.updatedAtMs > remoteMs &&
                (lastSyncedHash.isNullOrEmpty() || lastSyncedHash != localHash)
            ) {
                // Newer unsynced local file (first sync or offline edit): keep local so syncAll pushes it against remoteRev.
                continue
            }
            writeLocal(context, name, remoteText)
            val written = readLocal(context, name)?.text ?: remoteText
            p.edit().putString("hash_$name", sha256Hex(written)).apply()
        }
        return true
    }

    private fun pushDocBlocking(context: Context, name: String) {
        val expectedAccount = NanoMuseCloud.account(context)?.accountId?.takeIf { it.isNotBlank() } ?: return
        if (unsupported || !NanoMuseCloud.isSignedIn(context)) return
        val local = readLocal(context, name) ?: return
        if (local.untouched || local.text.isBlank()) return
        val p = prefs(context)
        val hash = sha256Hex(local.text)
        val baseRev = p.getInt("rev_$name", -1)
        if (p.getString("hash_$name", "") == hash && baseRev > 0) return
        if (p.getString("too_large_hash_$name", "") == hash) return

        val body = JSONObject().apply {
            put("content", local.text)
            put("device", Hub.deviceId(context))
            if (baseRev >= 0) put("base_rev", baseRev)
        }
        try {
            val saved = NanoMuseCloud.putDoc(context, name, body)
            if (NanoMuseCloud.account(context)?.accountId != expectedAccount) return
            p.edit().remove("too_large_hash_$name").apply()
            recordSaved(p, name, saved, hash)
        } catch (e: NanoMuseCloud.CloudException) {
            if (NanoMuseCloud.account(context)?.accountId != expectedAccount) return
            if (e.status == 404 || e.status == 405) {
                unsupported = true
                return
            }
            if (e.status == 413 || e.code == "too_large") {
                p.edit().putString("too_large_hash_$name", hash).apply()
                AppLogger.warning(TAG, "skipped $name sync: exceeds relay size limit until edited")
                return
            }
            if (e.status == 400 && e.code == "no_secrets_in_docs") {
                AppLogger.warning(TAG, "skipped $name sync: secret-like token detected")
                return
            }
            if (e.status == 409 && e.code == "doc_conflict") {
                val current = e.currentDoc ?: return
                val remoteRev = current.optInt("rev", 0)
                val remoteText = current.optString("content", "")
                val remoteMs = (current.optDouble("updated_at", 0.0) * 1000.0).toLong()
                p.edit().putInt("rev_$name", remoteRev).apply()
                if (remoteRev > p.getInt(KEY_SINCE_REV, 0)) p.edit().putInt(KEY_SINCE_REV, remoteRev).apply()

                if (name == "memory") {
                    val merged = mergeMemoryMarkdown(local.text, remoteText)
                    writeLocal(context, "memory", merged)
                    val retry = JSONObject().apply {
                        put("content", merged)
                        put("device", Hub.deviceId(context))
                        put("base_rev", remoteRev)
                    }
                    val saved = NanoMuseCloud.putDoc(context, "memory", retry)
                    recordSaved(p, "memory", saved, sha256Hex(merged))
                } else if (remoteMs >= local.updatedAtMs) {
                    writeLocal(context, name, remoteText)
                    val written = readLocal(context, name)?.text ?: remoteText
                    p.edit().putString("hash_$name", sha256Hex(written)).apply()
                } else {
                    val retry = JSONObject().apply {
                        put("content", local.text)
                        put("device", Hub.deviceId(context))
                        put("base_rev", remoteRev)
                    }
                    val saved = NanoMuseCloud.putDoc(context, name, retry)
                    recordSaved(p, name, saved, hash)
                }
                return
            }
            throw e
        }
    }

    private fun recordSaved(p: android.content.SharedPreferences, name: String, saved: JSONObject, fallbackHash: String) {
        val rev = saved.optInt("rev", 0)
        val sha = saved.optString("sha256", "").ifBlank { fallbackHash }
        val edit = p.edit().putInt("rev_$name", rev).putString("hash_$name", sha)
        if (rev > p.getInt(KEY_SINCE_REV, 0)) edit.putInt(KEY_SINCE_REV, rev)
        edit.apply()
    }

    private data class LocalDoc(val text: String, val updatedAtMs: Long, val untouched: Boolean)

    private fun readLocal(context: Context, name: String): LocalDoc? {
        return when (name) {
            "soul" -> {
                val file = SystemFiles.SOUL.file(context)
                if (!file.exists()) return LocalDoc("", 0L, untouched = true)
                val parsed = SoulStore.load(context) ?: return null
                val body = parsed.body.replace("\r\n", "\n").trim()
                val untouched = body.isEmpty() || body == defaultSoulBody
                LocalDoc(if (body.isEmpty()) "" else "$body\n", file.lastModified(), untouched)
            }
            "user" -> readPlainFile(SystemFiles.USER.file(context))
            "memory" -> readPlainFile(SystemFiles.MEMORY.file(context))
            else -> null
        }
    }

    private fun readPlainFile(file: File): LocalDoc {
        if (!file.exists()) return LocalDoc("", 0L, untouched = true)
        val raw = runCatching { file.readText() }.getOrDefault("").replace("\r\n", "\n")
        return LocalDoc(raw, file.lastModified(), untouched = raw.isBlank())
    }

    private fun writeLocal(context: Context, name: String, text: String) {
        val normalized = text.replace("\r\n", "\n")
        applying = true
        try {
            when (name) {
                "soul" -> {
                    val existing = SoulStore.load(context)
                    val meta = existing?.metadata ?: SoulMetadata.DEFAULT
                    SoulStore.save(context, SoulFile(meta, normalized.trim()))
                }
                "user" -> writeTextAtomic(SystemFiles.USER.file(context), normalized)
                "memory" -> writeTextAtomic(SystemFiles.MEMORY.file(context), normalized)
            }
        } finally {
            applying = false
        }
    }

    private fun writeTextAtomic(file: File, content: String) {
        file.parentFile?.mkdirs()
        val tmp = File(file.parentFile, "${file.name}.tmp")
        tmp.writeText(content)
        if (!tmp.renameTo(file)) {
            file.writeText(content)
            tmp.delete()
        }
    }

    internal fun sha256Hex(text: String): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(text.toByteArray(Charsets.UTF_8))
        return digest.joinToString("") { "%02x".format(it) }
    }

    /**
     * Deterministic line-union merge for `GLOBAL.md` / `MEMORY.md` conflicts across devices.
     * Keeps remote lines/headings in order and appends any bullet lines only present locally.
     */
    internal fun mergeMemoryMarkdown(localText: String, remoteText: String): String {
        val remoteNorm = remoteText.replace("\r\n", "\n").trim()
        val localNorm = localText.replace("\r\n", "\n").trim()
        if (remoteNorm.isEmpty()) return if (localNorm.isEmpty()) "" else "$localNorm\n"
        if (localNorm.isEmpty() || localNorm == remoteNorm) return "$remoteNorm\n"

        fun normKey(line: String): String {
            val body = BULLET_RE.matchEntire(line)?.groupValues?.getOrNull(1) ?: line
            return body.trim().replace(Regex("\\s+"), " ").lowercase()
        }

        val seen = HashSet<String>()
        for (line in remoteNorm.lines()) {
            if (line.isNotBlank()) seen.add(normKey(line))
        }
        val additions = ArrayList<String>()
        for (raw in localNorm.lines()) {
            val stripped = raw.trim()
            if (stripped.isEmpty() || stripped.startsWith("#") || stripped.startsWith("<!--")) continue
            val key = normKey(stripped)
            if (key.isNotEmpty() && seen.add(key)) {
                additions.add(if (BULLET_RE.matches(stripped)) stripped else "- $stripped")
            }
        }
        return if (additions.isEmpty()) "$remoteNorm\n" else "$remoteNorm\n${additions.joinToString("\n")}\n"
    }
}
