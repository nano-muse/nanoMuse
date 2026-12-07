package io.github.nanomuse.guard

import android.content.Context
import android.content.SharedPreferences
import org.json.JSONArray
import org.json.JSONObject
import java.security.MessageDigest

/** Optional reasons from manual denials. The keys never contain the underlying action or target. */
object DeclineNotes {
    const val MAX_LENGTH = 240
    private const val MAX_NOTES = 64
    private const val KEY = "notes"
    private var prefs: SharedPreferences? = null

    fun init(context: Context) {
        prefs = context.getSharedPreferences("nanomuse_decline_notes", Context.MODE_PRIVATE)
    }

    fun scope(vararg parts: String): String {
        val encoded = parts.joinToString("|") { "${it.length}:$it" }
        return MessageDigest.getInstance("SHA-256").digest(encoded.toByteArray())
            .joinToString("") { "%02x".format(it) }
    }

    @Synchronized
    fun reason(scope: String?): String? {
        if (scope == null) return null
        val notes = load()
        return (0 until notes.length()).firstNotNullOfOrNull { index ->
            val note = notes.optJSONObject(index) ?: return@firstNotNullOfOrNull null
            note.optString("reason").takeIf { note.optString("scope") == scope }
        }
    }

    @Synchronized
    fun remember(scope: String?, reason: String?) {
        val text = reason?.trim()?.take(MAX_LENGTH)?.ifBlank { null } ?: return
        if (scope == null) return
        val notes = load()
        val next = JSONArray().put(JSONObject().put("scope", scope).put("reason", text))
        for (index in 0 until notes.length()) {
            if (next.length() >= MAX_NOTES) break
            val note = notes.optJSONObject(index) ?: continue
            if (note.optString("scope") != scope) next.put(note)
        }
        prefs?.edit()?.putString(KEY, next.toString())?.apply()
    }

    @Synchronized
    fun clear() { prefs?.edit()?.remove(KEY)?.apply() }

    private fun load(): JSONArray = runCatching { JSONArray(prefs?.getString(KEY, "[]") ?: "[]") }
        .getOrElse { JSONArray() }
}
