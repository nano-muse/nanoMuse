package io.github.nanomuse.backup

import android.content.Context
import android.net.Uri
import com.openminis.app.BuildConfig
import com.openminis.app.MinisApp
import com.openminis.app.backup.BackupFormat
import com.openminis.app.data.model.ProviderConfig
import com.openminis.app.ui.settings.PREF_APPEARANCE
import io.github.nanomuse.sysfiles.SystemFiles
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedOutputStream
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/**
 * One-tap local ZIP exporter for human-readable agent core files (SOUL.md, MEMORY.md, USER.md,
 * AGENT.md, HEARTBEAT.md, feed preferences, daily memory notes, skills, and sanitized non-secret
 * configs). Works completely offline without configuring any remote backup destination.
 *
 * Security boundary: API keys, OAuth tokens, environment-variable values, and MCP header/env
 * secrets are NEVER exported here.
 */
object CoreFilesZipExporter {
    private const val MAX_SKILL_FILE_BYTES = 25L * 1024 * 1024
    private const val SCHEDULED_TASKS_PREFS = "minis_scheduled_tasks_prefs"
    private const val SCHEDULED_TASKS_KEY = "tasks_json"
    private val SENSITIVE_KEY_RX = Regex(
        """(?i)(api[_-]?key|token|secret|password|passwd|auth|authorization|cookie|credential|bearer|private[_-]?key)""",
    )
    private val REDACT_OBJECT_KEYS = setOf("headers", "env", "environment", "credentials", "secrets")

    data class ExportResult(
        val fileCount: Int,
        val totalBytes: Long,
    )

    fun defaultFileName(nowMillis: Long = System.currentTimeMillis()): String {
        val stamp = SimpleDateFormat("yyyyMMdd-HHmm", Locale.US).format(Date(nowMillis))
        return "nanomuse-core-$stamp.zip"
    }

