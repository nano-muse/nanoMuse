package io.github.nanomuse.sync

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class DocsSyncTest {
    @Test
    fun mergeMemoryMarkdownPreservesRemoteAndAppendsUniqueLocalBullets() {
        val remote = "# Memory\n- Lives in Shanghai\n- Uses macOS\n"
        val local = "# Memory\n- uses macos\n- Prefers concise answers\n"
        val merged = DocsSync.mergeMemoryMarkdown(local, remote)
        assertTrue(merged.contains("Lives in Shanghai"))
        assertTrue(merged.contains("Uses macOS"))
        assertTrue(merged.contains("Prefers concise answers"))
        val macosCount = Regex("macos", RegexOption.IGNORE_CASE).findAll(merged).count()
        assertEquals(1, macosCount)
    }

    @Test
    fun mergeMemoryMarkdownHandlesEmptyRemote() {
        val merged = DocsSync.mergeMemoryMarkdown("- Local fact", "")
        assertEquals("- Local fact\n", merged)
    }

    @Test
    fun sha256HexMatchesStandardDigest() {
        assertEquals(
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            DocsSync.sha256Hex(""),
        )
    }
}
