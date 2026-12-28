package io.github.nanomuse.library

import android.content.Context
import com.openminis.app.data.repository.ChatRepository
import io.github.nanomuse.account.AccountData
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File
import java.io.FileInputStream
import java.nio.ByteBuffer
import java.nio.charset.CodingErrorAction
import java.nio.file.Files

/**
 * One named space under `<workspace>/spaces/<name>/index.html`, tied to the session
 * workspace where it was created.
 */
data class SpaceEntry(
    val sessionId: String,
    val sessionTitle: String?,
    val name: String,
    val title: String,
    val file: File,
    val modifiedMs: Long,
) {
    val id: String get() = "$sessionId/$name"
    val minisUrl: String get() = "minis://workspace/spaces/$name/index.html"
}

/**
 * Scans visible session workspaces for named spaces (`spaces/<name>/index.html`).
 *
 * Follows the same account-isolation rule as [LibraryIndex] (contract C12). Invalid
 * directory names, missing `index.html` files and symlinks are skipped safely.
 * iOS counterpart: `NanoMuse/NanoMuseSpaces.swift`.
 */
object SpaceIndex {
    const val DIRECTORY_NAME = "spaces"
    const val ENTRY_FILE_NAME = "index.html"
    const val MAX_NAME_LENGTH = 64
    const val MAX_TITLE_LENGTH = 80
    const val MAX_TITLE_READ_BYTES = 32 * 1024
    const val MAX_ENTRIES = 500

    /** Concise prompt rule injected next to the workspace / minis:// instructions. */
    const val PROMPT_SENTENCE =
        "Spaces: for a reusable mini-app or dashboard the user can return to, save it to " +
            "/var/minis/workspace/spaces/<name>/index.html (<name>: lowercase letters, digits and " +
            "hyphens, with a <title>) and link [Title](minis://workspace/spaces/<name>/index.html); " +
            "it also appears in Library → Spaces."

    /**
     * Valid space directory name: ASCII lowercase letters, digits and hyphens,
     * starting and ending with a letter or digit, up to [MAX_NAME_LENGTH] characters.
     */
    fun isValidName(name: String): Boolean {
        if (name.isEmpty() || name.length > MAX_NAME_LENGTH) return false
        if (!isAsciiAlphaNum(name.first()) || !isAsciiAlphaNum(name.last())) return false
        for (ch in name) {
            if (!isAsciiAlphaNum(ch) && ch != '-') return false
        }
        return true
    }

    private fun isAsciiAlphaNum(c: Char): Boolean = (c in 'a'..'z') || (c in '0'..'9')

    /**
     * Extract the first `<title>...</title>` outside HTML comments, decode common entities,
     * normalize whitespace and cap length to [maxLength] Unicode code points.
     */
    fun extractTitle(html: String, maxLength: Int = MAX_TITLE_LENGTH): String? {
        val clean = stripHtmlComments(html)
        val raw = firstTitleBody(clean) ?: return null
        val decoded = decodeEntities(raw)
        val normalized = normalizeTitle(decoded)
        if (normalized.isEmpty()) return null
        return truncateTitle(normalized, maxLength)
    }

    /**
     * Read at most [maxBytes] bytes from [file] and extract `<title>`. Returns null on
     * I/O errors or when no non-empty title is present.
     */
    fun readTitle(file: File, maxBytes: Int = MAX_TITLE_READ_BYTES): String? {
        if (maxBytes <= 0) return null
        val bytes = runCatching { readPrefixBytes(file, maxBytes) }.getOrNull() ?: return null
        if (bytes.isEmpty()) return null
        val text = decodeUtf8Lossy(bytes)
        return extractTitle(text)
    }

    /** True if [file] itself is a symbolic link (does not follow the link). */
    fun isSymlink(file: File): Boolean {
        if (runCatching { Files.isSymbolicLink(file.toPath()) }.getOrDefault(false)) return true
        val parent = file.parentFile ?: return false
        val canonicalParent = runCatching { parent.canonicalFile }.getOrNull() ?: return true
        val expected = File(canonicalParent, file.name)
        val actual = runCatching { file.canonicalFile }.getOrNull() ?: return true
        return actual != expected
    }

