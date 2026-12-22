package io.github.nanomuse.hub

import com.openminis.app.data.db.MessageEntity
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.withTimeoutOrNull

/** Bind a headless result to the exact invocation's saved user row and terminal state. */
internal object HeadlessTurn {
    sealed interface Outcome {
        data object NotStarted : Outcome
        data object TimedOut : Outcome
        data object Cancelled : Outcome
        data object Failed : Outcome
        data class Completed(val text: String) : Outcome
    }

    sealed interface End {
        data class Completed(val partsJson: String) : End
        data object Failed : End
        data object Cancelled : End
    }

    class Receipt(
        val turnId: String,
        val routineLabel: String? = null,
        val rerunMessageId: String? = null,
    ) {
        var started = false
            private set
        var userId: String? = null
            private set
        @Volatile private var stopRequested = false
        private var finalId: String? = null
        private val end = CompletableDeferred<End>()
        val pending: Boolean get() = started && !end.isCompleted
        fun start() { started = true }
        fun saved(id: String) { userId = id }
        /** Only a clean, tool-free model step can supply a final reply. */
        fun finalReply(id: String?, reason: String?) {
            finalId = when (reason) {
                "stop", "end_turn", "stop_sequence" -> id
                else -> null
            }
        }

        suspend fun finish(readPair: suspend (String, String) -> List<MessageEntity>) {
            if (!pending || stopRequested) return
            val user = userId ?: return fail()
            val answer = finalId ?: return fail()
            complete(readPair(user, answer))
        }

        @Synchronized fun complete(rows: List<MessageEntity>) {
            if (end.isCompleted || stopRequested) return
            if (rows.size != 2) return fail()
            val (user, reply) = rows
            if (user.id != userId || (rerunMessageId != null && user.id != rerunMessageId) ||
                user.role != "user" || reply.id != finalId ||
                reply.role != "assistant" || user.sessionId != reply.sessionId ||
                !reply.errorInfo.isNullOrBlank()) return fail()
            end.complete(End.Completed(reply.partsJson))
        }
        @Synchronized fun fail() { if (!stopRequested) end.complete(End.Failed) }
        @Synchronized fun requestStop(): Boolean {
            if (!started || end.isCompleted || stopRequested) return false
            stopRequested = true
            return true
        }
        /** Only the owning coroutine's completion hook confirms that cancellation finished. */
        @Synchronized fun jobEnded(cancelled: Boolean) {
            if (cancelled || stopRequested) end.complete(End.Cancelled)
            else end.complete(End.Failed)
        }
        suspend fun awaitEnd(): End = end.await()
    }

    fun stop(receipt: Receipt?, turnId: String, cancel: () -> Unit): Boolean {
        if (receipt == null || receipt.turnId != turnId || !receipt.requestStop()) return false
        cancel()
        return true
    }

    suspend fun run(
        turnId: String,
        timeoutMs: Long,
        send: (Receipt) -> Unit,
        stop: (Receipt) -> Unit,
        text: (String) -> String?,
        routineLabel: String? = null,
        rerunMessageId: String? = null,
    ): Outcome {
        if (rerunMessageId != null && (routineLabel == null || rerunMessageId.isBlank())) return Outcome.NotStarted
        val receipt = Receipt(turnId, routineLabel, rerunMessageId)
        send(receipt)
        if (!receipt.started) return Outcome.NotStarted
        val terminal = try {
            withTimeoutOrNull(timeoutMs) { receipt.awaitEnd() }
        } catch (e: CancellationException) {
            stop(receipt)
            throw e
        }
        val partsJson = when (val end = terminal) {
            null -> { stop(receipt); return Outcome.TimedOut }
            End.Cancelled -> return Outcome.Cancelled
            End.Failed -> return Outcome.Failed
            is End.Completed -> end.partsJson
        }
        val answer = text(partsJson)?.trim().orEmpty()
        return if (answer.isEmpty()) Outcome.Failed else Outcome.Completed(answer)
    }
}
