package io.github.nanomuse.sync

import org.json.JSONArray
import org.json.JSONException
import org.json.JSONObject

/** A local message row, as much of it as sync needs. */
data class LocalMessage(
    val id: String,
    val sessionId: String,
    val role: String,
    val partsJson: String,
    val createdAt: Long,
)

/** What one row contributes to the synced transcript. */
data class TranscriptItem(
    val messageId: String,
    val role: String,
    val text: String,
    val attachments: List<Attachment>,
    val createdAt: Long,
)

/**
 * Which rows of a local chat are the conversation, as the other devices should see it.
 *
 * OpenMinis stores one assistant row per model call (text and tool calls), tool results as
 * user rows, and the person's own message as a user row with text or pictures. The contract
 * syncs the person's messages and the final assistant text of each turn — not the steps in
 * between, not the tool output. A turn counts as finished when another message of the person
 * follows it, or when its last row is an assistant row that asks for no tool; the half-done
 * turn of a chat that is still running (or was stopped) is left for the next push.
 */
object Transcript {
    private val systemReminder = Regex("<system-reminder>.*?</system-reminder>", RegexOption.DOT_MATCHES_ALL)
    private val markdownImage = Regex("!\\[([^\\]]*)\\]\\(([^)\\s]+)\\)")
    private const val CONTINUE_REMINDER = "The user stopped the previous response"
    private const val MAX_TURN_SCREENSHOTS = 4

    internal fun inferMime(pathOrName: String): String {
        val ext = pathOrName.substringAfterLast('.', "").lowercase()
        return when (ext) {
            "jpg", "jpeg" -> "image/jpeg"
            "png" -> "image/png"
            "webp" -> "image/webp"
            "gif" -> "image/gif"
            "mp4", "m4v" -> "video/mp4"
            "mov" -> "video/quicktime"
            "webm" -> "video/webm"
            "mp3" -> "audio/mpeg"
            "m4a" -> "audio/mp4"
            "wav" -> "audio/wav"
            "ogg" -> "audio/ogg"
            else -> "application/octet-stream"
        }
    }

    private class Row(val m: LocalMessage) {
        val parts: List<JSONObject> = try {
            val arr = JSONArray(m.partsJson)
            (0 until arr.length()).map { arr.getJSONObject(it) }
        } catch (_: JSONException) {
            // A broken row can shift the boundaries of neighbouring turns. Don't sync a
            // partial transcript or log the parser's exception, which can contain private text.
            throw IncompleteHistory()
        }
        val text: String = parts.filter { it.optString("type") == "text" }
            .joinToString("\n") { systemReminder.replace(it.optString("value"), "").trim() }
            .trim()
        val attachments: List<Attachment> = parts.filter { it.optString("type") == "mediaRef" }.mapNotNull { p ->
            val v = p.optJSONObject("value") ?: return@mapNotNull null
            val rel = v.optString("relativePath").takeIf { it.isNotBlank() }
            val name = v.optString("originalFileName").ifBlank { rel.orEmpty().substringAfterLast('/') }
            if (name.isBlank()) null else Attachment(
                name = name,
                mime = v.optString("mimeType").ifBlank { inferMime(name) },
                size = 0,
                localPath = rel,
            )
        }
        val toolScreenshots: List<Attachment> = parts.filter { it.optString("type") == "toolUse" }.mapNotNull { p ->
            val v = p.optJSONObject("value") ?: return@mapNotNull null
            val img = v.optString("imageFilePath").trim().takeIf { it.isNotBlank() } ?: return@mapNotNull null
            val name = img.substringAfterLast('/').ifBlank { "screenshot.jpg" }
            Attachment(name = name, mime = inferMime(name).takeIf { it.startsWith("image/") } ?: "image/jpeg", size = 0, localPath = img)
        }
        val markdownImages: List<Attachment> = markdownImage.findAll(text).mapNotNull { match ->
            val alt = match.groupValues[1].trim()
            val rawUrl = match.groupValues[2].trim()
            if (!isDeviceLocalImageUrl(rawUrl)) return@mapNotNull null
            val pathPart = rawUrl.substringBefore('?').substringBefore('#')
            val decodedBase = runCatching { java.net.URLDecoder.decode(pathPart.substringAfterLast('/'), "UTF-8") }
                .getOrDefault(pathPart.substringAfterLast('/'))
            val mime = inferMime(decodedBase).takeIf { it.startsWith("image/") } ?: "image/png"
            val name = decodedBase.takeIf { it.isNotBlank() && '.' in it }
                ?: alt.takeIf { it.isNotBlank() }
                ?: "image.png"
            Attachment(name = name, mime = mime, size = 0, localPath = rawUrl)
        }.toList()
        val hasToolUse = parts.any { it.optString("type") == "toolUse" }
        val hasToolResult = parts.any { it.optString("type") == "toolResult" }
        val isUser = m.role.equals("user", true)
        val isAssistant = m.role.equals("assistant", true)
        /** The person wrote this (not a tool result, not the runtime's "continue" nudge). */
        val isPersons = isUser && !hasToolResult && (text.isNotEmpty() || attachments.isNotEmpty()) && !text.startsWith(CONTINUE_REMINDER)
    }

