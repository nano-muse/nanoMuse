package com.openminis.app.service

// nanoMuse: a queued turn can be cancelled before or just after a slot is granted.
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import java.util.LinkedList
import kotlin.time.TimeSource

/**
 * Limits concurrent agent loop sessions to [maxConcurrent].
 * Excess sessions are suspended in a FIFO queue until a slot frees up.
 */
object SessionConcurrencyManager {
    const val MAX_CONCURRENT = 5

    /** [T-STALL-DIAG] Heartbeat cadence while a turn is blocked on a slot. */
    private const val SLOT_WAIT_WARN_MS = 10_000L

    private val _runningSessions = MutableStateFlow<Set<String>>(emptySet())
    val runningSessions: StateFlow<Set<String>> = _runningSessions.asStateFlow()

    private val _suspendedSessions = MutableStateFlow<List<String>>(emptyList())
    val suspendedSessions: StateFlow<List<String>> = _suspendedSessions.asStateFlow()

    // nanoMuse: queue by invocation, not by session. A new turn may arrive while Stop unwinds.
    private class Waiter(val sessionId: String) {
        val ready = CompletableDeferred<Unit>()
    }
    private val waitQueue = LinkedList<Waiter>()

    suspend fun acquireSlot(sessionId: String) {
        // nanoMuse: never leave a gap between checking capacity and registering the waiter.
        currentCoroutineContext().ensureActive()
        val waiter = synchronized(this) {
            val running = _runningSessions.value
            if (running.size < MAX_CONCURRENT && sessionId !in running) {
                _runningSessions.value = running + sessionId
                null
            } else {
                Waiter(sessionId).also {
                    waitQueue.add(it)
                    _suspendedSessions.value = waitQueue.map(Waiter::sessionId)
                }
            }
        }
        if (waiter == null) {
            // [T-STALL-DIAG] Fast path taken — record who now holds slots so a
            // later leak can be traced back to the turn that opened it.
            println(
                "[T-STALL-DIAG] slot ACQUIRED-fast sid=$sessionId " +
                    "running=${_runningSessions.value.size}/$MAX_CONCURRENT " +
                    "holders=${_runningSessions.value.joinToString(",")}",
            )
            return
        }

        // [T-STALL-DIAG] SLOW PATH — the session or every slot is busy, so this turn is about
        // to suspend with NO timeout. This is the prime suspect for the reported
        // "new session sits on thinking… forever, nothing in the UI, stop button
        // still armed": if a streamJob is killed before its `finally`
        // (process death, cancellation gap), its id is never removed from
        // _runningSessions, and after MAX_CONCURRENT such leaks EVERY new turn
        // blocks here silently and indefinitely.
        //
        // Log WHO holds the slots at the moment we start waiting, then emit a
        // heartbeat while still blocked, so the log distinguishes:
        //   - "waiting, holders are real live sessions"  → legitimate queueing
        //   - "waiting, holders are stale/unknown ids"   → leaked slots (bug)
        val holdersAtWait = _runningSessions.value.toList()
        val waitStart = TimeSource.Monotonic.markNow() // nanoMuse: monotonic also in JVM tests.
        println(
            "[T-STALL-DIAG] slot WAIT-BEGIN sid=$sessionId " +
                "running=${holdersAtWait.size}/$MAX_CONCURRENT " +
                "holders=${holdersAtWait.joinToString(",")} " +
                "queueDepth=${_suspendedSessions.value.size}",
        )
        val watchdog = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.Dispatchers.IO).launch {
            var waited = 0L
            while (true) {
                kotlinx.coroutines.delay(SLOT_WAIT_WARN_MS)
                waited += SLOT_WAIT_WARN_MS
                println(
                    "[T-STALL-DIAG] slot STILL-WAITING sid=$sessionId waitedMs=$waited " +
                        "holders=${_runningSessions.value.joinToString(",")} " +
                        "queueDepth=${_suspendedSessions.value.size} " +
                        "— if these holders are not live turns, slots have LEAKED",
                )
            }
        }

        // nanoMuse: cancellation can win even after releaseSlot handed off the slot.
        try {
            waiter.ready.await()
            currentCoroutineContext().ensureActive()
        } catch (failure: Throwable) {
            val next = synchronized(this) {
                if (waitQueue.remove(waiter)) {
                    _suspendedSessions.value = waitQueue.map(Waiter::sessionId)
                    null
                } else {
                    // Already dequeued: this invocation owns the slot, but its caller
                    // never reached the try/finally that would normally release it.
                    releaseLocked(sessionId)
                }
            }
            next?.ready?.complete(Unit)
            throw failure
        } finally {
            watchdog.cancel()
            println(
                "[T-STALL-DIAG] slot WAIT-END sid=$sessionId " +
                    "waitedMs=${waitStart.elapsedNow().inWholeMilliseconds}",
            )
        }
    }

    /**
     * [T-STALL-DIAG] Snapshot for the send path to log BEFORE it tries to
     * acquire — so a turn that never reaches "slot acquired" still leaves a
     * record of what the manager looked like at that moment.
     */
    fun diagSnapshot(): String =
        "running=${_runningSessions.value.size}/$MAX_CONCURRENT " +
            "holders=${_runningSessions.value.joinToString(",")} " +
            "suspended=${_suspendedSessions.value.joinToString(",")}"

    // nanoMuse: wake outside the lock, since a resumed coroutine can run immediately.
    fun releaseSlot(sessionId: String) {
        val next = synchronized(this) { releaseLocked(sessionId) }
        next?.ready?.complete(Unit)
    }

    // nanoMuse: transfer to the oldest eligible task without running one session twice.
    private fun releaseLocked(sessionId: String): Waiter? {
        val running = _runningSessions.value
        val had = sessionId in running
        val remaining = running - sessionId
        val next = if (had) waitQueue.firstOrNull { it.sessionId !in remaining } else null
        if (next != null) waitQueue.remove(next)
        _runningSessions.value = if (next == null) remaining else remaining + next.sessionId
        if (next != null) _suspendedSessions.value = waitQueue.map(Waiter::sessionId)
        println(
            "[T-STALL-DIAG] slot RELEASED sid=$sessionId wasHeld=$had " +
                "running=${_runningSessions.value.size}/$MAX_CONCURRENT " +
                "holders=${_runningSessions.value.joinToString(",")}",
        )

        return next
    }

    fun isSuspended(sessionId: String): Boolean = sessionId in _suspendedSessions.value
}
