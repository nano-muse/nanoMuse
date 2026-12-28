package io.github.nanomuse.avatar

import io.github.nanomuse.avatar.OwnClip.Probe
import io.github.nanomuse.avatar.OwnClip.Refusal
import io.github.nanomuse.ui.avatar.AgentMood
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.assertThrows
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/** The rule for a clip of one's own (#324) and what the store does with the files. */
class OwnClipTest {
    @get:Rule val tmp = TemporaryFolder()

    private fun ok(
        container: String? = "video/mp4",
        codec: String? = OwnClip.H264,
        durationMs: Long? = 8_000L,
        bytes: Long? = 4L * 1024 * 1024,
    ) = Probe(container, codec, durationMs, bytes)

    @Test fun `an H264 MP4 within the limits is taken`() {
        assertNull(OwnClip.check(ok()))
    }

    @Test fun `a MOV with H264 video is taken too`() {
        assertNull(OwnClip.check(ok(container = "video/quicktime")))
    }

    @Test fun `a clip that rounds down to 15 seconds is taken and 16 seconds is not`() {
        assertNull(OwnClip.check(ok(durationMs = 15_000L)))
        assertNull(OwnClip.check(ok(durationMs = 15_500L)))
        assertNull(OwnClip.check(ok(durationMs = 15_999L)))
        assertEquals(Refusal.TOO_LONG, OwnClip.check(ok(durationMs = 16_000L)))
        assertEquals(Refusal.TOO_LONG, OwnClip.check(ok(durationMs = 60_000L)))
    }

    @Test fun `a picture or a text file has no video track and is a format refusal`() {
        // what probe() returns for a JPEG: the retriever gives a container and no length, the extractor no video track
        assertEquals(Refusal.FORMAT, OwnClip.check(Probe("image/jpeg", null, null, 300_000L)))
        // a text file: nothing can be read of it but its size
        assertEquals(Refusal.FORMAT, OwnClip.check(Probe(null, null, null, 12L)))
        // an audio-only MP4: a container and a length, but no video track
        assertEquals(Refusal.FORMAT, OwnClip.check(Probe("video/mp4", null, 8_000L, 300_000L)))
    }

    @Test fun `a HEVC MOV and VP9 WebM clip are taken too`() {
        assertNull(OwnClip.check(ok(container = "video/quicktime", codec = "video/hevc")))
        assertNull(OwnClip.check(ok(container = "video/mp4", codec = "video/hevc")))
        assertNull(OwnClip.check(ok(container = "video/webm", codec = "video/x-vnd.on2.vp9")))
    }

    @Test fun `30 MB is the largest file taken`() {
        assertNull(OwnClip.check(ok(bytes = OwnClip.MAX_BYTES)))
        assertEquals(Refusal.TOO_LARGE, OwnClip.check(ok(bytes = OwnClip.MAX_BYTES + 1)))
        assertEquals(30L * 1024 * 1024, OwnClip.MAX_BYTES)
        assertEquals(15, OwnClip.MAX_SECONDS)
    }

    @Test fun `another codec or container is a format refusal`() {
        assertEquals(Refusal.FORMAT, OwnClip.check(ok(codec = "video/av01")))
        assertEquals(Refusal.FORMAT, OwnClip.check(ok(codec = "video/x-unknown")))
        assertEquals(Refusal.FORMAT, OwnClip.check(ok(container = "video/x-msvideo")))
        assertEquals(Refusal.FORMAT, OwnClip.check(ok(container = "video/x-matroska")))
    }

    @Test fun `a file whose tracks or length cannot be read is a format refusal, whatever its size`() {
        assertEquals(Refusal.FORMAT, OwnClip.check(Probe(null, null, null, 100L)))
        assertEquals(Refusal.FORMAT, OwnClip.check(ok(codec = null)))
        assertEquals(Refusal.FORMAT, OwnClip.check(ok(durationMs = null)))
        assertEquals(Refusal.FORMAT, OwnClip.check(Probe(null, null, null, OwnClip.MAX_BYTES * 2)))
    }