    /**
     * Verifies that [file] is a regular, non-symlink file located strictly at
     * `<workspaceDir>/spaces/<name>/index.html` with no symlinked `spaces` or `<name>` parent.
     */
    fun isSafeSpaceFile(workspaceDir: File, name: String, file: File): Boolean {
        if (!isValidName(name)) return false
        val spacesDir = File(workspaceDir, DIRECTORY_NAME)
        val spaceDir = File(spacesDir, name)
        if (isSymlink(spacesDir) || isSymlink(spaceDir) || isSymlink(file)) return false
        if (!file.exists() || !file.isFile) return false
        val wsReal = runCatching { workspaceDir.canonicalFile }.getOrNull() ?: return false
        val expectedReal = File(File(File(wsReal, DIRECTORY_NAME), name), ENTRY_FILE_NAME)
        val fileReal = runCatching { file.canonicalFile }.getOrNull() ?: return false
        val prefix = wsReal.path.trimEnd(File.separatorChar) + File.separatorChar
        return fileReal == expectedReal && fileReal.path.startsWith(prefix)
    }

    /** Scan a single workspace directory for `spaces/<name>/index.html`. */
    fun scanWorkspace(
        workspaceDir: File,
        sessionId: String,
        sessionTitle: String? = null,
        maxEntries: Int = MAX_ENTRIES,
    ): List<SpaceEntry> {
        val candidates = ArrayList<Candidate>()
        collectCandidates(workspaceDir, sessionId, sessionTitle?.takeIf { it.isNotBlank() }, candidates)
        return finalize(candidates, maxEntries)
    }

    /**
     * Pure directory scanner over `minis-sessions/` using the same visibility predicate as
     * [LibraryIndex.shows].
     */
    fun scanSessionsRoot(
        sessionsRoot: File,
        titles: Map<String, String>,
        hidden: Set<String>,
        maxEntries: Int = MAX_ENTRIES,
    ): List<SpaceEntry> {
        if (!sessionsRoot.isDirectory || isSymlink(sessionsRoot)) return emptyList()
        val sessionDirs = sessionsRoot.listFiles() ?: return emptyList()
        val candidates = ArrayList<Candidate>()
        for (sessionDir in sessionDirs) {
            if (!sessionDir.isDirectory || isSymlink(sessionDir)) continue
            val sid = sessionDir.name
            if (!LibraryIndex.shows(sid, titles.keys, hidden)) continue
            val ws = File(sessionDir, "workspace")
            if (!ws.isDirectory || isSymlink(ws)) continue
            collectCandidates(ws, sid, titles[sid]?.takeIf { it.isNotBlank() }, candidates)
        }
        return finalize(candidates, maxEntries)
    }

    /** Scan every visible session workspace on this device for the current account. */
    suspend fun scan(context: Context, chatRepository: ChatRepository): List<SpaceEntry> =
        withContext(Dispatchers.IO) {
            val titles = runCatching {
                chatRepository.dao.listSessions().associate { it.id to (it.title ?: "") }
            }.getOrDefault(emptyMap())
            val hidden = runCatching { AccountData.reconcile(context) }.getOrDefault(emptySet())
            scanSessionsRoot(File(context.filesDir, "minis-sessions"), titles, hidden)
        }

    // ---- Internals ----

    private data class Candidate(
        val sessionId: String,
        val sessionTitle: String?,
        val name: String,
        val file: File,
        val modifiedMs: Long,
    )

    private fun collectCandidates(
        workspaceDir: File,
        sessionId: String,
        sessionTitle: String?,
        out: MutableList<Candidate>,
    ) {
        val spacesDir = File(workspaceDir, DIRECTORY_NAME)
        if (!spacesDir.isDirectory || isSymlink(spacesDir)) return
        val children = spacesDir.listFiles() ?: return
        for (child in children) {
            val name = child.name
            if (!isValidName(name)) continue
            if (isSymlink(child) || !child.isDirectory) continue
            val indexFile = File(child, ENTRY_FILE_NAME)
            if (!isSafeSpaceFile(workspaceDir, name, indexFile)) continue
            out += Candidate(
                sessionId = sessionId,
                sessionTitle = sessionTitle,
                name = name,
                file = indexFile,
                modifiedMs = indexFile.lastModified(),
            )
        }
    }

