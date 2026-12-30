package io.github.nanomuse.library

import io.github.nanomuse.account.AccountScope
import java.io.File
import java.nio.file.Files
import java.util.Base64
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class SpaceFilesTest {
    @get:Rule val temp = TemporaryFolder()

    private fun space(sid: String = "a", name: String = "目录"): SpaceFiles =
        SpaceFiles(temp.root, SpaceId(sid, name)).also {
            it.page.parentFile!!.mkdirs()
            it.page.writeText("page")
        }

    @Test fun stateIsOneStrictFreshDocument() {
        val files = space()
        val state = File(files.page.parent, "state.json")
        assertEquals("missing:null", files.handle("get"))
        assertFalse(state.exists())
        for (json in listOf("null", "false", "12", "\"你好\"", "[1]", """{"n":2}""")) {
            val saved = files.handle("set:${files.snapshot().revision}:$json")
            assertEquals("$saved:$json", files.handle("get"))
            assertEquals(json, state.readText())
        }
        state.writeText("3")
        assertEquals("3", files.snapshot().text)
        for (bad in listOf("", " ", "NaN", "01", "true false", "{a:1}", "[1,]", "/* hi */ 0", "\"a\nb\"")) {
            assertThrows(bad, SpaceFiles.Failure::class.java) { files.handle("set:${files.snapshot().revision}:$bad") }
            assertEquals("3", state.readText())
        }
        for (bad in listOf("{".toByteArray(), byteArrayOf(34, -1, 34))) {
            state.writeBytes(bad)
            assertEquals("invalid_json", assertThrows(SpaceFiles.Failure::class.java) { files.snapshot().text }.code)
            assertArrayEquals(bad, state.readBytes())
        }
    }

    @Test fun sizeIsBoundedInUtf8Bytes() {
        val files = space()
        val exact = "\"" + "a".repeat(SpaceFiles.STATE_LIMIT - 2) + "\""
        files.handle("set:missing:$exact")
        assertEquals(exact, files.snapshot().text)
        val over = exact.replaceFirst("a", "界")
        assertEquals("too_large", assertThrows(SpaceFiles.Failure::class.java) { files.handle("set:${files.snapshot().revision}:$over") }.code)
        assertEquals(exact, files.snapshot().text)
        File(files.page.parent, "state.json").writeText(over)
        assertEquals("too_large", assertThrows(SpaceFiles.Failure::class.java) { files.snapshot().text }.code)
    }

    @Test fun bridgeCannotRedirectOrFollowReplacedComponents() {
        val files = space()
        val other = space("b")
        other.handle("set:missing:42")
        assertTrue(files.accepts(true, "file", "", files.page.path))
        assertFalse(files.accepts(false, "file", "", files.page.path))
        assertFalse(files.accepts(true, "file", "", other.page.path))
        assertFalse(files.accepts(true, "https", "example.org", files.page.path))
        assertFalse(files.accepts(true, "file", "remote", files.page.path))
        for (id in listOf(SpaceId("../b", "目录"), SpaceId("a", "../other"), SpaceId("a", "a/b")))
            assertThrows(IllegalArgumentException::class.java) { SpaceFiles(temp.root, id) }
        for (bad in listOf("get:../other", "set:../state.json", "delete", "get:state.json"))
            assertThrows(SpaceFiles.Failure::class.java) { files.handle(bad) }

        fun rejected() {
            assertThrows(Exception::class.java) { files.snapshot().text }
            assertThrows(Exception::class.java) { files.handle("set:missing:1") }
            assertNull(files.icon())
            assertEquals("42", other.snapshot().text)
        }
        val state = File(files.page.parent, "state.json")
        state.mkdir()
        rejected()
        assertTrue(state.delete())
        Files.createSymbolicLink(state.toPath(), File(other.page.parent, "state.json").toPath())
        rejected()
        assertTrue(state.delete())
        assertTrue(files.page.delete())
        rejected()
        val folder = files.page.parentFile!!
        assertTrue(folder.delete())
        Files.createSymbolicLink(folder.toPath(), other.page.toPath().parent)
        rejected()
    }

    @Test fun linkedSessionsRootCannotSupplyPagesOrState() {
        val files = space()
        val root = File(temp.root, "minis-sessions")
        val moved = File(temp.root, "moved")
        assertTrue(root.renameTo(moved))
        Files.createSymbolicLink(root.toPath(), moved.toPath())
        assertTrue(SpaceIndex.scan(files.workspace).isEmpty())
        assertFalse(SpaceIndex.contains(files.workspace, files.page))
        assertThrows(Exception::class.java) { files.handle("set:missing:1") }
    }

    private fun agent(page: SpaceFiles): SpaceFiles {
        val file = File(page.page.parent, "state.json")
        assertNull(SpaceFiles.forAgent(temp.root, page.id.sessionId, page.page))
        assertNull(SpaceFiles.forAgent(temp.root, "other", file))
        return requireNotNull(SpaceFiles.forAgent(temp.root, page.id.sessionId, file))
    }

    @Test fun pageSavesFirstAndAgentGetsItsWholeDraftBack() {
        val page = space()
        val agent = agent(page)
        page.handle("set:missing:0")
        val read = agent.snapshot()
        val base = page.handle("get").substringBefore(':')
        assertEquals(read.revision, base)
        val saved = page.handle("set:$base:1")
        val draft = """{"n":2,"note":"未保存"}"""
        val result = agent.agentWrite(read.revision, draft)
        assertFalse(result.success)
        assertTrue(result.output.startsWith("conflict"))
        val recovery = page.page.parentFile!!.listFiles()!!.single { it.name.startsWith(".state-conflict-") }
        assertTrue(result.output.contains(recovery.name))
        assertEquals(draft, recovery.readText())
        assertEquals("$saved:1", page.handle("get"))
        assertTrue(agent.agentWrite(saved, "3").success)
        assertEquals("3", page.snapshot().text)
    }

    @Test fun agentSavesFirstAndPageCannotRetryOverTheNewRevision() {
        val page = space()
        val agent = agent(page)
        page.handle("set:missing:0")
        val base = page.handle("get").substringBefore(':')
        assertTrue(agent.agentWrite(agent.snapshot().revision, "null").success)
        val draft = """{"count":3}"""
        repeat(2) {
            val error = assertThrows(SpaceFiles.Failure::class.java) { page.handle("set:$base:$draft") }
            assertEquals("conflict", error.code)
            assertEquals("null", File(page.page.parent, "state.json").readText())
        }
        val fresh = page.handle("get").substringBefore(':')
        assertNotEquals(base, fresh)
        page.handle("set:$fresh:$draft")
        assertEquals(draft, agent.snapshot().text)
    }

    @Test fun staleEditIsKeptEvenWhenTheOldStringStillMatches() {
        val page = space()
        val agent = agent(page)
        val base = page.handle("set:missing:[1]")
        val saved = page.handle("set:$base:[1,2]")
        val patch = """{"old_string":"1","new_string":"3"}"""
        val result = agent.agentEdit(base, patch, "1", "3", false)
        assertFalse(result.success)
        assertTrue(result.output.contains("conflict"))
        assertEquals(patch, page.page.parentFile!!.listFiles()!!.single { it.name.startsWith(".state-conflict-") }.readText())
        assertEquals("[1,2]", agent.snapshot().text)
        assertTrue(agent.agentEdit(saved, patch, "1", "3", false).success)
        assertEquals("[3,2]", agent.snapshot().text)
    }

    @Test fun missingIsDistinctFromJsonNullAndDeletionIsAConflict() {
        val page = space()
        val saved = page.handle("set:missing:null")
        assertNotEquals("missing", saved)
        assertEquals("conflict", assertThrows(SpaceFiles.Failure::class.java) { page.handle("set:missing:1") }.code)
        assertTrue(File(page.page.parent, "state.json").delete())
        assertEquals("conflict", assertThrows(SpaceFiles.Failure::class.java) { page.handle("set:$saved:1") }.code)
        assertEquals("missing:null", page.handle("get"))
    }

    @Test fun closingOrReloadingRetiresQueuedRequestsEvenAtTheSameRevision() {
        val page = space()
        val old = SpaceDocument()
        val revision = page.handle("set:missing:1", old)
        old.retire()
        for (request in listOf("get", "set:$revision:2")) {
            val error = assertThrows(SpaceFiles.Failure::class.java) { page.handle(request, old) }
            assertEquals("unavailable", error.code)
        }
        assertEquals(listOf("index.html", "state.json"), page.page.parentFile!!.list()!!.sorted())
        val fresh = SpaceDocument()
        assertEquals("$revision:1", page.handle("get", fresh))
        page.handle("set:$revision:3", fresh)
        assertEquals("3", agent(page).snapshot().text)
    }

    @Test fun simultaneousSavesCannotBothCommit() {
        val page = space()
        val agent = agent(page)
        val start = java.util.concurrent.CyclicBarrier(2)
        val pool = java.util.concurrent.Executors.newFixedThreadPool(2)
        try {
            val fromPage = pool.submit<Boolean> {
                start.await()
                try {
                    page.handle("set:missing:1")
                    true
                } catch (error: SpaceFiles.Failure) {
                    assertEquals("conflict", error.code)
                    false
                }
            }
            val fromAgent = pool.submit<Boolean> {
                start.await()
                val result = agent.agentWrite("missing", "2")
                if (!result.success) assertTrue(result.output.startsWith("conflict"))
                result.success
            }
            assertNotEquals(fromPage.get(), fromAgent.get())
            assertEquals(if (fromPage.get()) "1" else "2", page.snapshot().text)
        } finally {
            pool.shutdownNow()
        }
    }

    @Test fun iconOnlyReadsSmallPngFiles() {
        val files = space()
        val png = Base64.getDecoder().decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
        val icon = File(files.page.parent, "icon.png")
        assertNull(files.icon())
        icon.writeText("broken")
        assertNull(files.icon())
        icon.writeBytes(png.copyOf(png.size - 1))
        assertNull(files.icon())
        icon.writeBytes(png)
        assertArrayEquals(png, files.icon())
        icon.writeBytes(png + ByteArray(SpaceFiles.ICON_LIMIT) + png.takeLast(12).toByteArray())
        assertNull(files.icon())
        assertTrue(icon.delete())
        val target = temp.newFile("elsewhere").apply { writeBytes(png) }
        Files.createSymbolicLink(icon.toPath(), target.toPath())
        assertNull(files.icon())
    }

    @Test fun pinsPreserveSessionAndOrderAcrossRestartsAndStayAccountScoped() {
        val pins = (0..999).map { SpaceId("chat$it", "同名") }
        val saved = SpacePins.encode(pins + pins.first() + SpaceId("..", "invalid"))
        assertEquals(pins, SpacePins.decode(saved))
        assertTrue(SpacePins.decode("bad").isEmpty())
        assertTrue(AccountScope.isAccountPref(SpacePins.key("a")))
        assertNotEquals(SpacePins.key("a"), SpacePins.key("b"))
        assertNotEquals(SpacePins.key("a"), SpacePins.key(AccountScope.LOCAL))
    }

    @Test fun firstSignInKeepsOnlyPinsForChatsThatActuallyMove() {
        val first = SpaceId("chat1", "同名")
        val second = SpaceId("chat2", "同名")
        val stale = SpaceId("removed", "old")
        val local = SpacePins.encode(listOf(second, first, stale))
        val owned = SpacePins.encode(listOf(first))
        assertEquals(listOf(second), SpacePins.decode(SpacePins.inherit(null, local, setOf("chat2"))))
        assertEquals(listOf(first, second), SpacePins.decode(SpacePins.inherit(owned, local, setOf("chat1", "chat2"))))
        assertEquals(listOf(first), SpacePins.decode(SpacePins.inherit(owned, local, emptySet())))
    }

    @Test fun iconSamplingBoundsDecodedPixelsIndependentlyOfFileSize() {
        assertNull(SpaceFiles.iconSampleSize(0, 160))
        assertNull(SpaceFiles.iconSampleSize(16384, 16384))
        assertNull(SpaceFiles.iconSampleSize(Int.MAX_VALUE, 100))
        assertEquals(1, SpaceFiles.iconSampleSize(160, 160))
        assertEquals(4, SpaceFiles.iconSampleSize(321, 16))
        assertEquals(32, SpaceFiles.iconSampleSize(4096, 4096))
    }
}