    @Test fun `an unknown container or size does not stand in the way of a readable H264 clip`() {
        assertNull(OwnClip.check(ok(container = null)))
        assertNull(OwnClip.check(ok(bytes = null)))
    }

    @Test fun `the format is checked before the length and the length before the size`() {
        assertEquals(Refusal.FORMAT, OwnClip.check(ok(codec = "video/av01", durationMs = 60_000L, bytes = OwnClip.MAX_BYTES * 2)))
        assertEquals(Refusal.TOO_LONG, OwnClip.check(ok(durationMs = 60_000L, bytes = OwnClip.MAX_BYTES * 2)))
    }

    // -- the copy -----------------------------------------------------------------------------

    @Test fun `the first clip creates its missing avatar directory`() {
        val dst = File(tmp.root, "minis-global/nanomuse/avatar/own-clip.pending.mp4")
        assertFalse(dst.parentFile!!.exists())
        val bytes = "first clip".toByteArray()
        assertEquals(bytes.size.toLong(), OwnClip.copyBounded(bytes.inputStream(), dst))
        assertTrue(dst.readBytes().contentEquals(bytes))
    }

    @Test fun `a missing directory does not bypass the copy limit`() {
        val dst = File(tmp.root, "avatar/own-clip.pending.mp4")
        assertNull(OwnClip.copyBounded(ByteArray(11).inputStream(), dst, limit = 10))
        assertFalse(dst.exists())
    }

    @Test fun `an obstructed parent is not replaced by a directory`() {
        val parent = tmp.newFile("avatar").apply { writeText("existing data") }
        assertThrows(java.io.IOException::class.java) {
            OwnClip.copyBounded("clip".byteInputStream(), File(parent, "own-clip.pending.mp4"))
        }
        assertEquals("existing data", parent.readText())
    }

    @Test fun `a file within the limit is copied whole and its size reported`() {
        val dst = File(tmp.newFolder(), "pending.mp4")
        val bytes = ByteArray(200_000) { (it % 251).toByte() }
        assertEquals(200_000L, OwnClip.copyBounded(bytes.inputStream(), dst, limit = 1_000_000L))
        assertTrue(dst.readBytes().contentEquals(bytes))
    }

    @Test fun `a file exactly at the limit is taken`() {
        val dst = File(tmp.newFolder(), "pending.mp4")
        val bytes = ByteArray(70_000)
        assertEquals(70_000L, OwnClip.copyBounded(bytes.inputStream(), dst, limit = 70_000L))
        assertEquals(70_000L, dst.length())
    }

    @Test fun `the copy stops at the limit, deletes the partial file and reads no further`() {
        val dst = File(tmp.newFolder(), "pending.mp4")
        var served = 0L
        val endless = object : java.io.InputStream() {
            override fun read(): Int { served++; return 7 }
            override fun read(b: ByteArray, off: Int, len: Int): Int { served += len; return len }
        }
        assertNull(OwnClip.copyBounded(endless, dst, limit = 1_000_000L))
        assertFalse("the partial copy is gone", dst.exists())
        assertTrue("stopped soon after the limit, not at the end of the stream (read $served bytes)", served <= 1_000_000L + 2 * 64 * 1024)
    }

    @Test fun `the default limit is the 30 MB rule`() {
        val dst = File(tmp.newFolder(), "pending.mp4")
        val overLimit = object : java.io.InputStream() {
            var left = OwnClip.MAX_BYTES + 1
            override fun read(): Int = if (left-- > 0) 0 else -1
            override fun read(b: ByteArray, off: Int, len: Int): Int {
                if (left <= 0) return -1
                val n = minOf(len.toLong(), left).toInt(); left -= n; return n
            }
        }
        assertNull(OwnClip.copyBounded(overLimit, dst))
        assertFalse(dst.exists())
    }

    // -- the files ----------------------------------------------------------------------------

    private fun pending(root: File, content: String = "clip"): OwnClip.Pending {
        val f = File(root, "own-clip.pending.mp4").apply { writeText(content) }
        return OwnClip.Pending(f, poster = null, durationMs = 8_000L, bytes = f.length())
    }

