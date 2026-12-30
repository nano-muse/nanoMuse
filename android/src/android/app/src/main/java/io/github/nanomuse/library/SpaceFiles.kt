package io.github.nanomuse.library

import com.google.gson.Strictness
import com.google.gson.stream.JsonReader
import com.google.gson.stream.JsonToken
import io.github.nanomuse.storage.SessionStorage
import java.io.File
import java.nio.ByteBuffer
import java.nio.file.Files
import java.nio.file.LinkOption.NOFOLLOW_LINKS
import java.nio.file.NoSuchFileException
import java.nio.file.Path
import java.nio.file.Paths
import java.nio.file.SecureDirectoryStream
import java.nio.file.StandardOpenOption.CREATE_NEW
import java.nio.file.StandardOpenOption.READ
import java.nio.file.StandardOpenOption.WRITE
import java.nio.file.attribute.BasicFileAttributeView
import java.security.MessageDigest
import java.util.UUID

data class SpaceId(val sessionId: String, val name: String) {
    val valid get() = SessionStorage.validId(sessionId) && SpaceIndex.validName(name)
}

/** A navigation or dismissal retires just this document, including its queued saves. */
internal class SpaceDocument {
    private var active = true

    @Synchronized fun retire() { active = false }

    // Order retirement with the final rename. All reads, JSON checks and temp writes run outside.
    @Synchronized fun <T> whileActive(block: () -> T): T {
        if (!active) throw SpaceFiles.Failure("unavailable")
        return block()
    }
}

/** Only native callers choose the session and folder. Never resolve a page-supplied path. */
class SpaceFiles(private val filesDir: File, val id: SpaceId) {
    init { require(id.valid) }

    val workspace = File(filesDir, "minis-sessions/${id.sessionId}/workspace")
    val page = File(workspace, "spaces/${id.name}/index.html")

    fun accepts(mainFrame: Boolean, scheme: String?, authority: String?, path: String?): Boolean =
        mainFrame && scheme == "file" && authority.isNullOrEmpty() && path == page.path

    // Open each component relative to a held directory, including the final rename.
    // A concurrent replacement of a parent by a link cannot retarget an open handle.
    private fun <T> inSpace(block: (SecureDirectoryStream<Path>) -> T): T {
        val parts = listOf("minis-sessions", id.sessionId, "workspace", "spaces", id.name)
        fun descend(dir: SecureDirectoryStream<Path>, depth: Int): T {
            if (depth < parts.size) {
                return dir.newDirectoryStream(Paths.get(parts[depth]), NOFOLLOW_LINKS).use { descend(it, depth + 1) }
            }
            check((dir.regularSize(Paths.get("index.html")) ?: 0) > 0)
            return block(dir)
        }
        return Files.newDirectoryStream(filesDir.toPath()).use {
            if (it !is SecureDirectoryStream<Path>) throw Failure("unavailable")
            descend(it, 0)
        }
    }

    private fun SecureDirectoryStream<Path>.regularSize(path: Path): Long? = try {
        val attrs = getFileAttributeView(path, BasicFileAttributeView::class.java, NOFOLLOW_LINKS).readAttributes()
        if (!attrs.isRegularFile) throw Failure("not_regular_file")
        attrs.size()
    } catch (_: NoSuchFileException) {
        null
    }

    private fun read(dir: SecureDirectoryStream<Path>, path: Path, limit: Int): ByteArray? {
        val size = dir.regularSize(path) ?: return null
        if (size > limit) throw Failure("too_large")
        return dir.newByteChannel(path, setOf(READ, NOFOLLOW_LINKS)).use { channel ->
            // Bound the actual read too, even when the agent is replacing the file.
            val buffer = ByteBuffer.allocate(size.toInt() + 1)
            while (buffer.hasRemaining() && channel.read(buffer) > 0) { /* read to EOF */ }
            if (buffer.position().toLong() != size) throw Failure("file_changed")
            buffer.array().copyOf(size.toInt())
        }
    }

    fun icon(): ByteArray? = runCatching {
        inSpace { read(it, Paths.get("icon.png"), ICON_LIMIT) }?.takeIf { data ->
            // BitmapFactory may decode a partial image. Reject a truncated stream before decoding.
            data.size >= 45 && png.indices.all { data[it] == png[it] } &&
                end.indices.all { data[data.size - end.size + it] == end[it] }
        }
    }.getOrNull()

    data class Snapshot(val text: String, val revision: String)

    private fun snapshot(dir: SecureDirectoryStream<Path>): Snapshot {
        val bytes = read(dir, state, STATE_LIMIT) ?: return Snapshot("null", "missing")
        val text = try {
            bytes.decodeToString(throwOnInvalidSequence = true)
        } catch (_: java.nio.charset.CharacterCodingException) {
            throw Failure("invalid_json")
        }
        validate(text)
        return Snapshot(text, revision(bytes))
    }

    fun snapshot(): Snapshot = inSpace(::snapshot)

    private fun create(dir: SecureDirectoryStream<Path>, name: Path, data: ByteArray) {
        val channel = dir.newByteChannel(name, setOf(CREATE_NEW, WRITE, NOFOLLOW_LINKS))
        try {
            channel.use {
                val buffer = ByteBuffer.wrap(data)
                while (buffer.hasRemaining()) it.write(buffer)
            }
        } catch (error: Exception) {
            dir.deleteFile(name)
            throw error
        }
    }

