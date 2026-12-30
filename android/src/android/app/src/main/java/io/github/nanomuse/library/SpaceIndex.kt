package io.github.nanomuse.library

import java.io.File
import java.nio.file.Files
import java.nio.file.LinkOption.NOFOLLOW_LINKS

/** Only direct entries in the supplied session workspace. Never walk through a link. */
object SpaceIndex {
    private val namePattern = Regex("""[\p{L}\p{N}][\p{L}\p{N}\p{M} _-]*""")

    fun validName(name: String) = !name.endsWith(' ') && namePattern.matches(name)

    private fun directory(file: File) = Files.isDirectory(file.toPath(), NOFOLLOW_LINKS)

    private fun root(workspace: File): File? {
        val spaces = File(workspace, "spaces")
        val session = workspace.parentFile ?: return null
        if (session.parentFile?.let(::directory) != true || !directory(session) || !directory(workspace)) return null
        return spaces.takeIf(::directory)
    }

    private fun page(folder: File): File? {
        if (!validName(folder.name) || !directory(folder)) return null
        return File(folder, "index.html").takeIf {
            Files.isRegularFile(it.toPath(), NOFOLLOW_LINKS) && it.length() > 0
        }
    }

    fun scan(workspace: File): List<File> =
        root(workspace)?.listFiles().orEmpty().mapNotNull(::page)

    /** Recheck the exact entry on tap in case the agent has removed or replaced it. */
    fun contains(workspace: File, file: File): Boolean {
        val folder = file.parentFile ?: return false
        val spaces = root(workspace) ?: return false
        return folder.parentFile == spaces && page(folder) == file
    }
}
