package io.github.nanomuse.storage

import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class StorageMediaTest {
    @get:Rule val tmp = TemporaryFolder()

    @Test fun clearingTheSourceOfACopyKeepsSharedPhotosAndTheOnlyCopyOfPastedText() = runBlocking {
        val dir = tmp.newFolder("media", "2026", "12", "01", "a")
        val names = listOf("shared.png", "paste.txt", "own.png", "synced.jpg", "unused.png", "tool.jpg")
        names.forEach { dir.resolve(it).writeText(it) }
        val parts = """[
          {"type":"mediaRef","value":{"relativePath":"2026/12/01/a/shared.png","mimeType":"image/png"}},
          {"type":"text","value":"![image](file:///files/media/2026/12/01/a/synced.jpg)"},
          {"type":"toolResult","value":{"mediaRef":{"relativePath":"2026/12/01/a/tool.jpg","mimeType":"image/jpeg"}}}
        ]"""
        val history = listOf(
            StorageMediaRow(1, "locked-copy", parts),
            StorageMediaRow(2, "a", parts),
            StorageMediaRow(3, "a", """[
              {"type":"text","value":"Path from a message: /media/2026/12/01/a/unused.png"},
              {"type":"mediaRef","value":{"relativePath":"2026/12/01/a/paste.txt","mimeType":"text/plain","originalFileName":"Pasted#1.txt"}},
              {"type":"mediaRef","value":{"relativePath":"2026/12/01/a/own.png","mimeType":"image/png"}}
            ]"""),
        )
        val selected = setOf("a")
        val verified = removableMedia(selected) { after -> history.filter { it.position > after }.take(1) }
        assertTrue(SessionStorage(tmp.root).clear(selected, { verified }) { true })
        assertEquals(names.toSet() - "own.png", dir.list().orEmpty().toSet())
    }

    @Test fun anInlinePhotoInALaterPageAlsoPreventsRemoval() = runBlocking {
        val rows = listOf(
            StorageMediaRow(1, "a", """[{"type":"text","value":"![x](file:///files/media/2026/12/01/a/a.png) ![y](file:///files/media/2026/12/01/a/b.png)"}]"""),
            StorageMediaRow(2, "b", """[{"type":"text","value":"![x](file:\/\/\/files\/media\/2026\/12\/01\/a\/a.png)"}]"""),
        )
        val verified = removableMedia(setOf("a")) { after -> rows.filter { it.position > after }.take(1) }
        assertEquals(setOf("2026/12/01/a/b.png"), verified)
    }
}