    // Both file tools and all preview instances use the same compare-and-replace lock.
    private fun save(
        expected: String,
        document: SpaceDocument? = null,
        change: (String) -> String,
    ): String = synchronized(writer) {
        inSpace { dir ->
            val current = snapshot(dir)
            if (current.revision != expected) throw Failure("conflict")
            val text = change(current.text)
            if (text.length > STATE_LIMIT) throw Failure("too_large")
            val bytes = text.encodeToByteArray(throwOnInvalidSequence = true)
            if (bytes.size > STATE_LIMIT) throw Failure("too_large")
            validate(text)
            val temp = Paths.get(".state-${UUID.randomUUID()}")
            create(dir, temp, bytes)
            try {
                dir.regularSize(state)
                if (document != null) document.whileActive { dir.move(temp, dir, state) }
                else dir.move(temp, dir, state)
            } finally {
                runCatching { dir.deleteFile(temp) }
            }
            revision(bytes)
        }
    }

    internal fun handle(request: String, document: SpaceDocument = SpaceDocument()): String {
        if (request == "get") {
            val current = snapshot()
            val response = "${current.revision}:${current.text}"
            return document.whileActive { response }
        }
        if (!request.startsWith("set:")) throw Failure("invalid_request")
        val split = request.indexOf(':', 4)
        if (split !in 5..68) throw Failure("invalid_request")
        return save(request.substring(4, split), document) { request.substring(split + 1) }
    }

    data class AgentResult(val success: Boolean, val output: String)

    // Only native file tools can create a draft. The page receives its submitted value in JS.
    fun agentWrite(expected: String, content: String): AgentResult =
        agentSave(expected, content) { content }

    private fun agentSave(expected: String, draft: String, change: (String) -> String): AgentResult {
        return try {
            val saved = save(expected, change = change)
            AgentResult(true, "Saved state.json | space_revision=$saved")
        } catch (e: Failure) {
            if (e.code != "conflict") return AgentResult(false, "Error: ${e.code}")
            val name = Paths.get(".state-conflict-${UUID.randomUUID()}.json")
            val recovery = runCatching {
                inSpace { create(it, name, draft.toByteArray()) }
                "Draft: /var/minis/workspace/spaces/${id.name}/$name"
            }.getOrDefault("Could not save a draft. Keep the original tool arguments.")
            AgentResult(false, "conflict: state.json changed. $recovery Read again and merge before retrying.")
        }
    }

    fun agentEdit(expected: String, draft: String, old: String, new: String, all: Boolean): AgentResult =
        agentSave(expected, draft) { current ->
            if (old.isEmpty() || expected == "missing") throw Failure("invalid_edit")
            var count = 0
            var pos = current.indexOf(old)
            while (pos >= 0) {
                count++
                pos = current.indexOf(old, pos + old.length)
            }
            if (count == 0 || (!all && count > 1)) throw Failure("invalid_edit")
            if (current.length + count.toLong() * (new.length - old.length) > STATE_LIMIT) throw Failure("too_large")
            current.replace(old, new)
        }

    class Failure(val code: String) : Exception(code)

    companion object {
        const val STATE_LIMIT = 1024 * 1024
        const val ICON_LIMIT = 512 * 1024
        /** A small compressed PNG can still describe a very large bitmap. */
        internal fun iconSampleSize(width: Int, height: Int): Int? {
            if (width !in 1..16384 || height !in 1..16384 || width.toLong() * height > 4096L * 4096) return null
            var sample = 1
            while (maxOf(width, height) > 160 * sample) sample *= 2
            return sample
        }

        private val state = Paths.get("state.json")
        private val png = byteArrayOf(-119, 80, 78, 71, 13, 10, 26, 10)
        private val end = byteArrayOf(0, 0, 0, 0, 73, 69, 78, 68, -82, 66, 96, -126) // IEND
        private val writer = Any()

        private fun revision(bytes: ByteArray) = MessageDigest.getInstance("SHA-256")
            .digest(bytes).joinToString("") { "%02x".format(it) }

        fun forAgent(filesDir: File, sessionId: String, file: File): SpaceFiles? {
            if (file.name != "state.json") return null
            val path = file.toPath().normalize()
            val name = path.parent?.fileName?.toString() ?: return null
            val root = File(filesDir, "minis-sessions/$sessionId/workspace/spaces").toPath()
            if (path.parent.parent != root || !SpaceIndex.validName(name)) return null
            return SpaceFiles(filesDir, SpaceId(sessionId, name))
        }

        // Android's org.json accepts comments and unquoted values. Validate one complete
        // JSON value (including scalars) without building a potentially huge object tree.
        private fun validate(text: String) {
            try {
                if (text.startsWith('\uFEFF')) throw Failure("invalid_json")
                JsonReader(text.reader()).use { reader ->
                    reader.strictness = Strictness.STRICT
                    // skipValue() skips checks for unescaped control characters inside strings.
                    do {
                        when (reader.peek()) {
                            JsonToken.BEGIN_ARRAY -> reader.beginArray()
                            JsonToken.END_ARRAY -> reader.endArray()
                            JsonToken.BEGIN_OBJECT -> reader.beginObject()
                            JsonToken.END_OBJECT -> reader.endObject()
                            JsonToken.NAME -> reader.nextName()
                            JsonToken.STRING, JsonToken.NUMBER -> reader.nextString()
                            JsonToken.BOOLEAN -> reader.nextBoolean()
                            JsonToken.NULL -> reader.nextNull()
                            else -> throw Failure("invalid_json")
                        }
                    } while (reader.peek() != JsonToken.END_DOCUMENT)
                }
            } catch (_: Exception) {
                throw Failure("invalid_json")
            }
        }
    }
}
