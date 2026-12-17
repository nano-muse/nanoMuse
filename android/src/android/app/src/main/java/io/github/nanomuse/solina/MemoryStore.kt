package io.github.nanomuse.solina

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/**
 * Visible, editable memory (item 18): what the agent remembers about the user, with
 * source and Jalali date, editable, deletable one by one, or forgotten completely.
 * Export and import ride the encrypted backup (item 22).
 */
object MemoryStore {

    data class Entry(
        val id: String,
        val text: String,
        val source: String,
        val atMillis: Long,
    ) {
        fun jalaliDate(): String {
            val date = java.time.Instant.ofEpochMilli(atMillis)
                .atZone(java.time.ZoneId.systemDefault()).toLocalDate()
            return JalaliCalendar.format(date)
        }
    }

    private fun file(context: Context): File =
        File(File(context.filesDir, "solina").apply { mkdirs() }, "memory.json")

    fun entries(context: Context): List<Entry> {
        val f = file(context)
        if (!f.exists()) return emptyList()
        return runCatching {
            val arr = JSONArray(f.readText())
            List(arr.length()) { i ->
                val o = arr.getJSONObject(i)
                Entry(
                    id = o.optString("id"),
                    text = o.optString("text"),
                    source = o.optString("source"),
                    atMillis = o.optLong("at"),
                )
            }
        }.getOrDefault(emptyList())
    }

    private fun save(context: Context, entries: List<Entry>) {
        val arr = JSONArray()
        entries.forEach { e ->
            arr.put(
                JSONObject()
                    .put("id", e.id)
                    .put("text", e.text)
                    .put("source", e.source)
                    .put("at", e.atMillis),
            )
        }
        file(context).writeText(arr.toString())
    }

    fun add(context: Context, text: String, source: String): Entry {
        val entry = Entry(
            id = System.currentTimeMillis().toString(),
            text = text,
            source = source,
            atMillis = System.currentTimeMillis(),
        )
        save(context, entries(context) + entry)
        return entry
    }

    fun edit(context: Context, id: String, newText: String) {
        save(context, entries(context).map { if (it.id == id) it.copy(text = newText) else it })
    }

    fun delete(context: Context, id: String) {
        save(context, entries(context).filterNot { it.id == id })
        AuditLog.record("memory", "deleted one entry", "done")
    }

    /** Complete forgetting: every entry gone, and the audit book says so. */
    fun forgetAll(context: Context) {
        file(context).delete()
        AuditLog.record("memory", "forgot everything", "done")
    }

    fun exportJson(context: Context): String {
        val arr = JSONArray()
        entries(context).forEach { e ->
            arr.put(
                JSONObject().put("id", e.id).put("text", e.text)
                    .put("source", e.source).put("at", e.atMillis),
            )
        }
        return arr.toString()
    }

    fun importJson(context: Context, json: String): Int {
        val arr = JSONArray(json)
        val imported = List(arr.length()) { i ->
            val o = arr.getJSONObject(i)
            Entry(o.optString("id"), o.optString("text"), o.optString("source"), o.optLong("at"))
        }
        save(context, (entries(context) + imported).distinctBy { it.id })
        return imported.size
    }
}
