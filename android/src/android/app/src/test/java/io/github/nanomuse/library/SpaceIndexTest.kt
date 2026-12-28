package io.github.nanomuse.library

import io.github.nanomuse.account.AccountScope
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import java.io.File
import java.nio.file.Files

class SpaceIndexTest {
    private lateinit var tempRoot: File

    @Before
    fun setUp() {
        tempRoot = Files.createTempDirectory("nanomuse-spaces-test").toFile()
    }

    @After
    fun tearDown() {
        tempRoot.deleteRecursively()
    }

    @Test
    fun `name validation accepts lowercase letters digits and interior hyphens`() {
        val valid = listOf(
            "a",
            "0",
            "budget",
            "trip-2026",
            "daily-habit-tracker",
            "a".repeat(SpaceIndex.MAX_NAME_LENGTH),
        )
        for (name in valid) {
            assertTrue("expected valid: $name", SpaceIndex.isValidName(name))
        }

        val invalid = listOf(
            "",
            "-",
            "--",
            "-leading",
            "trailing-",
            "UpperCase",
            "camelCase",
            "under_score",
            "has space",
            "dot.name",
            "..",
            ".",
            "a/b",
            "中文",
            "café",
            "a".repeat(SpaceIndex.MAX_NAME_LENGTH + 1),
        )
        for (name in invalid) {
            assertFalse("expected invalid: $name", SpaceIndex.isValidName(name))
        }
    }

    @Test
    fun `title extraction handles entities whitespace comments missing and long titles`() {
        assertEquals(
            "Trip & Budget",
            SpaceIndex.extractTitle("<html><head><title>Trip &amp; Budget</title></head></html>"),
        )
        assertEquals(
            "Weekly Review",
            SpaceIndex.extractTitle("<TITLE lang=\"en\">\n  Weekly\t  Review\n</TITLE >"),
        )
        assertEquals(
            "Real <App>",
            SpaceIndex.extractTitle("<!-- <title>Ignored</title> --><title>Real &lt;App&gt;</title>"),
        )
        assertEquals(
            "Tom &amp; Jerry",
            SpaceIndex.extractTitle("<title>Tom &amp;amp; Jerry</title>"),
        )
        assertEquals(
            "Actual",
            SpaceIndex.extractTitle("<titlebar>Not a title</titlebar><title>Actual</title>"),
        )
        // Characters whose lowercase expands in UTF-16 (Turkish dotted I) must not shift indices.
        assertEquals(
            "Trip",
            SpaceIndex.extractTitle("<p>İstanbul</p><title>Trip</title>"),
        )
        assertNull(SpaceIndex.extractTitle("<html><body>No title</body></html>"))
        assertNull(SpaceIndex.extractTitle("<title>   \n\t </title>"))
        assertNull(SpaceIndex.extractTitle("<title/>"))

        val longTitle = "x".repeat(120)
        val clipped = SpaceIndex.extractTitle("<title>$longTitle</title>")
        assertNotNull(clipped)
        assertEquals(SpaceIndex.MAX_TITLE_LENGTH, clipped!!.codePointCount(0, clipped.length))
        assertTrue(clipped.endsWith("…"))

        // Surrogate-pair characters (emoji) are truncated on code-point boundaries, never split.
        val emojiTitle = "🧭".repeat(100)
        val clippedEmoji = SpaceIndex.extractTitle("<title>$emojiTitle</title>")
        assertNotNull(clippedEmoji)
        assertEquals(SpaceIndex.MAX_TITLE_LENGTH, clippedEmoji!!.codePointCount(0, clippedEmoji.length))
        assertTrue(clippedEmoji.endsWith("…"))
    }

    @Test
    fun `readTitle handles missing files and malformed utf-8 bytes without crashing`() {
        assertNull(SpaceIndex.readTitle(File(tempRoot, "missing.html")))

        val mixed = File(tempRoot, "mixed.html")
        val prefix = "<title>预算表</title>".toByteArray(Charsets.UTF_8)
        mixed.writeBytes(prefix + byteArrayOf(0xFF.toByte(), 0xFE.toByte(), 0x80.toByte()))
        assertEquals("预算表", SpaceIndex.readTitle(mixed))
    }

    @Test
    fun `scan returns empty when spaces directory is missing or empty`() {
        val ws = File(tempRoot, "ws").apply { mkdirs() }
        assertTrue(SpaceIndex.scanWorkspace(ws, "s1").isEmpty())

        File(ws, "spaces").mkdirs()
        assertTrue(SpaceIndex.scanWorkspace(ws, "s1").isEmpty())
    }