    suspend fun exportToUri(context: Context, targetUri: Uri): ExportResult = withContext(Dispatchers.IO) {
        val stagingZip = File(context.cacheDir, "nanomuse-core-export-${System.currentTimeMillis()}.zip")
        try {
            val exportedEntries = mutableListOf<String>()
            ZipOutputStream(BufferedOutputStream(stagingZip.outputStream())).use { zos ->
                fun putBytes(entryPath: String, data: ByteArray) {
                    val normalized = entryPath.trimStart('/').replace('\\', '/')
                    if (normalized.isEmpty() || normalized in exportedEntries) return
                    zos.putNextEntry(ZipEntry(normalized))
                    zos.write(data)
                    zos.closeEntry()
                    exportedEntries.add(normalized)
                }

                fun putText(entryPath: String, text: String) {
                    putBytes(entryPath, text.toByteArray(Charsets.UTF_8))
                }

                // 1. Persona & system Markdown files at archive root for direct inspection/migration.
                val memoryRoot = File(context.filesDir, "minis-global/memory")
                val rootDocMap = listOf(
                    "SOUL.md" to "SOUL.md",
                    "GLOBAL.md" to "MEMORY.md",
                    "USER.md" to "USER.md",
                    "AGENT.md" to "AGENT.md",
                )
                for ((srcName, zipName) in rootDocMap) {
                    val file = File(memoryRoot, srcName)
                    if (file.isFile) {
                        runCatching { file.readBytes() }.getOrNull()?.let { putBytes(zipName, it) }
                    }
                }
                val heartbeat = runCatching { SystemFiles.renderHeartbeat(context) }.getOrNull().orEmpty()
                if (heartbeat.isNotBlank()) putText("HEARTBEAT.md", heartbeat)

                val feedPrefs = runCatching { io.github.nanomuse.feed.FeedStore.preferences.value }.getOrNull().orEmpty()
                if (feedPrefs.isNotBlank()) putText("feed-preferences.md", feedPrefs)

                // 2. Daily memory notes & any additional Markdown notes under minis-global/memory/.
                val topHandled = rootDocMap.map { it.first }.toSet()
                if (memoryRoot.isDirectory) {
                    memoryRoot.walkTopDown()
                        .filter { it.isFile }
                        .sortedBy { it.path }
                        .forEach { file ->
                            val rel = file.relativeTo(memoryRoot).path.replace(File.separatorChar, '/')
                            if (rel in topHandled) return@forEach
                            if (file.length() <= MAX_SKILL_FILE_BYTES) {
                                runCatching { file.readBytes() }.getOrNull()?.let {
                                    putBytes("daily-memory/$rel", it)
                                }
                            }
                        }
                }

                // 3. Skills directory tree (skipping .git metadata and oversized binaries).
                val skillsRoot = File(context.filesDir, "minis-global/skills")
                if (skillsRoot.isDirectory) {
                    skillsRoot.walkTopDown()
                        .onEnter { dir -> dir.name != ".git" }
                        .filter { it.isFile && it.length() <= MAX_SKILL_FILE_BYTES }
                        .sortedBy { it.path }
                        .forEach { file ->
                            val rel = file.relativeTo(skillsRoot).path.replace(File.separatorChar, '/')
                            runCatching { file.readBytes() }.getOrNull()?.let {
                                putBytes("skills/$rel", it)
                            }
                        }
                }

                // 4. Sanitized non-secret configs.
                // ProviderConfig stores structure only (endpoints, models, groups); keys/OAuth live in Keystore.
                runCatching {
                    val app = context.applicationContext as? MinisApp
                    val config = app?.providerRepositoryOrNull?.config?.value ?: ProviderConfig()
                    if (config.instances.isNotEmpty() || config.modelGroups.isNotEmpty()) {
                        val json = BackupFormat.json.encodeToString(ProviderConfig.serializer(), config)
                        putText("config/providers-public.json", json)
                    }
                }

                runCatching {
                    val rawTasks = context.getSharedPreferences(SCHEDULED_TASKS_PREFS, Context.MODE_PRIVATE)
                        .getString(SCHEDULED_TASKS_KEY, null)
                    if (!rawTasks.isNullOrBlank() && rawTasks != "[]") {
                        putText("config/scheduled-tasks.json", JSONArray(rawTasks).toString(2))
                    }
                }

                runCatching {
                    val mcpFile = File(context.filesDir, "minis-global/mcp-servers/servers.json")
                    if (mcpFile.isFile) {
                        val sanitized = sanitizeJsonText(mcpFile.readText())
                        putText("config/mcp-servers-sanitized.json", sanitized)
                    }
                }

                runCatching {
                    val prefsMap = context.getSharedPreferences(PREF_APPEARANCE, Context.MODE_PRIVATE).all
                    if (prefsMap.isNotEmpty()) {
                        val obj = JSONObject()
                        for ((k, v) in prefsMap.toSortedMap()) {
                            if (SENSITIVE_KEY_RX.containsMatchIn(k)) continue
                            when (v) {
                                is Boolean, is Int, is Long, is Float, is Double, is String -> obj.put(k, v)
                                is Set<*> -> obj.put(k, JSONArray(v.mapNotNull { it?.toString() }.sorted()))
                            }
                        }
                        if (obj.length() > 0) {
                            putText("config/appearance.json", obj.toString(2))
                        }
                    }
                }

                // 5. Export manifest describing archive contents and redaction guarantees.
                val iso = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US).apply {
                    timeZone = TimeZone.getTimeZone("UTC")
                }.format(Date())
                val manifest = JSONObject().apply {
                    put("format", "nanomuse-core-export-v1")
                    put("platform", "android")
                    put("appVersion", BuildConfig.VERSION_NAME)
                    put("exportedAt", iso)
                    put("secretsExcluded", true)
                    put("note", "API keys, OAuth tokens, environment variable values, and MCP header/env secrets are intentionally omitted.")
                    put("files", JSONArray(exportedEntries))
                }
                putText("manifest.json", manifest.toString(2))
            }

            val totalBytes = stagingZip.length()
            val out = context.contentResolver.openOutputStream(targetUri)
                ?: throw IllegalStateException("Cannot open output destination")
            out.use { dst ->
                stagingZip.inputStream().use { src -> src.copyTo(dst) }
                dst.flush()
            }
            ExportResult(fileCount = exportedEntries.size, totalBytes = totalBytes)
        } finally {
            stagingZip.delete()
        }
    }

    internal fun sanitizeJsonText(raw: String): String {
        val trimmed = raw.trim()
        if (trimmed.isEmpty()) return "{}"
        return try {
            when {
                trimmed.startsWith("{") -> sanitizeJsonObject(JSONObject(trimmed)).toString(2)
                trimmed.startsWith("[") -> sanitizeJsonArray(JSONArray(trimmed)).toString(2)
                else -> raw
            }
        } catch (_: Throwable) {
            "{}"
        }
    }

    private fun sanitizeJsonObject(obj: JSONObject): JSONObject {
        val out = JSONObject()
        val keys = obj.keys()
        while (keys.hasNext()) {
            val k = keys.next()
            val v = obj.opt(k)
            val lower = k.lowercase(Locale.ROOT)
            when {
                lower in REDACT_OBJECT_KEYS && v is JSONObject -> {
                    val redacted = JSONObject()
                    val innerKeys = v.keys()
                    while (innerKeys.hasNext()) {
                        redacted.put(innerKeys.next(), "[REDACTED]")
                    }
                    out.put(k, redacted)
                }
                SENSITIVE_KEY_RX.containsMatchIn(k) && v !is JSONObject && v !is JSONArray -> {
                    out.put(k, "[REDACTED]")
                }
                v is JSONObject -> out.put(k, sanitizeJsonObject(v))
                v is JSONArray -> out.put(k, sanitizeJsonArray(v))
                else -> out.put(k, v)
            }
        }
        return out
    }

    private fun sanitizeJsonArray(arr: JSONArray): JSONArray {
        val out = JSONArray()
        for (i in 0 until arr.length()) {
            val v = arr.opt(i)
            when (v) {
                is JSONObject -> out.put(sanitizeJsonObject(v))
                is JSONArray -> out.put(sanitizeJsonArray(v))
                else -> out.put(v)
            }
        }
        return out
    }
}
