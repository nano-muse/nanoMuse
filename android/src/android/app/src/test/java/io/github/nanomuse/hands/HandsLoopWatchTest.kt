package io.github.nanomuse.hands

import io.github.nanomuse.hands.HandsLoopWatch.Verdict
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.assertNull
import org.junit.Test

/** The hands stop going round in circles: a note at the third identical step, a stop at the sixth. */
class HandsLoopWatchTest {
    private fun screen(seed: Int): IntArray = IntArray(240) { (it * 7 + seed) % 256 }
    private fun tap(x: Int, y: Int, label: String = "OK") = HandsAction.Click(HandsAction.Point(x, y), label)

    @Test fun `the same tap on the same screen notes at three and stops at six`() {
        val w = HandsLoopWatch()
        val s = screen(0)
        assertEquals(Verdict.FINE, w.step(s, tap(500, 500)))
        assertEquals(Verdict.FINE, w.step(s, tap(500, 500)))
        assertEquals(Verdict.NOTE, w.step(s, tap(510, 495))) // a few pixels apart is the same tap
        assertEquals(Verdict.NOTE, w.step(s, tap(500, 500)))
        assertEquals(Verdict.NOTE, w.step(s, tap(500, 500)))
        assertEquals(Verdict.STOP, w.step(s, tap(500, 500)))
        assertEquals(6, w.streak)
    }

    @Test fun `a screen that changed breaks the streak`() {
        val w = HandsLoopWatch()
        w.step(screen(0), tap(500, 500))
        w.step(screen(0), tap(500, 500))
        assertEquals(Verdict.FINE, w.step(screen(90), tap(500, 500)))
        assertEquals(1, w.streak)
    }

    @Test fun `another action breaks the streak`() {
        val w = HandsLoopWatch()
        val s = screen(0)
        w.step(s, tap(500, 500))
        w.step(s, tap(500, 500))
        assertEquals(Verdict.FINE, w.step(s, HandsAction.Scroll("down")))
        assertEquals(Verdict.FINE, w.step(s, tap(500, 500)))
        assertEquals(1, w.streak)
    }

    @Test fun `a tap far away is not the same tap`() {
        val w = HandsLoopWatch()
        val s = screen(0)
        w.step(s, tap(500, 500))
        w.step(s, tap(500, 500))
        assertEquals(Verdict.FINE, w.step(s, tap(600, 500)))
    }

    @Test fun `scrolling the same way at the end of a list counts, typing the same text counts`() {
        val w = HandsLoopWatch()
        val s = screen(0)
        repeat(2) { w.step(s, HandsAction.Scroll("down")) }
        assertEquals(Verdict.NOTE, w.step(s, HandsAction.Scroll("down")))
        val w2 = HandsLoopWatch()
        repeat(2) { w2.step(s, HandsAction.InputText("hello", "search")) }
        assertEquals(Verdict.NOTE, w2.step(s, HandsAction.InputText("hello", "search")))
    }

    @Test fun `taking over, asking and finishing never count`() {
        val w = HandsLoopWatch()
        val s = screen(0)
        repeat(8) { assertEquals(Verdict.FINE, w.step(s, HandsAction.TakeOver("login"))) }
        repeat(8) { assertEquals(Verdict.FINE, w.step(s, HandsAction.AskUser("which one?"))) }
        assertEquals(Verdict.FINE, w.step(s, HandsAction.Status(true, "done")))
    }

    @Test fun `the clock in the status bar does not make a new screen`() {
        val a = screen(0)
        val b = a.copyOf().also { it[3] = 255 - it[3]; it[4] = 255 - it[4] } // two cells of 240
        assertTrue(HandsLoopWatch.sameScreen(a, b))
        val c = a.copyOf().also { for (i in 0 until 12) it[i] = 255 - it[i] } // a whole row
        assertFalse(HandsLoopWatch.sameScreen(a, c))
        assertFalse(HandsLoopWatch.sameScreen(a, IntArray(100))) // another shape: a rotation
    }

    @Test fun `the reason names the action`() {
        assertTrue(HandsLoopWatch.stopReason(tap(1, 1, "Next")).contains("tap “Next”"))
    }

    private fun swipe(right: Boolean, long: Boolean = false, lane: Int = 500) = HandsAction.Swipe(
        HandsAction.Point(if (right) if (long) 100 else 249 else if (long) 900 else 749, lane),
        HandsAction.Point(if (right) if (long) 900 else 749 else if (long) 100 else 249, lane),
    )

    @Test fun `two page navigation is blocked before the third circuit and persistent attempts stop`() {
        val watch = HandsLoopWatch()
        val a = screen(0)
        val b = screen(90)
        val decisions = listOf(a to swipe(true), b to swipe(false), a to swipe(true), b to swipe(false, true))
        decisions.forEach { (print, action) -> assertEquals(Verdict.FINE, watch.step(print, action)) }
        assertEquals(Verdict.NOTE, watch.step(a, swipe(true)))
        assertEquals(2, watch.cycleLength)
        assertTrue(watch.noteReason().startsWith("Action not sent:"))
        assertTrue(watch.noteReason().contains("2-step"))
        assertEquals(Verdict.NOTE, watch.step(a, swipe(true, true)))
        assertEquals(Verdict.NOTE, watch.step(a, swipe(true)))
        assertEquals(Verdict.STOP, watch.step(a, swipe(true)))
        assertTrue(watch.stopMessage(swipe(true)).contains("navigation cycle"))
    }

