package io.github.nanomuse.chat

import org.json.JSONObject
import org.json.JSONTokener

/** Decode a finished provider response before any of it becomes a conversation name. */
internal object SessionTitles {
    data class Suggestion(val title: String, val category: String? = null, val folder: String? = null)

    private val space = Regex("\\s+")
    private val fence = Regex("^```(?:json)?\\s*", RegexOption.IGNORE_CASE)
    private val stoppedEarly = setOf("length", "max_tokens", "max_output_tokens", "incomplete")
    private val titleField = Regex("\"title\"\\s*:\\s*(?=\")", RegexOption.IGNORE_CASE)
    private val opening = listOf("{\"title\":\"", "{\"category\":\"", "{\"folder\":\"")

    // Older builds saved the response's first line verbatim, sometimes just {".
    // Only repair recognizable prefixes. A hand-written name can legitimately contain braces.
    fun isFragment(title: String?): Boolean {
        if (title.isNullOrBlank() || title.length > 50) return false
        val trimmed = title.trim()
        if (trimmed == "\"{" || trimmed == "```json") return true
        if (!trimmed.startsWith('{')) return false
        val prefix = trimmed.replace(space, "")
        return opening.any {
            it.startsWith(prefix, ignoreCase = true) ||
                (prefix.startsWith(it, ignoreCase = true) && '"' !in prefix.drop(it.length))
        }
    }

    fun display(title: String?): String? = title?.takeUnless(::isFragment)

    fun maySuggest(title: String?): Boolean =
        title.isNullOrBlank() || title == "New Chat" || isFragment(title)

    fun parse(raw: String, stopReason: String? = null): Suggestion? {
        // Some providers include scratch work before the answer, even with thinking disabled.
        val response = raw.trim().removePrefix("\uFEFF").trim()
        val answer = if (response.startsWith("<think>", ignoreCase = true)) {
            val end = response.lastIndexOf("</think>", ignoreCase = true)
            if (end < 0) return null
            response.substring(end + "</think>".length).trim()
        } else response
        val text = answer.replaceFirst(fence, "").removeSuffix("```").trim()
        if (text.isBlank()) return null
        val obj = if (text.startsWith('{')) runCatching { JSONObject(text) }.getOrNull() else null
        if (obj != null) {
            // optString would turn JSON null, arrays and nested objects into literal titles.
            fun field(name: String) = (obj.opt(name) as? String)?.trim()
                ?.takeUnless { it.isBlank() || it.equals("null", ignoreCase = true) }
            val title = clean(field("title"), 50) ?: return null
            return Suggestion(title, field("category"), field("folder"))
        }
        // The response may have been cut off *after* a complete title. Decode the
        // string including escapes. Never infer a category or group from a fragment.
        titleField.find(text)?.let { key ->
            val value = runCatching { JSONTokener(text.substring(key.range.last + 1)).nextValue() }.getOrNull()
            return clean(value as? String, 50)?.let { Suggestion(it) }
        }
        if (stopReason?.lowercase() in stoppedEarly) return null
        if (text.startsWith('"')) {
            val value = runCatching {
                val tokens = JSONTokener(text)
                tokens.nextValue().takeIf { tokens.nextClean() == '\u0000' }
            }.getOrNull()
            return clean(value as? String, 50)?.let { Suggestion(it) }
        }
        // Keep plain-text providers working, without displaying a wrapper or thought.
        if (text.startsWith('[') || text.startsWith('<') || text.contains('{')) return null
        return clean(text.lineSequence().first(), 50)?.let { Suggestion(it) }
    }

    /** Use the opening prompt, never attachment metadata, when generation failed. */
    fun fromPrompt(raw: String?): String? {
        val text = raw ?: return null
        val start = text.indexOf("<user-attached-files>")
        if (start < 0) return clean(text, 30)
        val endTag = "</user-attached-files>"
        val end = text.indexOf(endTag, start)
        return clean(text.take(start) + if (end < 0) "" else text.substring(end + endTag.length), 30)
    }

    private fun clean(raw: String?, limit: Int): String? {
        val text = raw?.replace(space, " ")?.trim() ?: return null
        if (text.isEmpty() || text.equals("null", ignoreCase = true) || isFragment(text) ||
            text.startsWith("{\"") || text.startsWith("```") || text.none { it.isLetterOrDigit() || it.isHighSurrogate() }
        ) return null
        if (text.length <= limit) return text
        val end = if (text[limit - 1].isHighSurrogate()) limit - 1 else limit
        return text.take(end).trimEnd() + "…"
    }
}
