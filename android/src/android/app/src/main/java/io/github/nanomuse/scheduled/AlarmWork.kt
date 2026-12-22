package io.github.nanomuse.scheduled

import com.openminis.app.scheduled.ScheduledRepeatMode
import com.openminis.app.scheduled.ScheduledTask
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONArray
import org.json.JSONException
import java.util.concurrent.ConcurrentHashMap

/** An alarm owns a service lease even before a chat exists or a stream has a slot. */
internal class AlarmWork {
    private val jobs = ConcurrentHashMap.newKeySet<Job>()
    val count: Int get() = jobs.size

    fun handoff(
        scope: CoroutineScope,
        start: () -> Unit,
        finish: () -> Unit,
        work: suspend () -> Unit,
    ) {
        val job = scope.launch(start = CoroutineStart.LAZY) { work() }
        jobs.add(job)
        try {
            // Still in the receiver's foreground-service start window. Do not wait here
            // for configuration, database access, validated networking or a model.
            start()
        } catch (t: Throwable) {
            job.cancel()
            throw t
        } finally {
            // Also releases a lease cancelled by notification Stop before the IO job ran.
            job.invokeOnCompletion {
                jobs.remove(job)
                finish()
            }
        }
        job.start()
    }

    fun cancelAll() { for (job in jobs) job.cancel() }

    companion object {
        /** Only tool outputs from the previous run may follow a scheduled retry target. */
        fun onlyToolResults(parts: String): Boolean = try {
            val records = JSONArray(parts)
            records.length() > 0 && (0 until records.length()).all { i ->
                val item = records.getJSONObject(i)
                item.optString("type") == "toolResult" &&
                    !(item.getJSONObject("value").opt("toolUseId") as? String).isNullOrBlank()
            }
        } catch (_: JSONException) {
            false
        }

        fun canReceive(task: ScheduledTask, retryAttempt: Int): Boolean =
            if (retryAttempt > 0 && task.repeatMode == ScheduledRepeatMode.ONCE) !task.enabled else task.enabled

        /** A one-shot alarm is disarmed by the receiver before handoff. A disabled repeat is stale. */
        fun current(task: ScheduledTask, live: ScheduledTask?, owner: String, activeOwner: String): Boolean {
            if (owner != activeOwner || live == null) return false
            val expectedEnabled = task.repeatMode != ScheduledRepeatMode.ONCE
            if (live.enabled != expectedEnabled) return false
            return task.copy(
                enabled = live.enabled, lastFiredAt = live.lastFiredAt, lastResultPreview = live.lastResultPreview,
                lastResultSessionId = live.lastResultSessionId, runHistory = live.runHistory,
            ) == live
        }

        /** Callback delivery can race the post-registration check, timeout, or Stop. */
        suspend fun awaitNetwork(
            maxWaitMs: Long,
            online: () -> Boolean,
            observe: (ready: () -> Unit) -> (() -> Unit),
        ): Boolean {
            if (online()) return true
            val signal = CompletableDeferred<Unit>()
            val detach = try {
                observe { signal.complete(Unit) }
            } catch (e: CancellationException) {
                throw e
            } catch (_: RuntimeException) {
                // ConnectivityManager may reject registration, e.g. if its callback quota is full.
                return online()
            }
            return try {
                if (online()) true else withTimeoutOrNull(maxWaitMs) {
                    signal.await()
                    true
                } ?: online()
            } finally {
                detach()
            }
        }

        /** Android may reject a service start on wake or a later status update while backgrounded. */
        fun requestService(launch: () -> Unit, refused: (RuntimeException) -> Unit) {
            try {
                launch()
            } catch (e: IllegalStateException) {
                refused(e)
            } catch (e: SecurityException) {
                refused(e)
            }
        }
    }
}
