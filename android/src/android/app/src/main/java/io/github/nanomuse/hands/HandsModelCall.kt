package io.github.nanomuse.hands

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException
import java.util.concurrent.atomic.AtomicReference
import kotlin.coroutines.CoroutineContext
import kotlin.coroutines.EmptyCoroutineContext

/**
 * Cancellation handle for a single in-flight screen-model call. Calling [cancel] cancels the
 * coroutine [job] and immediately unblocks the waiting [HandsOperator] run thread even if the
 * underlying HTTP/DNS call ignores coroutine cancellation.
 */
internal class HandsDecisionHandle(
    private val job: Job,
    private val wakeCancelled: () -> Unit,
) {
    fun cancel() {
        job.cancel()
        wakeCancelled()
    }
}

/**
 * Runs one suspending screen-model call off the [HandsOperator] run thread while keeping the
 * run thread bounded by both [timeoutMs] and explicit cancellation (Stop, Pause, handoff, or
 * chat cancellation).
 *
 * Unlike `runBlocking { withTimeout(...) { ... } }`, which stays parked until every child
 * coroutine finishes even after timeout or cancellation, [await] unblocks as soon as [cancel]
 * is triggered or the wall-clock deadline expires, while still cancelling the coroutine in the
 * background.
 */
internal object HandsModelCall {
    internal const val HARD_DEADLINE_GRACE_MS = 5_000L

    fun <T> await(
        parentJob: Job,
        callingContext: CoroutineContext = EmptyCoroutineContext,
        timeoutMs: Long,
        graceMs: Long = HARD_DEADLINE_GRACE_MS,
        dispatcher: CoroutineDispatcher = Dispatchers.IO,
        shouldCancel: () -> Boolean = { false },
        onAttach: (HandsDecisionHandle) -> Unit = {},
        onDetach: (HandsDecisionHandle) -> Unit = {},
        block: suspend () -> T,
    ): T {
        val decisionJob = Job(parentJob)
        val done = CountDownLatch(1)
        val outcome = AtomicReference<Result<T>?>(null)
        val wakeCancelled: () -> Unit = {
            if (outcome.compareAndSet(null, Result.failure(CancellationException("screen model call cancelled")))) {
                done.countDown()
            }
        }
        val handle = HandsDecisionHandle(decisionJob, wakeCancelled)
        onAttach(handle)
        val scope = CoroutineScope(callingContext + dispatcher + decisionJob)
        val task = scope.launch {
            val result = try {
                Result.success(withTimeout(timeoutMs) { block() })
            } catch (t: Throwable) {
                Result.failure(t)
            }
            if (outcome.compareAndSet(null, result)) {
                done.countDown()
            }
        }
        try {
            if (shouldCancel() || !parentJob.isActive) {
                handle.cancel()
            }
            val safeGrace = graceMs.coerceAtLeast(0L)
            val waitMs = if (timeoutMs > Long.MAX_VALUE - safeGrace) {
                Long.MAX_VALUE
            } else {
                (timeoutMs + safeGrace).coerceAtLeast(1L)
            }
            val finished = done.await(waitMs, TimeUnit.MILLISECONDS)
            if (!finished) {
                val timeout = TimeoutException("screen model did not respond within ${timeoutMs}ms")
                outcome.compareAndSet(null, Result.failure(timeout))
                task.cancel()
                decisionJob.cancel()
                throw timeout
            }
            val result = outcome.get()
                ?: throw CancellationException("screen model call interrupted")
            return result.getOrThrow()
        } catch (ie: InterruptedException) {
            task.cancel()
            decisionJob.cancel()
            throw CancellationException("screen model call interrupted").apply { initCause(ie) }
        } finally {
            onDetach(handle)
            task.cancel()
            decisionJob.cancel()
        }
    }
}
