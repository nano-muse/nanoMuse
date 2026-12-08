package io.github.nanomuse.hands

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException
import java.util.concurrent.atomic.AtomicReference

class HandsModelCallTest {
    @Test
    fun `returns model reply normally and detaches handle`() {
        val parent = Job()
        val active = AtomicReference<HandsDecisionHandle?>(null)
        val reply = HandsModelCall.await(
            parentJob = parent,
            timeoutMs = 2_000L,
            graceMs = 500L,
            onAttach = { active.set(it) },
            onDetach = { active.compareAndSet(it, null) },
        ) {
            delay(10)
            "Thought: ok\nAction: {\"action\":\"terminate\"}"
        }
        assertTrue(reply.contains("terminate"))
        assertNull(active.get())
    }

    @Test
    fun `propagates provider errors without hanging`() {
        val parent = Job()
        try {
            HandsModelCall.await<String>(
                parentJob = parent,
                timeoutMs = 2_000L,
                graceMs = 500L,
            ) {
                throw IllegalStateException("provider 503")
            }
            fail("expected provider error")
        } catch (e: IllegalStateException) {
            assertEquals("provider 503", e.message)
        }
    }

    @Test
    fun `cancel unblocks immediately even when model call ignores coroutine cancellation`() {
        val parent = Job()
        val active = AtomicReference<HandsDecisionHandle?>(null)
        val started = CountDownLatch(1)
        val releaseWorker = CountDownLatch(1)
        val worker = Thread {
            assertTrue(started.await(2, TimeUnit.SECONDS))
            Thread.sleep(30)
            parent.cancel()
            active.get()?.cancel()
        }
        worker.start()
        val t0 = System.nanoTime()
        try {
            HandsModelCall.await<String>(
                parentJob = parent,
                timeoutMs = 5_000L,
                graceMs = 2_000L,
                onAttach = { active.set(it) },
                onDetach = { active.compareAndSet(it, null) },
            ) {
                started.countDown()
                // Simulate non-cancellable blocking I/O ignoring coroutine cancellation.
                releaseWorker.await(5, TimeUnit.SECONDS)
                "late"
            }
            fail("expected CancellationException")
        } catch (_: CancellationException) {
            val elapsedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - t0)
            assertTrue("expected prompt cancel, took ${elapsedMs}ms", elapsedMs < 1_500L)
        } finally {
            releaseWorker.countDown()
            worker.join(2_000L)
        }
        assertNull(active.get())
    }

    @Test
    fun `hard wall-clock deadline unblocks a non-cancellable stalled call`() {
        val parent = Job()
        val releaseWorker = CountDownLatch(1)
        val t0 = System.nanoTime()
        try {
            HandsModelCall.await<String>(
                parentJob = parent,
                timeoutMs = 80L,
                graceMs = 40L,
            ) {
                // Ignore coroutine timeout cancellation completely.
                releaseWorker.await(5, TimeUnit.SECONDS)
                "never"
            }
            fail("expected TimeoutException")
        } catch (_: TimeoutException) {
            val elapsedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - t0)
            assertTrue("expected bounded wait, took ${elapsedMs}ms", elapsedMs < 1_500L)
        } finally {
            releaseWorker.countDown()
        }
    }

    @Test
    fun `pre-cancelled stop flag cancels immediately without waiting for timeout`() {
        val parent = Job()
        val releaseWorker = CountDownLatch(1)
        val t0 = System.nanoTime()
        try {
            HandsModelCall.await<String>(
                parentJob = parent,
                timeoutMs = 5_000L,
                graceMs = 2_000L,
                shouldCancel = { true },
            ) {
                releaseWorker.await(5, TimeUnit.SECONDS)
                "never"
            }
            fail("expected CancellationException")
        } catch (_: CancellationException) {
            val elapsedMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - t0)
            assertTrue("expected immediate cancel, took ${elapsedMs}ms", elapsedMs < 1_000L)
        } finally {
            releaseWorker.countDown()
        }
    }
}
