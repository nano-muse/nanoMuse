package io.github.nanomuse.chat

/** Correct the label of an existing image, never promote a document or validate a whole file. */
internal fun chatImageMime(data: ByteArray, declared: String): String {
    if (!declared.startsWith("image/")) return declared
    val header = String(data, 0, minOf(data.size, 12), Charsets.ISO_8859_1)
    return when {
        header.startsWith("\u00ff\u00d8\u00ff") -> "image/jpeg"
        header.startsWith("\u0089PNG\r\n\u001a\n") -> "image/png"
        header.startsWith("GIF87a") || header.startsWith("GIF89a") -> "image/gif"
        header.startsWith("RIFF") && header.startsWith("WEBP", 8) -> "image/webp"
        else -> declared
    }
}
