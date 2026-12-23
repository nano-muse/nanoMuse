package io.github.nanomuse.chat

import java.io.File
import java.io.Reader

/** Read just enough to build the prompt and decide whether to show a truncation marker.
 * A diary can contain a single very long line, so even readLine() could exhaust the heap. */
internal object MemoryPromptReader {
    fun prefix(file: File, limit: Int, daily: Boolean = false): String =
        file.bufferedReader().use { read(it, limit, daily) }

    internal fun read(reader: Reader, limit: Int, daily: Boolean): String {
        val text = StringBuilder(limit + 1)
        var afterCR = false
        while (text.length <= limit) {
            val next = reader.read()
            if (next < 0) break
            val c = next.toChar()
            // Daily logs use lines().joinToString("\n"). Count CRLF as a single character.
            if (!afterCR || c != '\n') text.append(if (daily && c == '\r') '\n' else c)
            afterCR = daily && c == '\r'
        }
        return text.toString()
    }

    fun cut(text: String, limit: Int): String =
        text.take(limit).dropLastWhile { it.isHighSurrogate() }
}
