package io.github.nanomuse.avatar

import android.graphics.Bitmap
import io.github.nanomuse.ui.avatar.AgentMood
import java.io.File
import java.io.OutputStream
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.mockito.Mockito

class OwnPhotoTest {
    @get:Rule val tmp = TemporaryFolder()

    private fun loadAccount(): File = tmp.newFolder().also {
        AvatarStore.useDirForTests(it)
        OwnPhoto.rescan()
    }

    @After fun clearSelection() {
        loadAccount()
    }

    private fun photo(contents: String, success: Boolean = true): Bitmap {
        val bitmap = Mockito.mock(Bitmap::class.java)
        Mockito.doAnswer { call ->
            call.getArgument<OutputStream>(2).write(contents.toByteArray())
            success
        }.`when`(bitmap).compress(Mockito.any(), Mockito.anyInt(), Mockito.any())
        return bitmap
    }

    @Test fun `first photo needs no studio folder and stays out of sharing and export`() = runBlocking {
        val root = loadAccount()
        assertTrue(root.delete())
        assertTrue(OwnPhoto.replace(OwnPhoto.current.value, photo("local")))
        assertNotNull(OwnPhoto.current.value.image)
        assertFalse(AvatarStore.baseFile().exists())
        assertTrue(AgentMood.entries.none { AvatarStore.moodFile(it).exists() })
        assertTrue(AvatarExport.collect(root, "batch").isEmpty())

        AvatarStore.baseFile().writeText("account")
        OwnClip.clipFile().writeText("video")
        assertTrue(OwnPhoto.replace(OwnPhoto.current.value, photo("replacement")))
        assertEquals("replacement", File(root, "own-photo.png").readText())
        assertTrue(OwnPhoto.replace(OwnPhoto.current.value, null))
        assertNull(OwnPhoto.current.value.image)
        assertFalse(File(root, "own-photo.png").exists())
        assertEquals("account", AvatarStore.baseFile().readText())
        assertEquals("video", OwnClip.clipFile().readText())
    }

    @Test fun `failed replacement leaves the previous photo and no partial file`() = runBlocking {
        val root = loadAccount()
        assertTrue(OwnPhoto.replace(OwnPhoto.current.value, photo("first")))
        val previous = OwnPhoto.current.value
        assertFalse(OwnPhoto.replace(previous, photo("partial", success = false)))
        assertSame(previous, OwnPhoto.current.value)
        assertEquals(listOf("own-photo.png"), root.list()!!.toList())
        assertEquals("first", File(root, "own-photo.png").readText())
    }

    @Test fun `a preview from the previous account cannot change the new account`() = runBlocking {
        loadAccount()
        val old = OwnPhoto.current.value
        val next = loadAccount()
        assertFalse(OwnPhoto.replace(old, photo("old")))
        assertTrue(next.list()!!.isEmpty())
        assertTrue(OwnPhoto.replace(OwnPhoto.current.value, photo("new")))
        assertFalse(OwnPhoto.replace(old, null))
        assertEquals("new", File(next, "own-photo.png").readText())
    }

    @Test fun `leaving hides the saved photo before moving files and drops a pending replacement`() = runBlocking {
        val oldFolder = loadAccount()
        assertTrue(OwnPhoto.replace(OwnPhoto.current.value, photo("old")))
        val picking = OwnPhoto.current.value
        OwnPhoto.accountLeaving()
        assertNull(OwnPhoto.current.value.image)
        assertFalse(OwnPhoto.replace(picking, photo("late")))
        assertEquals("old", File(oldFolder, "own-photo.png").readText())

        loadAccount()
        assertNull(OwnPhoto.current.value.image)
        assertFalse(OwnPhoto.replace(picking, photo("late")))
    }
}
