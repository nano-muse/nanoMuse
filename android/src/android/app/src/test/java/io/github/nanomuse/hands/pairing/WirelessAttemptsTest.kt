package io.github.nanomuse.hands.pairing

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class WirelessAttemptsTest {
    private val status = MutableStateFlow<WirelessStatus>(WirelessStatus.WirelessDebuggingOff)
    private val attempts = WirelessAttempts(status)
    private val failed = WirelessStatus.Failed(WirelessFailure.ConnectFailed)

    private fun interrupted(cause: Throwable): WirelessStatus =
        if (cause is TimeoutCancellationException) failed else WirelessStatus.WirelessDebuggingOff

    private suspend fun attempt(block: suspend () -> WirelessStatus) = attempts.run(::interrupted, block = block)

    private fun TestScope.start(block: suspend () -> WirelessStatus) =
        backgroundScope.launch { attempt(block) }.also { runCurrent() }

    @Test
    fun successStaysRunning() = runTest {
        val connected = CompletableDeferred<Unit>()
        val job = start {
            connected.await()
            WirelessStatus.Running
        }
        assertEquals(WirelessStatus.Connecting, status.value)

        connected.complete(Unit)
        job.join()
        attempts.cancel { WirelessStatus.WirelessDebuggingOff }
        assertEquals(WirelessStatus.Running, status.value)
    }

    @Test
    fun cancellationSettlesTheStatusAndReachesTheCaller() = runTest {
        var continued = false
        val job = backgroundScope.launch {
            attempt { awaitCancellation() }
            continued = true
        }
        runCurrent()
        assertEquals(WirelessStatus.Connecting, status.value)

        job.cancel()
        job.join()
        assertEquals(WirelessStatus.WirelessDebuggingOff, status.value)
        assertFalse("cancellation of the caller must not be swallowed", continued)
    }

    @Test
    fun cancellationFromTheConnectionIsNotMistakenForReplacement() = runTest {
        val cancelled = CancellationException("connection closed")
        val result = runCatching { attempt { throw cancelled } }
        assertTrue(result.exceptionOrNull() is CancellationException)
        assertEquals(WirelessStatus.WirelessDebuggingOff, status.value)
    }

    @Test
    fun timeoutBecomesAFailure() = runTest {
        assertNull(withTimeoutOrNull(18_000) { attempt { awaitCancellation() } })
        assertEquals(failed, status.value)
    }

    @Test
    fun errorSettlesTheStatusAndReachesTheCaller() = runTest {
        val error = runCatching { attempt { error("keystore") } }.exceptionOrNull()
        assertTrue(error is IllegalStateException)
        assertEquals(WirelessStatus.WirelessDebuggingOff, status.value)
    }

    @Test
    fun replacedAttemptUnwindsFirstAndCannotPublish() = runTest {
        val unwound = CompletableDeferred<Unit>()
        val connected = CompletableDeferred<Unit>()
        val events = mutableListOf<String>()
        val old = start {
            withContext(NonCancellable) { unwound.await() }
            events += "old done"
            failed
        }
        val new = start {
            events += "new started"
            connected.await()
            WirelessStatus.Running
        }
        assertTrue("the replacement must wait for the old attempt", events.isEmpty())

        unwound.complete(Unit)
        old.join()
        runCurrent()
        assertEquals(listOf("old done", "new started"), events)
        assertEquals(WirelessStatus.Connecting, status.value)
        assertFalse("being replaced is not a cancellation of the caller", old.isCancelled)

        connected.complete(Unit)
        new.join()
        assertEquals(WirelessStatus.Running, status.value)
    }

    @Test
    fun abandonedAttemptReleasesTheStatusAtOnce() = runTest {
        val unwound = CompletableDeferred<Unit>()
        val job = start {
            withContext(NonCancellable) { unwound.await() }
            WirelessStatus.Running
        }

        attempts.cancel { WirelessStatus.WirelessDebuggingOff }
        assertEquals(WirelessStatus.WirelessDebuggingOff, status.value)

        unwound.complete(Unit)
        job.join()
        assertEquals("an abandoned attempt must not publish", WirelessStatus.WirelessDebuggingOff, status.value)
    }

    @Test
    fun updatesWaitForTheAttemptInProgress() = runTest {
        val job = start { awaitCancellation() }
        attempts.update { WirelessStatus.NotPaired }
        assertEquals(WirelessStatus.Connecting, status.value)

        job.cancel()
        job.join()
        attempts.update { WirelessStatus.NotPaired }
        assertEquals(WirelessStatus.NotPaired, status.value)
    }

    @Test
    fun automaticReconnectLeavesAnActivePairingAlone() = runTest {
        val paired = CompletableDeferred<Unit>()
        val pairing = start {
            paired.await()
            WirelessStatus.Running
        }
        attempts.run(::interrupted, WirelessAttempts.Kind.Automatic) { error("replaced pairing") }
        assertEquals(WirelessStatus.Connecting, status.value)
        paired.complete(Unit)
        pairing.join()
        assertEquals(WirelessStatus.Running, status.value)
    }

    @Test
    fun confirmedForgetCannotBeReplacedWhileTheOldConnectionUnwinds() = runTest {
        val release = CompletableDeferred<Unit>()
        start {
            withContext(NonCancellable) { release.await() }
            WirelessStatus.Running
        }
        val forget = backgroundScope.launch {
            attempts.run(::interrupted, WirelessAttempts.Kind.Forget) { WirelessStatus.NotPaired }
        }
        runCurrent()
        attempts.cancel { failed }
        val retry = start { error("replaced forget") }
        release.complete(Unit)
        forget.join()
        retry.join()
        assertEquals(WirelessStatus.NotPaired, status.value)
        attempt { WirelessStatus.Running }
        assertEquals(WirelessStatus.Running, status.value)
    }
}