    @Test fun `cycles of three and four screens are bounded too`() {
        for (period in 3..4) {
            val watch = HandsLoopWatch()
            val pages = (0 until period).map { screen(it * 50) }
            repeat(period * 2) { step ->
                assertEquals(Verdict.FINE, watch.step(pages[step % period], HandsAction.Back))
            }
            assertEquals(Verdict.NOTE, watch.step(pages[0], HandsAction.Back))
            assertEquals(period, watch.cycleLength)
        }
    }

    @Test fun `alternating failed swipes on one unchanged screen are bounded`() {
        val watch = HandsLoopWatch()
        repeat(4) { step ->
            assertEquals(Verdict.FINE, watch.step(screen(0), swipe(step % 2 == 0)))
        }
        assertEquals(Verdict.NOTE, watch.step(screen(0), swipe(true)))
        assertEquals(2, watch.cycleLength)
    }

    @Test fun `a single backtrack is not a navigation loop`() {
        val watch = HandsLoopWatch()
        listOf(0, 90, 0, 180).forEachIndexed { i, seed ->
            assertEquals(Verdict.FINE, watch.step(screen(seed), swipe(i % 2 == 0)))
        }
    }

    @Test fun `scrolling through new pages stays allowed`() {
        val watch = HandsLoopWatch()
        repeat(20) { page ->
            val print = IntArray(240) { cell -> ((cell * 31 + page * 37) xor (page * cell)) % 256 }
            assertEquals(Verdict.FINE, watch.step(print, swipe(true)))
        }
    }

    @Test fun `intervening content actions distinguish repeated menu visits from a cycle`() {
        val watch = HandsLoopWatch()
        repeat(8) { item ->
            assertEquals(Verdict.FINE, watch.step(screen(0), swipe(true)))
            assertEquals(Verdict.FINE, watch.step(screen(90), tap(100 + item * 50, 400)))
            assertEquals(Verdict.FINE, watch.step(screen(180), HandsAction.Back))
        }
    }

    @Test fun `a different route on a blocked screen can recover`() {
        val watch = HandsLoopWatch()
        repeat(3) { watch.step(screen(0), swipe(true)) }
        assertEquals(Verdict.FINE, watch.step(screen(0), swipe(false)))
        assertEquals(Verdict.FINE, watch.step(screen(90), swipe(false)))
    }

    @Test fun `waiting does not erase a blocked gesture on the same screen`() {
        val watch = HandsLoopWatch()
        repeat(3) { watch.step(screen(0), swipe(true)) }
        assertEquals(Verdict.FINE, watch.step(screen(0), HandsAction.Wait(1)))
        assertEquals(Verdict.NOTE, watch.step(screen(0), swipe(true)))
        assertEquals(Verdict.FINE, watch.step(screen(0), HandsAction.Wait(1)))
        assertEquals(Verdict.NOTE, watch.step(screen(0), swipe(true)))
        assertEquals(Verdict.STOP, watch.step(screen(0), swipe(true)))
    }

    @Test fun `a changed screen or explicit takeover clears a blocked input`() {
        val watch = HandsLoopWatch()
        repeat(3) { watch.step(screen(0), swipe(true)) }
        assertEquals(Verdict.FINE, watch.step(screen(90), swipe(true)))
        repeat(3) { watch.step(screen(90), swipe(true)) }
        assertEquals(Verdict.FINE, watch.step(screen(90), HandsAction.TakeOver("your turn")))
        assertEquals(Verdict.FINE, watch.step(screen(90), swipe(true)))
    }

    @Test fun `sweep normalization retains direction and lane`() {
        assertTrue(HandsLoopWatch.sameAction(swipe(false), swipe(false, true)))
        assertFalse(HandsLoopWatch.sameAction(swipe(false), swipe(true)))
        assertFalse(HandsLoopWatch.sameAction(swipe(false), swipe(false, lane = 200)))
        assertFalse(HandsLoopWatch.sameAction(swipe(false), HandsAction.Swipe(
            HandsAction.Point(749, 500), HandsAction.Point(700, 500),
        )))
    }

    @Test fun `visual feedback distinguishes a dispatched gesture from screen progress`() {
        val watch = HandsLoopWatch()
        assertNull(watch.observation(screen(0)))
        watch.step(screen(0), swipe(true))
        assertTrue(watch.observation(screen(0))!!.contains("does not confirm navigation"))
        assertNull(watch.observation(screen(90)))
        watch.step(screen(90), swipe(false))
        assertTrue(watch.observation(screen(0))!!.contains("visited earlier"))
    }
}
