package io.github.nanomuse.solina

import android.content.Context
import com.openminis.app.logging.AppLogger
import org.json.JSONObject
import java.io.File

/**
 * The audit book (item 17) and the action half of the log (item 27): every gated action
 * the agent took, with time, result and, where the action can be taken back, how.
 * Append-only JSON lines on the phone; nothing leaves the phone by itself.
 */
object AuditLog {
    private const val TAG = "AuditLog"
    private const val MAX_BYTES = 2_000_000L
    private var file: File? = null

    data class Entry(
        val atMillis: Long,
        val action: String,
        val detail: String,
        val result: String,
        val undo: String? = null,
    ) {
        fun jalaliTime(): String {
            val dt = java.time.Instant.ofEpochMilli(atMillis)
                .atZone(java.time.ZoneId.systemDefault()).toLocalDateTime()
            return JalaliCalendar.format(dt.toLocalDate()) +
                " " + "%02d:%02d".format(dt.hour, dt.minute)
        }
    }

    fun init(context: Context) {
        if (file != null) return
        val dir = File(context.filesDir, "solina").apply { mkdirs() }
        file = File(dir, "audit.jsonl")
    }

    @Synchronized
    fun record(action: String, detail: String, result: String, undo: String? = null) {
        val f = file ?: return
        try {
            if (f.exists() && f.length() > MAX_BYTES) {
                // Keep the newest half; the book stays bounded on a small phone.
                val lines = f.readLines()
                f.writeText(lines.drop(lines.size / 2).joinToString("\n") + "\n")
            }
            val obj = JSONObject()
                .put("at", System.currentTimeMillis())
                .put("action", action)
                .put("detail", detail.take(500))
                .put("result", result)
            if (undo != null) obj.put("undo", undo)
            f.appendText(obj.toString() + "\n")
        } catch (e: Exception) {
            AppLogger.warning(TAG, "audit write failed: ${e.message}")
        }
    }

    @Synchronized
    fun recent(limit: Int = 100): List<Entry> {
        val f = file ?: return emptyList()
        if (!f.exists()) return emptyList()
        return try {
            f.readLines().takeLast(limit).mapNotNull { line ->
                runCatching {
                    val o = JSONObject(line)
                    Entry(
                        atMillis = o.optLong("at"),
                        action = o.optString("action"),
                        detail = o.optString("detail"),
                        result = o.optString("result"),
                        undo = o.optString("undo").ifBlank { null },
                    )
                }.getOrNull()
            }.reversed()
        } catch (e: Exception) {
            emptyList()
        }
    }

    @Synchronized
    fun clear() {
        file?.delete()
    }
}
