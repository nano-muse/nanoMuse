package io.github.nanomuse.hands.pairing

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.job
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/**
 * Runs pairing and connection attempts one at a time and publishes their outcome to [status].
 * [WirelessStatus.Connecting] is only ever shown on behalf of a live attempt, so it cannot outlast
 * one that timed out or was cancelled, and an attempt that was replaced can no longer publish.
 */
internal class WirelessAttempts(private val status: MutableStateFlow<WirelessStatus>) {
    /** Held while an attempt works or unwinds, so a replacement starts only after the old one is done. */
    private val turn = Mutex()

    /** The attempt allowed to publish, or null when nothing is in progress. */
    private var owner: Job? = null
    private var forgetting = false

    enum class Kind { User, Automatic, Forget }
    private class Superseded : CancellationException()

    /**
     * Runs [block] and publishes the status it returns, or the one
     * from [interrupted] if it throws. Returns normally when this attempt is itself replaced or
     * abandoned. Automatic attempts yield to ongoing work, and forgetting cannot be replaced.
     * Cancellation of the caller still propagates. Must not be called from [block].
     */
    suspend fun run(
        interrupted: (Throwable) -> WirelessStatus,
        kind: Kind = Kind.User,
        block: suspend () -> WirelessStatus,
    ) {
        try {
            coroutineScope {
                val attempt = coroutineContext.job
                attempt.ensureActive()
                val replaced = synchronized(this@WirelessAttempts) {
                    // Claim the turn atomically. A background reconnect must never preempt
                    // pairing, and no new connection may interrupt confirmed key removal.
                    if (forgetting || (kind == Kind.Automatic && owner != null)) return@coroutineScope
                    val previous = owner
                    owner = attempt
                    forgetting = kind == Kind.Forget
                    status.value = WirelessStatus.Connecting
                    previous
                }
                replaced?.cancel(Superseded())
                val outcome = try {
                    turn.withLock { block() }
                } catch (cause: Throwable) {
                    settle(attempt, interrupted(cause))
                    throw cause
                }
                settle(attempt, outcome)
            }
        } catch (_: Superseded) {
            // Rethrows when the caller was cancelled. Otherwise only this attempt was.
            currentCoroutineContext().ensureActive()
        }
    }

    /** Abandons the attempt in progress, if any, and shows [next] without waiting for it to unwind. */
    fun cancel(next: () -> WirelessStatus) {
        val abandoned = synchronized(this) {
            if (forgetting) return
            owner?.also {
                owner = null
                status.value = next()
            }
        }
        abandoned?.cancel(Superseded())
    }

    /** Applies an update that did not come from an attempt. An attempt in progress takes precedence. */
    fun update(transform: (WirelessStatus) -> WirelessStatus) = synchronized(this) {
        if (owner == null) status.value = transform(status.value)
    }

    private fun settle(attempt: Job, outcome: WirelessStatus) = synchronized(this) {
        if (owner === attempt) {
            owner = null
            forgetting = false
            status.value = outcome
        }
    }
}
