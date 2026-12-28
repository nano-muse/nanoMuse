package io.github.nanomuse.storage

import com.openminis.app.ui.chat.PastedMedia
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import org.json.JSONArray
import org.json.JSONObject

/** Room projection for cleanup only. Never send message content to the storage UI. */
data class StorageMediaRow(val position: Long, val sessionId: String, val partsJson: String)

/**
 * SessionForkManager copies the message parts verbatim, not the underlying files. A file
 * under A can therefore belong to both A and B. Keep a positive list of media confirmed by
 * their owner, subtracting references from other chats regardless of scan order.
 */
internal suspend fun removableMedia(
    selected: Set<String>,
    page: suspend (Long) -> List<StorageMediaRow>,
): Set<String> {
    val candidates = mutableSetOf<String>()
    val keep = mutableSetOf<String>()
    fun note(path: String, sessionId: String, preserve: Boolean = false) {
        val owner = path.split('/', limit = 5).getOrNull(3) ?: return
        if (owner !in selected) return
        if (preserve || sessionId != owner) keep += path else candidates += path
    }

    fun reference(ref: JSONObject, sessionId: String) {
        val mime = ref.getString("mimeType")
        val name = ref.optString("originalFileName")
        note(ref.getString("relativePath"), sessionId, PastedMedia.isPastedRef(mime, name))
    }

    // Transcript.partsJson uses inline local images for synced assistant pictures.
    // A similar-looking web URL or a bare path in a message is not proof of ownership.
    val inline = Regex("""!\[[^\]\r\n]*]\(file://[^)\r\n]*?/media/([0-9]{4}/[0-9]{2}/[0-9]{2}/[^/\s]+/[\p{L}\p{N}_-]+\.[\p{L}\p{N}]+)\)""")
    var after = Long.MIN_VALUE
    while (true) {
        val rows = page(after)
        if (rows.isEmpty()) return candidates - keep
        for (row in rows) {
            currentCoroutineContext().ensureActive()
            val parts = JSONArray(row.partsJson)
            for (index in 0 until parts.length()) {
                val part = parts.getJSONObject(index)
                when (part.optString("type")) {
                    "mediaRef" -> reference(part.getJSONObject("value"), row.sessionId)
                    "toolResult" -> part.getJSONObject("value").optJSONObject("mediaRef")?.let {
                        reference(it, row.sessionId)
                    }
                    "text" -> for (match in inline.findAll(part.getString("value"))) {
                        note(match.groupValues[1], row.sessionId)
                    }
                }
            }
            after = row.position
        }
    }
}