    private fun finalize(candidates: List<Candidate>, maxEntries: Int): List<SpaceEntry> {
        if (maxEntries <= 0 || candidates.isEmpty()) return emptyList()
        return candidates
            .sortedWith(
                compareByDescending<Candidate> { it.modifiedMs }
                    .thenBy { it.name }
                    .thenBy { it.sessionId },
            )
            .take(maxEntries)
            .map { c ->
                SpaceEntry(
                    sessionId = c.sessionId,
                    sessionTitle = c.sessionTitle,
                    name = c.name,
                    title = readTitle(c.file) ?: c.name,
                    file = c.file,
                    modifiedMs = c.modifiedMs,
                )
            }
    }

    private fun readPrefixBytes(file: File, maxBytes: Int): ByteArray {
        FileInputStream(file).use { input ->
            val buf = ByteArray(maxBytes)
            var offset = 0
            while (offset < maxBytes) {
                val read = input.read(buf, offset, maxBytes - offset)
                if (read <= 0) break
                offset += read
            }
            return if (offset == buf.size) buf else buf.copyOf(offset)
        }
    }

    private fun decodeUtf8Lossy(bytes: ByteArray): String {
        val decoder = Charsets.UTF_8.newDecoder()
            .onMalformedInput(CodingErrorAction.REPLACE)
            .onUnmappableCharacter(CodingErrorAction.REPLACE)
        return decoder.decode(ByteBuffer.wrap(bytes)).toString()
    }

    private fun stripHtmlComments(html: String): String {
        if (!html.contains("<!--")) return html
        val out = StringBuilder(html.length)
        var cursor = 0
        while (cursor < html.length) {
            val start = html.indexOf("<!--", cursor)
            if (start < 0) {
                out.append(html, cursor, html.length)
                break
            }
            out.append(html, cursor, start)
            val end = html.indexOf("-->", start + 4)
            if (end < 0) break
            cursor = end + 3
        }
        return out.toString()
    }

    private fun firstTitleBody(html: String): String? {
        var cursor = 0
        while (cursor < html.length) {
            val openStart = html.indexOf("<title", cursor, ignoreCase = true)
            if (openStart < 0) return null
            val afterTag = openStart + 6
            if (afterTag >= html.length) return null
            val boundary = html[afterTag]
            if (boundary != '>' && !boundary.isWhitespace() && boundary != '/') {
                cursor = afterTag
                continue
            }
            val openEnd = html.indexOf('>', afterTag)
            if (openEnd < 0) return null
            // Skip self-closing `<title/>`
            if (openEnd > afterTag && html[openEnd - 1] == '/') {
                cursor = openEnd + 1
                continue
            }
            var closeCursor = openEnd + 1
            while (closeCursor < html.length) {
                val closeStart = html.indexOf("</title", closeCursor, ignoreCase = true)
                if (closeStart < 0) return null
                val afterClose = closeStart + 7
                val closeEnd = html.indexOf('>', afterClose)
                if (closeEnd < 0) return null
                val trailing = html.substring(afterClose, closeEnd)
                if (trailing.all { it.isWhitespace() }) {
                    return html.substring(openEnd + 1, closeStart)
                }
                closeCursor = closeEnd + 1
            }
            return null
        }
        return null
    }

    private fun decodeEntities(text: String): String {
        if (!text.contains('&')) return text
        return text
            .replace("&lt;", "<")
            .replace("&gt;", ">")
            .replace("&quot;", "\"")
            .replace("&#39;", "'")
            .replace("&apos;", "'")
            .replace("&nbsp;", " ")
            .replace("&amp;", "&")
    }

    private fun normalizeTitle(text: String): String {
        val out = StringBuilder(text.length)
        var lastWasSpace = true
        for (ch in text) {
            val code = ch.code
            when {
                ch.isWhitespace() || code == 0x00A0 -> {
                    if (!lastWasSpace) {
                        out.append(' ')
                        lastWasSpace = true
                    }
                }
                code < 0x20 || code == 0x7F -> Unit
                else -> {
                    out.append(ch)
                    lastWasSpace = false
                }
            }
        }
        if (out.isNotEmpty() && out[out.length - 1] == ' ') {
            out.setLength(out.length - 1)
        }
        return out.toString()
    }

    private fun truncateTitle(text: String, maxLength: Int): String {
        if (maxLength <= 0) return ""
        val count = text.codePointCount(0, text.length)
        if (count <= maxLength) return text
        if (maxLength == 1) return "…"
        val endIndex = text.offsetByCodePoints(0, maxLength - 1)
        return text.substring(0, endIndex).trimEnd() + "…"
    }
}
