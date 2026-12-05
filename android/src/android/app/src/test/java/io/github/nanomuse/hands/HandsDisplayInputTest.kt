package io.github.nanomuse.hands

import io.github.nanomuse.hands.HandsInputSequence.Phase
import io.github.nanomuse.hands.HandsInputSequence.Sample
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Assert.assertThrows
import org.junit.Test

class HandsDisplayInputTest {
    private class Device(
        ownsDisplay: () -> Boolean = { true },
        ownsTarget: () -> Boolean = { true },
        private val accept: (Sample) -> Boolean = { true },
    ) {
        var now = 100L
        var displaysDestroyed = 0
        val events = mutableListOf<Sample>()
        val input = HandsInputSequence({ now }, { now += it }, ownsDisplay, ownsTarget, { displaysDestroyed++ }) { event ->
            events += event
            accept(event)
        }
    }

    @Test fun `accepted tap delivers one down and up at the same location`() {
        val device = Device()
        device.input.touch(12, 30)
        assertEquals(listOf(Phase.DOWN, Phase.UP), device.events.map { it.phase })
        assertTrue(device.events.all { it.x == 12f && it.y == 30f && it.downTime == 100L })
    }

    @Test fun `rejected down cannot report success or continue with an up`() {
        val device = Device { false }
        val failure = assertThrows(HandsDisplayInputFailure::class.java) { device.input.touch(12, 30) }
        assertEquals(HandsDisplayInputFailure.Reason.REJECTED, failure.reason)
        assertEquals(listOf(Phase.DOWN, Phase.CANCEL), device.events.map { it.phase })
        assertEquals(1, device.displaysDestroyed)
    }

    @Test fun `a failed swipe cancels the existing stream without retrying its down`() {
        val device = Device { it.phase != Phase.MOVE }
        assertThrows(HandsDisplayInputFailure::class.java) { device.input.touch(10, 20, 100, 200, 100) }
        assertEquals(listOf(Phase.DOWN, Phase.MOVE, Phase.CANCEL), device.events.map { it.phase })
        assertEquals(device.events[1].copy(phase = Phase.CANCEL), device.events[2])
        assertTrue(device.events.all { it.downTime == 100L })
    }

    @Test fun `a rejected up does not replay an uncertain click`() {
        val device = Device { it.phase != Phase.UP }
        assertThrows(HandsDisplayInputFailure::class.java) { device.input.touch(12, 30) }
        assertEquals(listOf(Phase.DOWN, Phase.UP, Phase.CANCEL), device.events.map { it.phase })
    }

    @Test fun `permission denial survives a second error during cancellation`() {
        val denied = SecurityException("Test permission denied")
        val device = Device {
            if (it.phase == Phase.CANCEL) error("Test cancellation denied")
            throw denied
        }
        assertSame(denied, assertThrows(SecurityException::class.java) { device.input.touch(12, 30) })
        assertEquals(listOf(Phase.DOWN, Phase.CANCEL), device.events.map { it.phase })
        assertEquals(1, device.displaysDestroyed)
    }

    @Test fun `a changed target rejects the next move but still cancels on the original display`() {
        var stillOwned = true
        val device = Device(ownsTarget = { stillOwned }) {
            stillOwned = false
            true
        }
        val failure = assertThrows(HandsDisplayInputFailure::class.java) { device.input.touch(1, 2, 4, 5, 100) }
        assertEquals(HandsDisplayInputFailure.Reason.TARGET_CHANGED, failure.reason)
        assertEquals(listOf(Phase.DOWN, Phase.CANCEL), device.events.map { it.phase })
        assertEquals(device.events[0].downTime, device.events[1].downTime)
        assertEquals(0, device.displaysDestroyed)
    }

    @Test fun `a removed owned display cannot receive cleanup or route it to another display`() {
        var displayExists = true
        val device = Device(ownsDisplay = { displayExists }) {
            displayExists = false
            true
        }
        val failure = assertThrows(HandsDisplayInputFailure::class.java) { device.input.touch(1, 2, 4, 5, 100) }
        assertEquals(HandsDisplayInputFailure.Reason.TARGET_CHANGED, failure.reason)
        assertEquals(listOf(Phase.DOWN), device.events.map { it.phase })
    }

    @Test fun `swipe finishes at the endpoint with monotonic times and a bounded sample rate`() {
        val device = Device()
        device.input.touch(100, 200, 0, 0, 50)
        assertEquals(listOf(Phase.DOWN, Phase.MOVE, Phase.MOVE, Phase.MOVE, Phase.MOVE, Phase.UP), device.events.map { it.phase })
        assertEquals(Sample(Phase.UP, 0f, 0f, 100L, 150L), device.events.last())
        assertTrue(device.events.all { it.x in 0f..100f && it.y in 0f..200f && it.downTime == 100L })
        assertEquals(device.events.map { it.time }.sorted(), device.events.map { it.time })
    }

    @Test fun `scheduler delay cannot move past the requested endpoint`() {
        var now = 100L
        val events = mutableListOf<Sample>()
        val input = HandsInputSequence({ now }, { now += it + 200 }, { true }, { true }, {}) { events += it; true }
        input.touch(0, 0, 10, 20, 100)
        assertTrue(events.all { it.x in 0f..10f && it.y in 0f..20f })
        assertEquals(Phase.UP, events.last().phase)
        assertEquals(10f, events.last().x, 0f)
        assertEquals(20f, events.last().y, 0f)
    }

    @Test fun `invalid durations do not inject any input`() {
        val device = Device()
        for (duration in listOf(-1, 5_001)) {
            assertThrows(IllegalArgumentException::class.java) { device.input.touch(1, 2, 3, 4, duration) }
        }
        assertTrue(device.events.isEmpty())
    }

    @Test fun `Back requires acceptance of both events and cancels a rejected release`() {
        val device = Device { it.phase != Phase.UP }
        assertThrows(HandsDisplayInputFailure::class.java) { device.input.back() }
        assertEquals(listOf(Phase.DOWN, Phase.UP, Phase.CANCEL), device.events.map { it.phase })
        val accepted = Device()
        accepted.input.back()
        assertEquals(listOf(Phase.DOWN, Phase.UP), accepted.events.map { it.phase })
    }

    @Test fun `Binder error decoding preserves fixed reasons and does not swallow other failures`() {
        for (reason in HandsDisplayInputFailure.Reason.entries) {
            val wire = IllegalStateException(HandsDisplayInputFailure(reason).message)
            assertEquals(reason, HandsDisplayInputFailure.fromRemote(wire)?.reason)
        }
        assertNull(HandsDisplayInputFailure.fromRemote(IllegalStateException("unrelated")))
        assertNull(HandsDisplayInputFailure.fromRemote(IllegalStateException()))
    }
}