    @Test fun `use moves the pending copy into place and the store sees it`() {
        val root = tmp.newFolder()
        AvatarStore.useDirForTests(root)
        OwnClip.init()
        assertNull(OwnClip.current.value)
        val p = pending(root)
        assertTrue(OwnClip.adopt(p))
        val clip = OwnClip.current.value
        assertEquals(File(root, "own-clip.mp4"), clip?.file)
        assertEquals("clip", clip?.file?.readText())
        assertFalse("the pending copy is gone", p.file.exists())
        assertNull("no first frame could be decoded here, so no poster", OwnClip.poster.value)
        assertTrue(clip!!.key.startsWith(clip.file.path))
    }

    @Test fun `a missing or truncated replacement leaves the previous clip and poster intact`() {
        val root = tmp.newFolder()
        AvatarStore.useDirForTests(root)
        OwnClip.init()
        assertTrue(OwnClip.adopt(pending(root, "original")))
        val original = OwnClip.current.value
        OwnClip.posterFile().writeText("poster")
        val replacement = pending(root, "replacement")
        replacement.file.writeText("part")
        assertFalse(OwnClip.adopt(replacement))
        assertTrue(replacement.file.delete())
        assertFalse(OwnClip.adopt(replacement))
        assertEquals("original", OwnClip.clipFile().readText())
        assertEquals("poster", OwnClip.posterFile().readText())
        assertEquals(original, OwnClip.current.value)
        assertTrue(OwnClip.adopt(pending(root, "retry")))
        assertEquals("retry", OwnClip.clipFile().readText())
    }

    @Test fun `a failed move and a second confirmation cannot erase a mood clip`() {
        val root = tmp.newFolder()
        AvatarStore.useDirForTests(root)
        OwnClip.init()
        val mood = AgentMood.IDLE
        val blocked = File(root, "own-clip-idle.mp4")
        assertTrue(blocked.mkdir())
        val clip = pending(root)
        assertFalse(OwnClip.adopt(clip, mood))
        assertTrue(blocked.isDirectory)
        assertTrue(blocked.delete())
        assertTrue(OwnClip.adopt(clip, mood))
        assertFalse(OwnClip.adopt(clip, mood))
        assertEquals("clip", OwnClip.moods.value.getValue(mood).file.readText())
    }

    @Test fun `cancel in the preview deletes the copy and changes nothing`() {
        val root = tmp.newFolder()
        AvatarStore.useDirForTests(root)
        OwnClip.init()
        val p = pending(root)
        OwnClip.discard(p)
        assertFalse(p.file.exists())
        assertNull(OwnClip.current.value)
        assertFalse(File(root, "own-clip.mp4").exists())
    }

    @Test fun `default face removes the clip and its still`() {
        val root = tmp.newFolder()
        AvatarStore.useDirForTests(root)
        OwnClip.init()
        OwnClip.adopt(pending(root))
        File(root, "own-clip.png").writeText("png")
        OwnClip.rescan()
        OwnClip.clear()
        assertNull(OwnClip.current.value)
        assertNull(OwnClip.poster.value)
        assertFalse(File(root, "own-clip.mp4").exists())
        assertFalse(File(root, "own-clip.png").exists())
    }

    @Test fun `a replaced clip gets a new key so the player starts over`() {
        val root = tmp.newFolder()
        AvatarStore.useDirForTests(root)
        OwnClip.init()
        OwnClip.adopt(pending(root, "one"))
        val first = OwnClip.current.value!!
        val second = pending(root, "two")
        second.file.setLastModified(first.modified + 5_000L)
        OwnClip.adopt(second)
        val now = OwnClip.current.value!!
        assertEquals("two", now.file.readText())
        assertEquals(first.file, now.file)
        assertNotEquals(first.key, now.key)
    }

