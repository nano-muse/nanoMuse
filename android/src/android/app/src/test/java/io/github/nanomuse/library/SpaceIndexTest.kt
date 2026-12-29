package io.github.nanomuse.library

import java.io.File
import java.nio.file.Files
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class SpaceIndexTest {
    @get:Rule val temp = TemporaryFolder()

    @Test fun names() {
        for (name in listOf("catalog", "商品 目录", "2026-家計簿_v2", "cafe\u0301"))
            assertTrue(name, SpaceIndex.validName(name))
        for (name in listOf("", " ", " a", "a ", ".", "..", ".a", "a/b", "a\\b", "a%2Fb", "a?", "a#", "a\n"))
            assertFalse(name, SpaceIndex.validName(name))
    }

    @Test fun onlyDirectPagesInTheirOriginalWorkspace() {
        val ws = temp.newFolder("a", "workspace")
        assertTrue(SpaceIndex.scan(ws).isEmpty())
        val other = temp.newFile("other.html").apply { writeText("other") }
        fun page(name: String) = File(ws, "spaces/$name/index.html").apply { requireNotNull(parentFile).mkdirs() }
        val catalog = page("目录").apply { writeText("catalog") }
        page("nested/app").writeText("nested")
        page(".hidden").writeText("hidden")
        page("empty").createNewFile()
        page("dir").mkdir()
        Files.createSymbolicLink(page("alias").toPath(), other.toPath())
        Files.createSymbolicLink(File(ws, "spaces/link").toPath(), catalog.toPath().parent)
        assertEquals(listOf(catalog), SpaceIndex.scan(ws))
        assertTrue(SpaceIndex.contains(ws, catalog))
        val second = temp.newFolder("b", "workspace")
        val sameName = File(second, "spaces/目录/index.html")
        requireNotNull(sameName.parentFile).mkdirs()
        sameName.writeText("second")
        assertEquals(listOf(sameName), SpaceIndex.scan(second))
        assertFalse(SpaceIndex.contains(second, catalog))
        assertTrue(catalog.delete())
        assertFalse(SpaceIndex.contains(ws, catalog))
        Files.createSymbolicLink(catalog.toPath(), other.toPath())
        assertFalse(SpaceIndex.contains(ws, catalog))
        assertTrue(SpaceIndex.scan(ws).isEmpty())
    }
}
