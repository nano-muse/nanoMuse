package io.github.nanomuse.storage

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.nio.file.Files
import java.nio.file.LinkOption.NOFOLLOW_LINKS
import java.nio.file.attribute.BasicFileAttributes

class SessionStorageTest {
    @get:Rule val tmp = TemporaryFolder()
    private val storage get() = SessionStorage(tmp.root)
    private val File.parentFolder get() = requireNotNull(parentFile)
    private fun file(path: String, text: String) = File(tmp.root, path).apply {
        parentFolder.mkdirs()
        writeText(text)
    }

    private fun key(file: File) =
        Files.readAttributes(file.toPath(), BasicFileAttributes::class.java, NOFOLLOW_LINKS).fileKey()

    @Test fun scansIndependentAreasAndSkipsAlpineSymlinkCycles() = runBlocking {
        val shell = file("alpine-rootfs/bin/app", "123")
        Files.createSymbolicLink(shell.parentFolder.resolve("link").toPath(), tmp.root.toPath())
        val db = file("databases/minis.db", "12345")
        file("databases/minis.db-wal", "12")
        file("databases/minis.db-shm", "1")
        file("minis-sessions/a/workspace/result", "abc")
        file("media/2026/12/01/a/picture", "abcd")
        file("media/2026/12/02/a/second", "123")
        file("media/2026/12/01/b/other", "unrelated")
        file("media/random/a/not-media", "not media")
        val sizes = mutableMapOf<String, SessionSpace>()
        storage.scan(setOf("a", "empty"), publish = sizes::put)
        assertEquals(3L, storage.shellBytes())
        assertEquals(8L, storage.databaseBytes(db))
        assertEquals(3L, storage.sectionBytes("a", "workspace"))
        assertEquals(SessionSpace(3, 7), sizes["a"])
        assertEquals(SessionSpace(0, 0), sizes["empty"])
    }

    @Test fun timeoutAndInvalidPathsNeverLookLikeEmptySessions() = runBlocking {
        file("minis-sessions/a/workspace/keep", "ok")
        Files.createSymbolicLink(tmp.root.resolve("minis-sessions/b").toPath(), tmp.root.toPath())
        val sizes = mutableMapOf<String, SessionSpace>()
        storage.scan(setOf("a", "c"), timeoutMs = 0, publish = sizes::put)
        storage.scan(setOf("../a", "b"), publish = sizes::put)
        assertEquals(4, sizes.size)
        assertTrue(sizes.values.all { it.total == null })
    }

    @Test fun removesOnlySelectedContentsOfTheCurrentSectionAndNeverFollowsLinks() = runBlocking {
        val keep = file("minis-sessions/b/workspace/source", "keep")
        val output = file("minis-sessions/a/workspace/result.mp4", "video")
        val frames = file("minis-sessions/a/workspace/frames/0001.png", "image").parentFolder
        val extra = file("minis-sessions/a/workspace/scratch", "temp")
        val workspace = frames.parentFolder
        Files.createSymbolicLink(frames.resolve("link").toPath(), keep.parentFolder.toPath())
        Files.createSymbolicLink(workspace.resolve("escape").toPath(), keep.parentFolder.toPath())
        val escaped = workspace.resolve("escape/source")
        assertFalse(storage.delete("a", escaped.parentFolder, mapOf(escaped to key(keep))) { true })
        assertFalse(storage.delete("a", workspace, mapOf(keep to key(keep))) { true })
        assertFalse(storage.delete("a", workspace.parentFolder, mapOf(workspace to key(workspace))) { true })
        assertFalse(storage.delete("a", workspace, mapOf(extra to key(extra))) { false })
        assertTrue(storage.delete("a", workspace, mapOf(frames to key(frames), extra to key(extra))) { true })
        assertFalse(frames.exists())
        assertFalse(extra.exists())
        assertEquals("video", output.readText())
        assertEquals("keep", keep.readText())
    }

    @Test fun refusesAReplacedDirectoryAfterConfirmation() = runBlocking {
        val original = file("minis-sessions/a/workspace/frames/frame", "frame").parentFolder
        val stamp = key(original)
        Files.move(original.toPath(), original.parentFolder.resolve("old").toPath())
        val current = file("minis-sessions/a/workspace/frames/new", "new")
        assertFalse(storage.delete("a", original.parentFolder, mapOf(original to stamp)) { true })
        assertTrue(current.exists())
    }

    @Test fun clearSelectedChatFilesChecksAllOwnersBeforeDeletingAndPreservesOtherMedia() = runBlocking {
        val keep = file("media/2026/12/01/c/keep", "keep")
        val db = file("databases/minis.db", "messages")
        val one = file("minis-sessions/a/workspace/frames/frame", "image")
        val two = file("media/2026/12/01/b/picture", "image")
        val unverified = file("media/2026/12/01/b/unverified", "keep")
        val verified: suspend () -> Set<String> = { setOf("2026/12/01/b/picture") }
        val other = file("media/unrelated/b/source", "other")
        Files.createSymbolicLink(one.parentFolder.resolve("link").toPath(), keep.parentFolder.toPath())
        assertFalse(storage.clear(setOf("a", "b"), verified) { it != "b" })
        assertFalse(storage.clear(setOf("a", ".."), verified) { true })
        assertTrue(one.exists())
        assertTrue(storage.clear(setOf("a", "b"), verified) { true })
        assertFalse(one.exists())
        assertFalse(two.exists())
        assertTrue(unverified.exists())
        assertEquals("keep", keep.readText())
        assertEquals("messages", db.readText())
        assertTrue(other.exists())
    }

    @Test fun incompleteReferenceCheckKeepsMediaAndReportsPartialCleanup() = runBlocking {
        val frame = file("minis-sessions/a/workspace/frames/1.png", "frame")
        val picture = file("media/2026/12/01/a/upload.png", "media")
        assertFalse(storage.clear(setOf("a"), { null }) { true })
        assertFalse(frame.exists())
        assertEquals("media", picture.readText())
    }
}