    @Test fun `a pending copy left behind by a crash is dropped on start`() {
        val root = tmp.newFolder()
        AvatarStore.useDirForTests(root)
        val stale = File(root, "own-clip.pending.mp4").apply { writeText("stale") }
        val preview = File(root, "own-clip.pending.choice.mp4").apply { writeText("stale") }
        OwnClip.init()
        assertFalse(stale.exists())
        assertFalse(preview.exists())
        assertNull(OwnClip.current.value)
    }

    @Test fun `an empty file is no clip`() {
        val root = tmp.newFolder()
        AvatarStore.useDirForTests(root)
        File(root, "own-clip.mp4").writeBytes(ByteArray(0))
        OwnClip.rescan()
        assertNull(OwnClip.current.value)
    }

    @Test fun `the clip lives beside the studio pictures and survives a reset of the studio face`() {
        val root = tmp.newFolder()
        AvatarStore.useDirForTests(root)
        OwnClip.init()
        OwnClip.adopt(pending(root))
        // the studio's own files, and a clip the video model made
        AvatarStore.baseFile().writeText("base")
        File(AvatarStore.root(), "motion").mkdirs()
        AvatarMotion.clipFile(io.github.nanomuse.ui.avatar.AgentMood.IDLE).writeText("idle")
        AvatarMotion.rescan()
        assertEquals(1, AvatarMotion.clips.value.size)
        AvatarStore.reset()
        assertFalse(AvatarStore.baseFile().exists())
        assertTrue("the studio clips belong to the studio face", AvatarMotion.clips.value.isEmpty())
        assertTrue("the person's own clip stays", OwnClip.clipFile().exists())
        OwnClip.rescan()
        assertEquals(File(root, "own-clip.mp4"), OwnClip.current.value?.file)
    }

    // -- animated GIF validation and storage (#1047) ------------------------------------------

    private fun gifBytes(
        width: Int = 2,
        height: Int = 2,
        frameDelaysCs: List<Int> = listOf(10, 10),
        lzwMinCodeSize: Int = 2,
        includeNetscape: Boolean = true,
        includeTrailer: Boolean = true,
        extraImageDataBytes: Int = 0,
    ): ByteArray {
        val out = java.io.ByteArrayOutputStream()
        out.write("GIF89a".toByteArray(Charsets.US_ASCII))
        // Logical screen descriptor: width, height, GCT flag (2 entries = 6 bytes), bg, aspect
        out.write(width and 0xFF); out.write((width ushr 8) and 0xFF)
        out.write(height and 0xFF); out.write((height ushr 8) and 0xFF)
        out.write(0x80) // GCT present, size = 2^(0+1) = 2 entries
        out.write(0x00)
        out.write(0x00)
        // Global color table (2 RGB entries)
        out.write(byteArrayOf(0, 0, 0, 255.toByte(), 255.toByte(), 255.toByte()))
        if (includeNetscape) {
            out.write(0x21); out.write(0xFF); out.write(11)
            out.write("NETSCAPE2.0".toByteArray(Charsets.US_ASCII))
            out.write(3); out.write(1); out.write(0); out.write(0)
            out.write(0)
        }
        for (delayCs in frameDelaysCs) {
            if (delayCs >= 0) {
                out.write(0x21); out.write(0xF9); out.write(4)
                out.write(0x00)
                out.write(delayCs and 0xFF); out.write((delayCs ushr 8) and 0xFF)
                out.write(0x00)
                out.write(0x00)
            }
            out.write(0x2C)
            out.write(byteArrayOf(0, 0, 0, 0)) // left, top
            out.write(width and 0xFF); out.write((width ushr 8) and 0xFF)
            out.write(height and 0xFF); out.write((height ushr 8) and 0xFF)
            out.write(0x00) // packed
            out.write(lzwMinCodeSize)
            out.write(2); out.write(0x4C); out.write(0x01)
            var left = extraImageDataBytes
            while (left > 0) {
                val chunk = minOf(left, 255)
                out.write(chunk)
                out.write(ByteArray(chunk))
                left -= chunk
            }
            out.write(0x00)
        }
        if (includeTrailer) out.write(0x3B)
        return out.toByteArray()
    }