    @Test
    fun `scan filters invalid names missing index directories and symlinks`() {
        val ws = File(tempRoot, "ws").apply { mkdirs() }
        val spaces = File(ws, "spaces").apply { mkdirs() }

        writeSpace(ws, "budget", "<html><title>Monthly Budget</title></html>")
        writeSpace(ws, "notes", "<html><body>No title</body></html>")
        File(spaces, "missing-index").mkdirs()
        File(spaces, "dir-index/index.html").mkdirs()
        writeSpace(ws, "BadName", "<title>Upper</title>")
        writeSpace(ws, "bad_name", "<title>Underscore</title>")
        writeSpace(ws, "-leading", "<title>Dash</title>")

        // Symlinked directory pointing outside workspace
        val outside = File(tempRoot, "outside").apply { mkdirs() }
        val outsideHtml = File(outside, "index.html").apply { writeText("<title>Escape</title>") }
        Files.createSymbolicLink(File(spaces, "linked-dir").toPath(), outside.toPath())

        // Broken symlink
        Files.createSymbolicLink(File(spaces, "broken-link").toPath(), File(tempRoot, "nope").toPath())

        // Symlinked index.html inside a valid directory
        val linkedFileDir = File(spaces, "linked-file").apply { mkdirs() }
        Files.createSymbolicLink(File(linkedFileDir, "index.html").toPath(), outsideHtml.toPath())

        val found = SpaceIndex.scanWorkspace(ws, "s1", "Main")
        assertEquals(setOf("budget", "notes"), found.map { it.name }.toSet())
        val byName = found.associateBy { it.name }
        assertEquals("Monthly Budget", byName.getValue("budget").title)
        assertEquals("minis://workspace/spaces/budget/index.html", byName.getValue("budget").minisUrl)
        assertEquals("notes", byName.getValue("notes").title)
    }

    @Test
    fun `scan skips symlinked spaces root directory`() {
        val ws = File(tempRoot, "ws").apply { mkdirs() }
        val outsideSpaces = File(tempRoot, "real-spaces").apply { mkdirs() }
        val demo = File(outsideSpaces, "demo").apply { mkdirs() }
        File(demo, "index.html").writeText("<title>Demo</title>")
        Files.createSymbolicLink(File(ws, "spaces").toPath(), outsideSpaces.toPath())

        assertTrue(SpaceIndex.scanWorkspace(ws, "s1").isEmpty())
    }

    @Test
    fun `scanSessionsRoot respects account isolation and sorts deterministically`() {
        val sessionsRoot = File(tempRoot, "minis-sessions").apply { mkdirs() }
        val wsA = File(sessionsRoot, "a1/workspace").apply { mkdirs() }
        val wsB = File(sessionsRoot, "a2/workspace").apply { mkdirs() }
        val wsOther = File(sessionsRoot, "b1/workspace").apply { mkdirs() }

        val tOld = 1_700_000_000_000L
        val tSame = 1_700_001_000_000L
        val tNew = 1_700_002_000_000L

        writeSpace(wsA, "zeta", "<title>Zeta</title>", tSame)
        writeSpace(wsA, "alpha", "<title>Alpha A</title>", tSame)
        writeSpace(wsB, "alpha", "<title>Alpha B</title>", tSame)
        writeSpace(wsB, "newest", "<title>Newest</title>", tNew)
        writeSpace(wsA, "oldest", "<title>Oldest</title>", tOld)
        writeSpace(wsOther, "secret", "<title>Secret</title>", tNew)

        val titles = mapOf("a1" to "Chat A1", "a2" to "Chat A2", "b1" to "Other Account")
        val owners = mapOf("a1" to "acc_a", "a2" to "acc_a", "b1" to "acc_b")
        val hidden = AccountScope.reconcile(titles.keys.toList(), owners, emptyMap(), "acc_a").hidden

        val found = SpaceIndex.scanSessionsRoot(sessionsRoot, titles, hidden)
        assertEquals(
            listOf("a2/newest", "a1/alpha", "a2/alpha", "a1/zeta", "a1/oldest"),
            found.map { it.id },
        )
    }

    @Test
    fun `large number of spaces sorts stably and respects entry cap`() {
        val ws = File(tempRoot, "many").apply { mkdirs() }
        val sameTime = 1_700_000_000_000L
        for (i in 29 downTo 0) {
            val name = "space-%03d".format(i)
            writeSpace(ws, name, "<title>Space $i</title>", sameTime)
        }
        val capped = SpaceIndex.scanWorkspace(ws, "s1", maxEntries = 10)
        assertEquals(10, capped.size)
        assertEquals((0 until 10).map { "space-%03d".format(it) }, capped.map { it.name })
    }

    @Test
    fun `prompt sentence names spaces path and is wired into ChatViewModel`() {
        assertTrue(SpaceIndex.PROMPT_SENTENCE.contains("/var/minis/workspace/spaces/<name>/index.html"))
        assertTrue(SpaceIndex.PROMPT_SENTENCE.contains("minis://workspace/spaces/<name>/index.html"))
        val vm = listOf(
            "src/main/java/com/openminis/app/ui/chat/ChatViewModel.kt",
            "app/src/main/java/com/openminis/app/ui/chat/ChatViewModel.kt",
        ).map(::File).first { it.exists() }.readText()
        assertTrue(vm.contains("SpaceIndex.PROMPT_SENTENCE"))
    }

    private fun writeSpace(ws: File, name: String, html: String, modifiedMs: Long? = null) {
        val dir = File(File(ws, "spaces"), name).apply { mkdirs() }
        val index = File(dir, "index.html")
        index.writeText(html)
        if (modifiedMs != null) {
            index.setLastModified(modifiedMs)
        }
    }
}
