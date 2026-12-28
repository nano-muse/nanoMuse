package io.github.nanomuse.storage

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.io.File
import java.io.IOException
import java.nio.file.DirectoryIteratorException
import java.nio.file.FileVisitResult.CONTINUE
import java.nio.file.Files
import java.nio.file.LinkOption.NOFOLLOW_LINKS
import java.nio.file.Path
import java.nio.file.SimpleFileVisitor
import java.nio.file.attribute.BasicFileAttributes

/** A missing measurement is unknown. Only a successful scan can report zero bytes. */
internal data class SessionSpace(val files: Long?, val media: Long?) {
    val total: Long? get() = if (files != null && media != null) files + media else null
}

/** Keep the storage query independent of message previews and model settings. */
data class StorageChat(val id: String, val title: String?)

internal class SessionStorage(filesDir: File) {
    private val files = filesDir.toPath()
    private val sessions = files.resolve("minis-sessions")
    private val media = files.resolve("media")

    companion object {
        val sections = setOf("workspace", "attachments", "offloads", "browser")
        fun validId(id: String) = id.isNotBlank() && id != "." && id != ".." &&
            id.none { it == '/' || it == '\\' || it == '\u0000' }
    }

    private fun root(id: String): Path {
        require(validId(id))
        return sessions.resolve(id)
    }

    /** A section is a bind mount in the shell. Only its children are selectable. */
    fun insideSection(id: String, directory: File): Boolean {
        if (!validId(id)) return false
        val path = directory.toPath()
        return path == path.normalize() && sections.any { path.startsWith(root(id).resolve(it)) }
    }

    // Validate ancestors too. NOFOLLOW_LINKS on just the last component is insufficient.
    fun checkDirectory(id: String, directory: File) {
        val path = directory.toPath()
        if (path != root(id) && !insideSection(id, directory)) throw IOException()
        var current = files
        for (segment in files.relativize(path)) {
            current = current.resolve(segment)
            if (!Files.isDirectory(current, NOFOLLOW_LINKS)) throw IOException()
        }
    }

    private suspend fun <T> read(timeoutMs: Long, block: suspend () -> T): T? = try {
        withTimeoutOrNull(timeoutMs) { withContext(Dispatchers.IO) { block() } }
    } catch (_: IOException) {
        null
    } catch (_: DirectoryIteratorException) {
        null
    } catch (_: SecurityException) {
        null
    }

    suspend fun shellBytes(): Long? = read(30_000) { treeBytes(files.resolve("alpine-rootfs")) }

    suspend fun databaseBytes(database: File): Long? = read(5_000) {
        listOf("", "-wal", "-shm").sumOf { suffix ->
            val path = File(database.path + suffix).toPath()
            if (Files.notExists(path, NOFOLLOW_LINKS)) 0L else {
                val attrs = Files.readAttributes(path, BasicFileAttributes::class.java, NOFOLLOW_LINKS)
                if (!attrs.isRegularFile) throw IOException()
                attrs.size()
            }
        }
    }

    suspend fun sectionBytes(id: String, name: String): Long? = read(10_000) {
        require(name in sections)
        checkDirectory(id, root(id).toFile())
        treeBytes(root(id).resolve(name))
    }

    /**
     * Don't follow Alpine's links (including /proc and parent links). A timeout cancels the
     * walk at the next entry, rather than waiting for an entire volume after leaving the page.
     */
    private suspend fun treeBytes(dir: Path): Long {
        if (Files.notExists(dir, NOFOLLOW_LINKS)) return 0L
        if (!Files.isDirectory(dir, NOFOLLOW_LINKS)) throw IOException()
        val context = currentCoroutineContext()
        var bytes = 0L
        Files.walkFileTree(dir, object : SimpleFileVisitor<Path>() {
            override fun preVisitDirectory(dir: Path, attrs: BasicFileAttributes) =
                CONTINUE.also { context.ensureActive() }

            override fun visitFile(file: Path, attrs: BasicFileAttributes) = CONTINUE.also {
                context.ensureActive()
                if (attrs.isRegularFile) bytes += attrs.size()
            }
        })
        return bytes
    }

    /** MediaStore writes media/yyyy/MM/dd/<session>/<file>. Never match a name at another depth. */
    private suspend fun mediaFolders(ids: Set<String>): Map<String, List<Path>> {
        if (Files.notExists(media, NOFOLLOW_LINKS)) return emptyMap()
        if (!Files.isDirectory(media, NOFOLLOW_LINKS)) throw IOException()
        val result = mutableMapOf<String, MutableList<Path>>()
        val context = currentCoroutineContext()
        fun visit(dir: Path, depth: Int) {
            Files.newDirectoryStream(dir).use { children ->
                for (child in children) {
                    context.ensureActive()
                    val name = child.fileName.toString()
                    if (depth == 3) {
                        if (name in ids) result.getOrPut(name) { mutableListOf() }.add(child)
                    } else if (name.length == (if (depth == 0) 4 else 2) &&
                        name.all { it in '0'..'9' } && Files.isDirectory(child, NOFOLLOW_LINKS)
                    ) {
                        visit(child, depth + 1)
                    }
                }
            }
        }
        visit(media, 0)
        return result
    }