    @Test fun `an animated GIF within the limits is taken`() {
        assertNull(OwnClip.check(Probe(OwnClip.GIF, OwnClip.GIF, 4_000L, 1_500_000L)))
        assertNull(OwnClip.check(Probe(OwnClip.GIF, OwnClip.GIF, 15_999L, OwnClip.MAX_BYTES)))
        assertEquals(Refusal.TOO_LONG, OwnClip.check(Probe(OwnClip.GIF, OwnClip.GIF, 16_000L, 500_000L)))
        assertEquals(Refusal.TOO_LARGE, OwnClip.check(Probe(OwnClip.GIF, OwnClip.GIF, 4_000L, OwnClip.MAX_BYTES + 1)))
        assertEquals(Refusal.TOO_LARGE, OwnClip.check(Probe(OwnClip.GIF, OwnClip.GIF, 4_000L, null, overSizeLimit = true)))
    }

    @Test fun `GIF and video containers cannot be mixed and zero duration is refused`() {
        assertEquals(Refusal.FORMAT, OwnClip.check(Probe("video/mp4", OwnClip.GIF, 4_000L, 1000L)))
        assertEquals(Refusal.FORMAT, OwnClip.check(Probe(OwnClip.GIF, OwnClip.H264, 4_000L, 1000L)))
        assertEquals(Refusal.FORMAT, OwnClip.check(Probe(OwnClip.GIF, OwnClip.GIF, 0L, 1000L)))
    }

    @Test fun `GifClip parses animated GIF delays and normalizes short delays`() {
        val animated = gifBytes(width = 64, height = 48, frameDelaysCs = listOf(5, 8, 12))
        val info = GifClip.inspect(animated.inputStream())
        assertEquals(
            GifClip.Inspection.Animated(64, 48, 3, 250L, animated.size.toLong()),
            info,
        )

        val fast = gifBytes(frameDelaysCs = listOf(0, 1))
        val fastInfo = GifClip.inspect(fast.inputStream()) as GifClip.Inspection.Animated
        assertEquals(200L, fastInfo.durationMs)
    }

    @Test fun `GifClip rejects static, corrupted, bomb-dimension and oversized GIFs`() {
        val staticGif = gifBytes(frameDelaysCs = listOf(10))
        assertEquals(GifClip.Inspection.Static(2, 2), GifClip.inspect(staticGif.inputStream()))

        val truncated = gifBytes().copyOf(20)
        assertEquals(GifClip.Inspection.Invalid, GifClip.inspect(truncated.inputStream()))

        val badLzw = gifBytes(lzwMinCodeSize = 12)
        assertEquals(GifClip.Inspection.Invalid, GifClip.inspect(badLzw.inputStream()))

        val bomb = gifBytes(width = 5000, height = 5000)
        assertEquals(GifClip.Inspection.Invalid, GifClip.inspect(bomb.inputStream()))

        val notGif = "not a gif at all".toByteArray()
        assertEquals(GifClip.Inspection.Invalid, GifClip.inspect(notGif.inputStream(), maxBytes = 8))
        assertEquals(GifClip.Inspection.TooLarge, GifClip.inspect(gifBytes().inputStream(), maxBytes = 8))
        assertEquals(GifClip.Inspection.Invalid, GifClip.inspect(gifBytes().copyOf(8).inputStream(), maxBytes = 8))

        val large = gifBytes(extraImageDataBytes = 400)
        assertEquals(GifClip.Inspection.TooLarge, GifClip.inspect(large.inputStream(), maxBytes = 100))
    }

    @Test fun `Android 8 limits decoded pixels even when a GIF compresses well`() {
        val limit = gifBytes(2048, 2048, List(8) { 10 })
        assertEquals(8, GifClip.inspectForMovie(limit.inputStream())?.frameCount)
        val large = gifBytes(2048, 2048, List(9) { 10 })
        assertTrue(GifClip.inspect(large.inputStream()) is GifClip.Inspection.Animated)
        assertNull(GifClip.inspectForMovie(large.inputStream()))
        assertNull(GifClip.inspectForMovie(gifBytes(2049, 32).inputStream()))
        assertNull(GifClip.inspectForMovie(gifBytes(1, 1, List(GifClip.MAX_FRAMES + 1) { 2 }).inputStream()))
    }

