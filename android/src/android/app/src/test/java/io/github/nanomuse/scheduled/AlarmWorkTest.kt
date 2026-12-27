package io.github.nanomuse.scheduled

import com.openminis.app.scheduled.ScheduledRepeatMode
import com.openminis.app.scheduled.ScheduledTask
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class AlarmWorkTest {
    @Test fun coldStartIsIndependentOfTheBroadcastDeadline() = runTest {
        val app = this
        val alarms = AlarmWork()
        val events = mutableListOf<String>()
        val receiver = launch {
            withTimeout(8_000L) {
                alarms.handoff(app, { events += "service" }, { events += "released" }) {
                    delay(9_500L) // A slow local provider load still fits its own 10 s window.
                    events += "dispatch"
                }
            }
            events += "broadcast finished"
        }
        runCurrent()
        assertTrue(receiver.isCompleted)
        assertEquals(listOf("service", "broadcast finished"), events)
        advanceTimeBy(8_001L)
        assertEquals(1, alarms.count)
        advanceTimeBy(1_500L)
        assertEquals(listOf("service", "broadcast finished", "dispatch", "released"), events)
        assertEquals(0, alarms.count)
    }

    @Test fun stopBeforeIoStartsReleasesTheLeaseWithoutSending() = runTest {
        val alarms = AlarmWork()
        var released = 0
        alarms.handoff(this, { alarms.cancelAll() }, { released++ }) { error("sent after Stop") }
        runCurrent()
        assertEquals(1, released)
        assertEquals(0, alarms.count)
    }

    @Test fun anotherAlarmKeepsTheServiceWhenOneEndsAndStopCancelsTheWait() = runTest {
        val alarms = AlarmWork()
        val counts = mutableListOf<Int>()
        alarms.handoff(this, {}, { counts += alarms.count }) { delay(10) }
        alarms.handoff(this, {}, { counts += alarms.count }) { awaitCancellation() }
        advanceTimeBy(11)
        assertEquals(listOf(1), counts)
        alarms.cancelAll()
        runCurrent()
        assertEquals(listOf(1, 0), counts)
    }

    @Test fun aSystemRefusalAtStartupAndAtStreamActivationDoesNotAbortTheTurn() = runTest {
        val alarms = AlarmWork()
        val refusals = mutableListOf<RuntimeException>()
        fun notify() = AlarmWork.requestService({ throw IllegalStateException("background") }) { refusals += it }
        var ran = false
        alarms.handoff(this, ::notify, {}) {
            notify()
            ran = true
        }
        runCurrent()
        assertTrue(ran)
        assertEquals(2, refusals.size)
        assertEquals(0, alarms.count)
    }

    @Test fun anUnexpectedLaunchErrorStillReleasesExactlyOnce() = runTest {
        val alarms = AlarmWork()
        var released = 0
        val failure = runCatching {
            alarms.handoff(this, { error("unexpected") }, { released++ }) { error("must not run") }
        }
        runCurrent()
        assertEquals("unexpected", failure.exceptionOrNull()?.message)
        assertEquals(1, released)
        assertEquals(0, alarms.count)
    }

    @Test fun excludeDeletedDisabledAndEditedAlarmsButAllowDisarmedOneShotsAndUpdatedHistory() {
        val task = ScheduledTask(
            label = "Morning", timeOfDayHour = 8, timeOfDayMinute = 0, prompt = "Review",
            repeatMode = ScheduledRepeatMode.DAILY,
        )
        fun current(live: ScheduledTask?, owner: String = "original") =
            AlarmWork.current(task, live, "original", owner)
        assertFalse(current(task, "switched"))
        assertFalse(current(null))
        assertFalse(current(task.copy(enabled = false)))
        assertFalse(current(task.copy(prompt = "Another task")))
        assertTrue(current(task.copy(lastFiredAt = 5L, lastResultPreview = "done")))
        val once = task.copy(repeatMode = ScheduledRepeatMode.ONCE)
        val disarmed = once.copy(enabled = false)
        assertTrue(AlarmWork.canReceive(once, 0))
        assertFalse(AlarmWork.canReceive(disarmed, 0))
        assertTrue(AlarmWork.canReceive(disarmed, 1))
        assertFalse(AlarmWork.canReceive(once, 1))
        assertFalse(AlarmWork.canReceive(task.copy(enabled = false), 1))
        assertTrue(AlarmWork.current(once, disarmed, "original", "original"))
        assertTrue(AlarmWork.current(disarmed, disarmed, "original", "original")) // Delayed retry.
        assertFalse(AlarmWork.current(disarmed, once, "original", "original")) // User rearmed it.
    }

    @Test fun repeatedNetworkCallbacksDuringRegistrationAndAfterCleanupAreHarmless() = runTest {
        var detached = 0
        lateinit var late: () -> Unit
        val ready = AlarmWork.awaitNetwork(30_000L, { false }) { notify ->
            late = notify
            notify()
            notify()
            return@awaitNetwork { detached++ }
        }
        assertTrue(ready)
        late()
        assertEquals(1, detached)
    }

    @Test fun reconnectBetweenProbesDoesNotWaitAndTimeoutDetaches() = runTest {
        var probes = 0
        var detached = 0
        assertTrue(AlarmWork.awaitNetwork(30_000L, { ++probes == 2 }) { { detached++ } })
        assertEquals(0L, testScheduler.currentTime)
        assertFalse(AlarmWork.awaitNetwork(30_000L, { false }) { { detached++ } })
        assertEquals(30_000L, testScheduler.currentTime)
        assertEquals(2, detached)
    }

    @Test fun stopDuringNetworkWaitDetachesAndLateValidationCannotDispatch() = runTest {
        val alarms = AlarmWork()
        var detached = 0
        lateinit var late: () -> Unit
        alarms.handoff(this, {}, {}) {
            AlarmWork.awaitNetwork(30_000L, { false }) { notify ->
                late = notify
                return@awaitNetwork { detached++ }
            }
            error("sent after Stop")
        }
        runCurrent()
        alarms.cancelAll()
        runCurrent()
        late()
        assertEquals(1, detached)
        assertEquals(0, alarms.count)
    }
}
