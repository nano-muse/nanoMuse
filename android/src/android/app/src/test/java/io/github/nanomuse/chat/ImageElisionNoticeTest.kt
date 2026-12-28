package io.github.nanomuse.chat

import com.openminis.app.provider.ImageBudget
import org.junit.Assert.assertEquals
import org.junit.Test

/** The "older images left out" notice: the person's own pictures only, each once per session (#1065). */
class ImageElisionNoticeTest {
    private fun img(path: String? = null) = ImageBudget.BudgetImage(ByteArray(1000), path, "image/jpeg")
    private fun shot(image: ImageBudget.BudgetImage) = image to true
    private fun own(image: ImageBudget.BudgetImage) = image to false

    @Test fun `a long Hands run says nothing on any request`() {
        val notice = ImageElisionNotice()
        val shots = mutableListOf<ImageBudget.BudgetImage>()
        repeat(30) { step ->
            shots += img("/var/minis/shots/$step.jpg")
            val flags = List(shots.size) { true }
            // the real plan: from the fifth screenshot on, every request leaves older ones out
            val plan = ScreenshotBudget.apply(ImageBudget.planRequestBudget(shots), shots, flags)
            val dropped = shots.filter { ImageBudget.ImagePartId.of(it.data) in plan.droppedIds }
            assertEquals(maxOf(0, shots.size - ScreenshotBudget.MAX_SCREENSHOTS), dropped.size)
            assertEquals("step $step", 0, notice.newlyElided("s1", dropped.map(::shot)))
        }
    }

    @Test fun `the person's own picture is reported once, when it first goes`() {
        val notice = ImageElisionNotice()
        val photo = img("/var/minis/attachments/cake.jpg")
        assertEquals(1, notice.newlyElided("s1", listOf(own(photo))))
        assertEquals(0, notice.newlyElided("s1", listOf(own(photo))))
        assertEquals(0, notice.newlyElided("s1", listOf(own(photo))))
    }

    @Test fun `the same file read again from disk is still the same picture`() {
        val notice = ImageElisionNotice()
        assertEquals(1, notice.newlyElided("s1", listOf(own(img("/var/minis/attachments/cake.jpg")))))
        assertEquals(0, notice.newlyElided("s1", listOf(own(img("/var/minis/attachments/cake.jpg")))))
    }

    @Test fun `a picture with no path is followed by its bytes in memory`() {
        val notice = ImageElisionNotice()
        val pasted = img()
        assertEquals(1, notice.newlyElided("s1", listOf(own(pasted))))
        assertEquals(0, notice.newlyElided("s1", listOf(own(pasted))))
        assertEquals(1, notice.newlyElided("s1", listOf(own(img()))))
    }

    @Test fun `only the new own pictures are counted, never the screenshots beside them`() {
        val notice = ImageElisionNotice()
        val first = img("/a/first.jpg")
        val second = img("/a/second.jpg")
        val screen = img("/a/screen.jpg")
        assertEquals(1, notice.newlyElided("s1", listOf(own(first), shot(screen))))
        assertEquals(1, notice.newlyElided("s1", listOf(own(first), own(second), shot(screen))))
        assertEquals(0, notice.newlyElided("s1", listOf(shot(img("/a/later.jpg")))))
    }

    @Test fun `each session has its own memory, kept when the person comes back`() {
        val notice = ImageElisionNotice()
        val photo = img("/a/photo.jpg")
        assertEquals(1, notice.newlyElided("s1", listOf(own(photo))))
        assertEquals(1, notice.newlyElided("s2", listOf(own(photo))))
        assertEquals(0, notice.newlyElided("s1", listOf(own(photo))))
        assertEquals(0, notice.newlyElided("s2", listOf(own(photo))))
    }

    @Test fun `nothing left out, nothing to say`() {
        val notice = ImageElisionNotice()
        assertEquals(0, notice.newlyElided("s1", emptyList()))
        assertEquals(0, notice.newlyElided(null, emptyList()))
    }
}