    fun items(messages: List<LocalMessage>): List<TranscriptItem> {
        val rows = messages.filterNot { io.github.nanomuse.feed.ChatCheckIns.isLocalPublicMessage(it.id) }.map(::Row)
        // segments: each starts at a message of the person; rows before the first one form their own
        val segments = mutableListOf<MutableList<Row>>()
        for (r in rows) {
            // A proactive assistant message starts its own turn, preserving the previous answer.
            val checkIn = r.isAssistant && io.github.nanomuse.feed.ChatCheckIns.isMessage(r.m.id)
            if (checkIn || r.isPersons || segments.isEmpty()) segments += mutableListOf(r) else segments.last() += r
        }
        val out = mutableListOf<TranscriptItem>()
        segments.forEachIndexed { i, seg ->
            val head = seg.first()
            if (head.isPersons) out += TranscriptItem(head.m.id, "user", head.text, head.attachments, head.m.createdAt)
            val last = seg.last()
            val finished = i < segments.lastIndex || (last.isAssistant && !last.hasToolUse)
            if (!finished) return@forEachIndexed
            val reply = seg.lastOrNull { it.isAssistant && (it.text.isNotEmpty() || it.attachments.isNotEmpty()) } ?: return@forEachIndexed
            val media = LinkedHashMap<String, Attachment>()
            for (r in seg) {
                if (r.isPersons) continue
                for (a in r.toolScreenshots + r.attachments + r.markdownImages) {
                    val key = a.localPath ?: a.name
                    media[key] = a
                }
            }
            val assistantMedia = media.values.toList().takeLast(MAX_TURN_SCREENSHOTS)
            out += TranscriptItem(reply.m.id, "assistant", reply.text, assistantMedia, reply.m.createdAt)
        }
        return out
    }

    /** The parts a pulled message is stored with: one text part (and a line per attachment name). */
    fun partsJson(text: String, attachmentLines: List<String>): String {
        val body = buildString {
            append(text)
            for (line in attachmentLines) {
                if (isNotEmpty()) append("\n\n")
                append(line)
            }
        }
        return JSONArray().put(JSONObject().put("type", "text").put("value", body)).toString()
    }

    internal fun isDeviceLocalImageUrl(rawUrl: String): Boolean {
        val lower = rawUrl.trim().lowercase()
        if (lower.startsWith("http://") || lower.startsWith("https://") || lower.startsWith("data:")) return false
        return lower.startsWith("file://") ||
            lower.startsWith("minis://") ||
            lower.startsWith("/var/minis/") ||
            lower.startsWith("/data/") ||
            lower.startsWith("/storage/") ||
            lower.startsWith("/users/") ||
            lower.startsWith("/var/mobile/") ||
            lower.startsWith("/private/var/") ||
            lower.startsWith("/tmp/") ||
            (lower.startsWith("/") && inferMime(lower.substringBefore('?')).startsWith("image/"))
    }

    /** Build Room `partsJson` preserving synced media files as native `mediaRef` (user) or inline markdown images (assistant). */
    fun partsJson(role: String, text: String, attachments: List<Attachment>, fallbackNote: (String) -> String): String {
        val parts = JSONArray()
        val notes = mutableListOf<String>()
        val syncedUserMedia = mutableListOf<SyncedMedia>()
        val inlineAssistant = mutableListOf<String>()
        val consumed = BooleanArray(attachments.size)

        val rewrittenText = if (role != "user") {
            markdownImage.replace(text) { match ->
                val alt = match.groupValues[1].trim()
                val rawUrl = match.groupValues[2].trim()
                if (!isDeviceLocalImageUrl(rawUrl)) return@replace match.value
                val pathPart = rawUrl.substringBefore('?').substringBefore('#')
                val urlBase = runCatching { java.net.URLDecoder.decode(pathPart.substringAfterLast('/'), "UTF-8") }
                    .getOrDefault(pathPart.substringAfterLast('/'))
                var idx = attachments.indices.firstOrNull { i ->
                    !consumed[i] && (
                        (urlBase.isNotBlank() && attachments[i].name.equals(urlBase, ignoreCase = true)) ||
                            (alt.isNotBlank() && attachments[i].name.equals(alt, ignoreCase = true))
                        )
                }
                if (idx == null) {
                    idx = attachments.indices.firstOrNull { i ->
                        !consumed[i] && (attachments[i].savedMedia?.mime?.startsWith("image/") == true || attachments[i].mime.startsWith("image/"))
                    }
                }
                if (idx != null) {
                    consumed[idx] = true
                    val matched = attachments[idx]
                    val saved = matched.savedMedia
                    if (saved != null && saved.mime.startsWith("image/")) {
                        val safeAlt = alt.ifBlank { matched.name }.replace("]", "").replace("[", "")
                        "![$safeAlt](file://${saved.hostPath})"
                    } else {
                        fallbackNote(matched.name)
                    }
                } else {
                    fallbackNote(urlBase.ifBlank { alt.ifBlank { "image" } })
                }
            }
        } else {
            text
        }

        attachments.forEachIndexed { idx, a ->
            if (consumed[idx]) return@forEachIndexed
            val saved = a.savedMedia
            if (saved == null) {
                notes += fallbackNote(a.name)
            } else if (role == "user") {
                syncedUserMedia += saved
            } else if (saved.mime.startsWith("image/")) {
                val safeAlt = a.name.replace("]", "").replace("[", "")
                inlineAssistant += "![$safeAlt](file://${saved.hostPath})"
            } else {
                notes += fallbackNote(a.name)
            }
        }
        val body = buildString {
            append(rewrittenText)
            for (md in inlineAssistant) {
                if (isNotEmpty()) append("\n\n")
                append(md)
            }
            for (line in notes) {
                if (isNotEmpty()) append("\n\n")
                append(line)
            }
        }
        if (body.isNotEmpty() || syncedUserMedia.isEmpty()) {
            parts.put(JSONObject().put("type", "text").put("value", body))
        }
        for (m in syncedUserMedia) {
            val value = JSONObject()
                .put("id", m.id)
                .put("relativePath", m.relativePath)
                .put("mimeType", m.mime)
                .put("originalFileName", m.name)
            parts.put(JSONObject().put("type", "mediaRef").put("value", value))
        }
        return parts.toString()
    }
}