    @Test fun `adopting a GIF stores own-clip gif and cleanly swaps with mp4`() {
        val root = tmp.newFolder()
        AvatarStore.useDirForTests(root)
        OwnClip.init()

        assertTrue(OwnClip.adopt(pending(root, "mp4-bytes")))
        val videoClip = OwnClip.current.value!!
        assertEquals(OwnClip.Kind.VIDEO, videoClip.kind)
        assertTrue(File(root, "own-clip.mp4").exists())

        val gifPendingFile = File(root, "own-clip.pending.gif").apply { writeBytes(gifBytes()) }
        val gifPending = OwnClip.Pending(
            gifPendingFile,
            poster = null,
            durationMs = 200L,
            bytes = gifPendingFile.length(),
            kind = OwnClip.Kind.GIF,
        )
        assertTrue(OwnClip.adopt(gifPending))
        val gifClip = OwnClip.current.value!!
        assertEquals(OwnClip.Kind.GIF, gifClip.kind)
        assertEquals(File(root, "own-clip.gif"), gifClip.file)
        assertFalse("old mp4 is removed once gif is in place", File(root, "own-clip.mp4").exists())
        assertNotEquals(videoClip.key, gifClip.key)

        // Swapping back to mp4 removes own-clip.gif.
        assertTrue(OwnClip.adopt(pending(root, "mp4-again")))
        assertEquals(OwnClip.Kind.VIDEO, OwnClip.current.value?.kind)
        assertFalse(File(root, "own-clip.gif").exists())

        // Failed GIF adoption leaves the existing mp4 untouched.
        val blocked = File(root, "own-clip.gif").apply { assertTrue(mkdir()) }
        val failedGif = File(root, "own-clip.pending.fail.gif").apply { writeBytes(gifBytes()) }
        assertFalse(
            OwnClip.adopt(
                OwnClip.Pending(failedGif, null, 200L, failedGif.length(), OwnClip.Kind.GIF),
            ),
        )
        assertTrue(blocked.delete())
        assertEquals("mp4-again", OwnClip.clipFile().readText())
        assertEquals(OwnClip.Kind.VIDEO, OwnClip.current.value?.kind)
    }

    @Test fun `per-mood GIF clips and clear handle gif files`() {
        val root = tmp.newFolder()
        AvatarStore.useDirForTests(root)
        val staleGif = File(root, "own-clip.pending.old.gif").apply { writeBytes(gifBytes()) }
        OwnClip.init()
        assertFalse(staleGif.exists())

        val moodPendingFile = File(root, "own-clip.pending.mood.gif").apply { writeBytes(gifBytes()) }
        val moodPending = OwnClip.Pending(
            moodPendingFile,
            poster = null,
            durationMs = 200L,
            bytes = moodPendingFile.length(),
            kind = OwnClip.Kind.GIF,
        )
        assertTrue(OwnClip.adopt(moodPending, AgentMood.HAPPY))
        assertEquals(OwnClip.Kind.GIF, OwnClip.moods.value[AgentMood.HAPPY]?.kind)
        assertEquals(File(root, "own-clip-happy.gif"), OwnClip.moods.value[AgentMood.HAPPY]?.file)

        OwnClip.clear(AgentMood.HAPPY)
        assertNull(OwnClip.moods.value[AgentMood.HAPPY])
        assertFalse(File(root, "own-clip-happy.gif").exists())

        val defaultGifFile = File(root, "own-clip.pending.def.gif").apply { writeBytes(gifBytes()) }
        assertTrue(
            OwnClip.adopt(
                OwnClip.Pending(defaultGifFile, null, 200L, defaultGifFile.length(), OwnClip.Kind.GIF),
            ),
        )
        OwnClip.clear()
        assertNull(OwnClip.current.value)
        assertFalse(File(root, "own-clip.gif").exists())
    }
}
