package com.openminis.app.scheduled

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.SystemClock
import com.openminis.app.logging.AppLogger
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout

/**
 * [T-android-scheduled-tasks-design] Receives an AlarmManager fire and
 * hands the task off to [ScheduledAgentRunner].
 *
 * This is a HANDOFF, not a run: everything here must finish in
 * milliseconds. goAsync() covers only "load the task, arm the next
 * occurrence, start the FGS and hand off the run"; the agent loop
 * itself then runs on [ScheduledAgentRunner]'s app-scoped scope, kept
 * alive by the foreground service (and its wake lock) rather than by this
 * broadcast.
 *
 * [GH#197] It used to await the entire agent loop before calling
 * pending.finish(), which held the broadcast for minutes and ANR-killed
 * the process — and with it every PRoot sandbox child. goAsync() alone
 * does not buy unlimited time; it only defers the deadline, so the work
 * it wraps still has to be short.
 */
class ScheduledTaskAlarmReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        val action = intent.action ?: return
        if (action == Intent.ACTION_BOOT_COMPLETED ||
            action == Intent.ACTION_MY_PACKAGE_REPLACED ||
            action == Intent.ACTION_TIME_CHANGED ||
            action == Intent.ACTION_TIMEZONE_CHANGED ||
            action == android.app.AlarmManager.ACTION_SCHEDULE_EXACT_ALARM_PERMISSION_STATE_CHANGED
        ) {
            val appContext = context.applicationContext
            val pending = goAsync()
            CoroutineScope(SupervisorJob() + Dispatchers.IO).launch {
                try {
                    ScheduledTaskManager(appContext).rescheduleAll()
                } catch (t: Throwable) {
                    AppLogger.error(TAG, "rescheduleAll on $action failed: ${t.message}")
                } finally {
                    pending.finish()
                }
            }
            return
        }
        if (action != ScheduledTaskManager.ACTION_FIRE) return
        val taskId = intent.getStringExtra(ScheduledTaskManager.EXTRA_TASK_ID) ?: return
        val retryAttempt = intent.getIntExtra(ScheduledTaskManager.EXTRA_RETRY_ATTEMPT, 0)
        // nanoMuse: [GH#557] the instant this firing was armed for, put on
        // the intent by the manager; absent on intents from before the
        // field existed, which the run record then leaves unset.
        val triggerAtMs = intent.getLongExtra(ScheduledTaskManager.EXTRA_TRIGGER_AT_MS, -1L)
            .takeIf { it > 0 }

        AppLogger.info(TAG, "fire received: task=$taskId retry=$retryAttempt")

        val pending = goAsync()
        val appContext = context.applicationContext
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
        val startedAt = SystemClock.elapsedRealtime()
        scope.launch {
            try {
                // [GH#197] Hard ceiling on how long this broadcast can stay
                // alive. Everything inside is meant to take milliseconds; the
                // timeout exists so that if any step wedges (a stalled DB
                // read, a hung FGS start), we still release the broadcast
                // instead of holding it until the system ANRs us.
                withTimeout(HANDOFF_TIMEOUT_MS) {
                    val manager = ScheduledTaskManager(appContext)
                    val task = manager.get(taskId) ?: run {
                        AppLogger.warning(TAG, "task $taskId not found in store — skipping")
                        return@withTimeout
                    }
                    // nanoMuse: skip disabled repeats and stale retries for rearmed one-shots.
                    if (!io.github.nanomuse.scheduled.AlarmWork.canReceive(task, retryAttempt)) {
                        AppLogger.info(TAG, "task $taskId no longer due, skipping fire")
                        return@withTimeout
                    }
                    // Schedule the next occurrence FIRST (only on original trigger, not delayed retry)
                    // so a long-running prompt doesn't block tomorrow's fire even if we crash.
                    if (retryAttempt == 0) {
                        manager.rescheduleNext(taskId)
                    }

                    ScheduledAgentRunner.run(
                        appContext,
                        task,
                        waitForCompletion = false,
                        firedTriggerAtMs = triggerAtMs,
                        requireEnabledFeed = true, // nanoMuse: even alarms armed before trigger timestamps
                        retryAttempt = retryAttempt,
                        fromAlarm = true, // nanoMuse: never await cold-start IO on this broadcast.
                    )
                }
            } catch (t: Throwable) {
                // Includes TimeoutCancellationException. The task stays
                // scheduled (rescheduleNext already armed the next occurrence)
                // so a wedged fire self-heals instead of killing the process.
                AppLogger.error(TAG, "task $taskId fire failed: ${t.message}")
            } finally {
                pending.finish()
                // [GH#197] The number to watch: this is the goAsync hold time,
                // i.e. how much of the broadcast ANR budget we consumed. It
                // must stay in the tens of milliseconds. If it ever creeps
                // toward HANDOFF_TIMEOUT_MS, something on the handoff path
                // started blocking again.
                AppLogger.info(
                    TAG,
                    "task $taskId handoff done in ${SystemClock.elapsedRealtime() - startedAt}ms",
                )
            }
        }
    }

    companion object {
        private const val TAG = "ScheduledTaskRecv"

        /**
         * [GH#197] Ceiling for the whole handoff (load task → arm next
         * occurrence → start FGS + dispatch). A manifest-declared receiver
         * gets roughly 10s of background-broadcast budget before the system
         * ANRs it; 8s leaves headroom to log and finish cleanly while still
         * being ~100x more than the handoff actually needs.
         */
        private const val HANDOFF_TIMEOUT_MS = 8_000L
    }
}