    /** Publish completed rows as we go. A slow session can't hold the whole page indefinitely. */
    suspend fun scan(
        ids: Set<String>,
        timeoutMs: Long = 45_000,
        publish: (String, SessionSpace) -> Unit,
    ) {
        if (ids.isEmpty()) return
        val remaining = ids.toMutableSet()
        withTimeoutOrNull(timeoutMs) {
            val folders = read(10_000) { mediaFolders(ids) }
            for (id in ids) {
                val size = if (!validId(id)) SessionSpace(null, null) else {
                    val files = read(10_000) {
                        if (Files.notExists(sessions, NOFOLLOW_LINKS)) return@read 0L
                        if (!Files.isDirectory(sessions, NOFOLLOW_LINKS)) throw IOException()
                        treeBytes(root(id))
                    }
                    val media = folders?.let { index ->
                        read(10_000) { index[id].orEmpty().sumOf { treeBytes(it) } }
                    }
                    SessionSpace(files, media)
                }
                publish(id, size)
                remaining.remove(id)
            }
        }
        remaining.forEach { publish(it, SessionSpace(null, null)) }
    }

    /** Called only after the user confirms specific chats. Never delete the chat database. */
    suspend fun clear(
        ids: Set<String>,
        verifiedMedia: suspend () -> Set<String>?,
        allowed: (String) -> Boolean,
    ): Boolean = withContext(Dispatchers.IO) {
        if (ids.isEmpty() || ids.any { !validId(it) || !allowed(it) }) return@withContext false
        val folders = read(10_000) { mediaFolders(ids) } ?: return@withContext false
        // An incomplete lookup must not give permission to remove any media.
        val removable = if (folders.isEmpty()) emptySet() else verifiedMedia()
        read(120_000) {
            for (id in ids) {
                if (!allowed(id)) throw IOException()
                val session = root(id)
                checkParents(session)
                if (!Files.notExists(session, NOFOLLOW_LINKS)) deleteTree(session)
                if (removable.isNullOrEmpty()) continue
                for (dir in folders[id].orEmpty()) {
                    if (!allowed(id)) throw IOException()
                    checkParents(dir)
                    if (!Files.isDirectory(dir, NOFOLLOW_LINKS)) continue
                    // Enumerate the selected folder. A path in a message never chooses what
                    // directory to delete, and an unrecognised file is left in place.
                    Files.newDirectoryStream(dir).use { children ->
                        for (child in children) {
                            currentCoroutineContext().ensureActive()
                            if (media.relativize(child).toString() in removable &&
                                Files.isRegularFile(child, NOFOLLOW_LINKS)
                            ) Files.delete(child)
                        }
                    }
                }
            }
            removable != null
        } == true
    }

    private fun checkParents(path: Path) {
        var parent = path.parent
        while (parent != files) {
            if (parent == null || Files.isSymbolicLink(parent)) throw IOException()
            parent = parent.parent
        }
    }

    /** Only relative, direct children of the displayed session folder are ever removed. */
    suspend fun delete(
        id: String,
        directory: File,
        targets: Map<File, Any?>,
        allowed: () -> Boolean,
    ): Boolean {
        if (!insideSection(id, directory) || targets.isEmpty() || !allowed()) return false
        return read(120_000) {
            for ((file, key) in targets) {
                if (!allowed() || file.parentFile != directory || !validId(file.name)) throw IOException()
                checkDirectory(id, directory)
                val path = file.toPath()
                val attrs = Files.readAttributes(path, BasicFileAttributes::class.java, NOFOLLOW_LINKS)
                if (attrs.fileKey() != key) throw IOException()
                deleteTree(path)
            }
            true
        } == true
    }

    // walkFileTree without FOLLOW_LINKS unlinks a symlink itself, including dangling ones.
    private suspend fun deleteTree(path: Path) {
        val context = currentCoroutineContext()
        Files.walkFileTree(path, object : SimpleFileVisitor<Path>() {
            override fun preVisitDirectory(dir: Path, attrs: BasicFileAttributes) =
                CONTINUE.also { context.ensureActive() }

            override fun visitFile(file: Path, attrs: BasicFileAttributes) = CONTINUE.also {
                context.ensureActive()
                Files.delete(file)
            }

            override fun postVisitDirectory(dir: Path, exc: IOException?) = CONTINUE.also {
                if (exc != null) throw exc
                context.ensureActive()
                Files.delete(dir)
            }
        })
    }
}
