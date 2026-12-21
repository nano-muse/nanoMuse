package io.github.nanomuse.chat

import com.openminis.app.service.SessionConcurrencyManager as slots
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SessionConcurrencyManagerTest {
    private val holders = (1..slots.MAX_CONCURRENT).map { "holder-$it" }

    private fun CoroutineScope.turn(id: String, started: MutableList<String>) =
        launch(start = CoroutineStart.UNDISPATCHED) {
            slots.acquireSlot(id)
            try {
                started.add(id)
                awaitCancellation()
            } finally {
                slots.releaseSlot(id)
            }
        }

    @Test fun cancellationAfterHandoffPassesTheSlotToTheNextWaiter() = runTest {
        holders.forEach { slots.acquireSlot(it) }
        val started = mutableListOf<String>()
        val first = turn("first", started)
        val second = turn("second", started)
        val third = turn("third", started)
        try {
            assertTrue(started.isEmpty())
            slots.releaseSlot(holders.first())
            // The dispatcher hasn't run the newly admitted coroutine yet.
            first.cancel()
            testScheduler.runCurrent()
            assertEquals(listOf("second"), started)
            assertEquals(listOf("third"), slots.suspendedSessions.value)
            assertEquals(holders.drop(1).toSet() + "second", slots.runningSessions.value)
            second.cancelAndJoin()
            testScheduler.runCurrent()
            assertEquals(listOf("second", "third"), started)
        } finally {
            listOf(first, second, third).forEach { it.cancelAndJoin() }
            holders.drop(1).forEach(slots::releaseSlot)
        }
        assertTrue(slots.runningSessions.value.isEmpty())
    }

    @Test fun releaseAsSoonAsWaitingIsVisibleCannotBeLost() = runTest {
        holders.forEach { slots.acquireSlot(it) }
        val started = mutableListOf<String>()
        // Release during publication of the queue, before the waiter calls await().
        val release = launch(Dispatchers.Unconfined, start = CoroutineStart.UNDISPATCHED) {
            slots.suspendedSessions.first { "next" in it }
            slots.releaseSlot(holders.first())
        }
        val next = turn("next", started)
        try {
            testScheduler.runCurrent()
            assertTrue(release.isCompleted)
            assertEquals(listOf("next"), started)
            assertFalse(slots.isSuspended("next"))
        } finally {
            release.cancelAndJoin()
            next.cancelAndJoin()
            holders.filter { it in slots.runningSessions.value }.forEach(slots::releaseSlot)
        }
    }

    @Test fun simultaneousTurnsOfOneSessionWaitSeparatelyAndDoNotBlockOtherSessions() = runTest {
        slots.acquireSlot("same")
        val started = mutableListOf<String>()
        val cancelled = turn("same", started)
        val retry = turn("same", started)
        val other = turn("other", started)
        try {
            cancelled.cancelAndJoin()
            assertEquals(listOf("other"), started)
            assertEquals(listOf("same"), slots.suspendedSessions.value)
            slots.releaseSlot("same")
            testScheduler.runCurrent()
            assertEquals(listOf("other", "same"), started)
            assertTrue(slots.suspendedSessions.value.isEmpty())
        } finally {
            listOf(cancelled, retry, other).forEach { it.cancelAndJoin() }
            if ("same" in slots.runningSessions.value) slots.releaseSlot("same")
        }
    }
}
