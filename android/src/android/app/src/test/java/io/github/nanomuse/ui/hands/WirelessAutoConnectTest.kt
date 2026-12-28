package io.github.nanomuse.ui.hands

import androidx.compose.runtime.AbstractApplier
import androidx.compose.runtime.BroadcastFrameClock
import androidx.compose.runtime.Composition
import androidx.compose.runtime.Recomposer
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshots.Snapshot
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class WirelessAutoConnectTest {
    private val clock = BroadcastFrameClock()
    private var ready by mutableStateOf(true)
    private var wirelessDebugging by mutableStateOf<Boolean?>(true)
    private var attempts = 0
    private var dropped = 0

    private fun TestScope.open(connect: suspend () -> Unit): Composition {
        val recomposer = Recomposer(backgroundScope.coroutineContext)
        backgroundScope.launch(UnconfinedTestDispatcher(testScheduler) + clock) { recomposer.runRecomposeAndApplyChanges() }
        return Composition(NoNodes, recomposer).also {
            it.setContent {
                WirelessAutoConnect(
                    ready = ready,
                    wirelessDebugging = wirelessDebugging,
                    connect = {
                        attempts++
                        connect()
                    },
                    onDropped = { dropped++ },
                )
            }
            frame()
        }
    }

    private fun TestScope.frame() {
        Snapshot.sendApplyNotifications()
        runCurrent()
        clock.sendFrame(0)
        runCurrent()
    }

    @Test
    fun attemptSurvivesTheStatusChangeItCauses() = runTest {
        val answered = CompletableDeferred<Unit>()
        var finished = false
        val screen = open {
            ready = false
            answered.await()
            finished = true
        }
        frame()

        answered.complete(Unit)
        frame()
        assertTrue("the attempt was cancelled by its own status change", finished)
        assertEquals(1, attempts)
        assertEquals(0, dropped)
        screen.dispose()
    }

    @Test
    fun droppedConnectionIsNotRetriedForever() = runTest {
        val screen = open { ready = false }
        frame()
        ready = true
        frame()

        assertEquals(1, attempts)
        assertEquals(1, dropped)
        screen.dispose()
    }

    @Test
    fun switchingWirelessDebuggingBackOnConnectsAgain() = runTest {
        val screen = open { ready = false }
        frame()
        wirelessDebugging = false
        frame()
        wirelessDebugging = true
        ready = true
        frame()

        assertEquals(2, attempts)
        assertEquals(0, dropped)
        screen.dispose()
    }

    @Test
    fun leavingTheScreenEndsTheAttempt() = runTest {
        var ended = false
        val screen = open {
            try {
                awaitCancellation()
            } finally {
                ended = true
            }
        }

        screen.dispose()
        runCurrent()
        assertTrue(ended)
    }

    private object NoNodes : AbstractApplier<Unit>(Unit) {
        override fun insertTopDown(index: Int, instance: Unit) = Unit
        override fun insertBottomUp(index: Int, instance: Unit) = Unit
        override fun remove(index: Int, count: Int) = Unit
        override fun move(from: Int, to: Int, count: Int) = Unit
        override fun onClear() = Unit
    }
}
