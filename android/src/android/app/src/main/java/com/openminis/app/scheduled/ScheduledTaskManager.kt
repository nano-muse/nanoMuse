package com.openminis.app.scheduled

import android.app.AlarmManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build
import com.openminis.app.logging.AppLogger

/**
 * [T-android-scheduled-tasks-design] Schedules / cancels AlarmManager
 * entries for [ScheduledTask] rows held in [ScheduledTaskStore]. Pairs with
 * [ScheduledTaskAlarmReceiver] which fires on the trigger and hands the
 * task off to [ScheduledAgentRunner].
 *
 * Repeating tasks (DAILY / WEEKDAYS / CUSTOM) are NOT scheduled via
 * AlarmManager.setRepeating — that primitive is inexact on Android 19+
 * and Doze makes it worse. Instead the receiver re-schedules the next
 * occurrence after every fire, giving Doze-tolerant precision.
 */
class ScheduledTaskManager(private val context: Context) {

    private val alarmManager = context.getSystemService(Context.ALARM_SERVICE) as AlarmManager
    private val store = ScheduledTaskStore(context)

    init { ensureNotificationChannel() }

    /** Read-only access to persistence for callers that only need data. */
    fun store(): ScheduledTaskStore = store

    fun list(): List<ScheduledTask> = store.all()
    fun get(taskId: String): ScheduledTask? = store.get(taskId)

    fun create(task: ScheduledTask): ScheduledTask {
        store.upsert(task)
        if (task.enabled) registerAlarm(task)
        return task
    }

    fun update(task: ScheduledTask): ScheduledTask {
        cancelAlarm(task.id)
        store.upsert(task)
        if (task.enabled) registerAlarm(task)
        return task
    }

    fun setEnabled(taskId: String, enabled: Boolean) {
        val t = store.get(taskId) ?: return
        val updated = t.copy(enabled = enabled)
        store.upsert(updated)
        // nanoMuse: re-enabling a one-shot replaces any delayed retry from its previous run.
        cancelAlarm(taskId)
        if (enabled) registerAlarm(updated)
    }

    fun delete(taskId: String) {
        cancelAlarm(taskId)
        store.delete(taskId)
    }

    /**
     * Re-register every enabled task with AlarmManager. Called from
     * [com.openminis.app.offload.AlarmReceiver]'s BOOT_COMPLETED branch
     * so persisted tasks survive a device reboot.
     */
    fun rescheduleAll() {
        val tasks = store.all()
        if (tasks.isEmpty()) {
            AppLogger.info(TAG, "rescheduleAll: no tasks")
            return
        }
        var count = 0
        for (t in tasks) {
            if (!t.enabled) continue
            registerAlarm(t)
            count++
        }
        AppLogger.info(TAG, "rescheduleAll: re-registered $count enabled task(s)")
    }

    /**
     * Called by the receiver after firing — for repeating tasks, schedule
     * the next occurrence. ONCE tasks get disabled in-place (enabled=false)
     * so they linger in the list with their lastResult* metadata visible.
     */
    fun rescheduleNext(taskId: String) {
        val t = store.get(taskId) ?: return
        if (t.repeatMode == ScheduledRepeatMode.ONCE) {
            // Mark fired ONCE task as disabled — keep row so the user can
            // see its last result, re-enable if they want to re-run.
            store.upsert(t.copy(enabled = false))
            return
        }
        registerAlarm(t)
    }

    // nanoMuse: [GH#557] scheduledForMs is the trigger instant the alarm
    // was armed for (null when the run was started by hand); it lands on
    // the run record so the history can name the time a run belongs to.
    fun markFired(
        taskId: String,
        sessionId: String?,
        resultPreview: String?,
        ok: Boolean = true,
        scheduledForMs: Long? = null,
    ) {
        val t = store.get(taskId) ?: return
        val now = System.currentTimeMillis()
        // [T-android-scheduled-tasks-run-records] Prepend a run record
        // (newest-first), capped at MAX_RUN_HISTORY. lastResult* are kept in
        // sync for back-compat but are no longer surfaced in the list UI.
        val run = ScheduledRun(
            firedAt = now,
            sessionId = sessionId,
            preview = resultPreview,
            ok = ok,
            scheduledForMs = scheduledForMs,
        )
        val history = (listOf(run) + t.runHistory).take(ScheduledTask.MAX_RUN_HISTORY)
        store.upsert(
            t.copy(
                lastFiredAt = now,
                lastResultPreview = resultPreview,
                lastResultSessionId = sessionId,
                runHistory = history,
            ),
        )
    }

    /** Schedule a short delayed retry after a transient post-Doze network failure. */
    fun scheduleRetry(taskId: String, scheduledForMs: Long?, retryAttempt: Int, delayMs: Long) {
        val triggerAt = System.currentTimeMillis() + delayMs
        val intent = Intent(context, ScheduledTaskAlarmReceiver::class.java).apply {
            action = ACTION_FIRE
            putExtra(EXTRA_TASK_ID, taskId)
            putExtra(EXTRA_RETRY_ATTEMPT, retryAttempt)
            if (scheduledForMs != null && scheduledForMs > 0L) {
                putExtra(EXTRA_TRIGGER_AT_MS, scheduledForMs)
            }
        }
        val pi = PendingIntent.getBroadcast(
            context,
            ("retry:$taskId").hashCode(),
            intent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        try {
            alarmManager.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, triggerAt, pi)
            AppLogger.info(TAG, "scheduled retry #$retryAttempt for task=$taskId in ${delayMs / 1000}s")
        } catch (_: Throwable) {
            runCatching { alarmManager.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, triggerAt, pi) }
        }
    }

    private fun registerAlarm(task: ScheduledTask) {
        val triggerAt = task.nextTriggerMs() ?: run {
            AppLogger.warning(TAG, "task ${task.id} has no next trigger — skipping register")
            return
        }
        // nanoMuse: [GH#557] the armed instant rides the intent so the
        // receiver can attribute the run to one of the task's times.
        val pi = buildPendingIntent(task.id, triggerAt)
        val canExact = Build.VERSION.SDK_INT < Build.VERSION_CODES.S || alarmManager.canScheduleExactAlarms()
        try {
            if (canExact) {
                // setAlarmClock breaks OEM overnight deep Doze (vivo/MIUI/ColorOS) where
                // setExactAndAllowWhileIdle is frequently deferred or dropped until screen-on.
                val launchIntent = context.packageManager.getLaunchIntentForPackage(context.packageName)
                val showPi = if (launchIntent != null) {
                    PendingIntent.getActivity(
                        context,
                        ("show:${task.id}").hashCode(),
                        launchIntent,
                        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                    )
                } else {
                    pi
                }
                alarmManager.setAlarmClock(AlarmManager.AlarmClockInfo(triggerAt, showPi), pi)
                AppLogger.info(TAG, "registered alarmClock task=${task.id} label=\"${task.label}\" triggerAt=$triggerAt")
            } else {
                alarmManager.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, triggerAt, pi)
                AppLogger.info(TAG, "registered exactIdle task=${task.id} label=\"${task.label}\" triggerAt=$triggerAt")
            }
        } catch (e: SecurityException) {
            // S+ users may have revoked SCHEDULE_EXACT_ALARM — fall back
            // to inexact so we still fire eventually rather than dropping.
            AppLogger.warning(
                TAG,
                "exact-alarm denied for task=${task.id} (${e.message}); falling back to inexact",
            )
            try {
                alarmManager.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, triggerAt, pi)
            } catch (t2: Throwable) {
                AppLogger.error(TAG, "inexact fallback failed for task=${task.id}: ${t2.message}")
            }
        }
    }

    private fun cancelAlarm(taskId: String) {
        val pi = buildPendingIntent(taskId)
        alarmManager.cancel(pi)
        pi.cancel()
        // nanoMuse: edits, disabling, deletion and sign-out also invalidate a pending Doze retry.
        val retry = Intent(context, ScheduledTaskAlarmReceiver::class.java).apply { action = ACTION_FIRE }
        PendingIntent.getBroadcast(
            context, ("retry:$taskId").hashCode(), retry,
            PendingIntent.FLAG_NO_CREATE or PendingIntent.FLAG_IMMUTABLE,
        )?.let {
            alarmManager.cancel(it)
            it.cancel()
        }
    }

    // nanoMuse: [GH#557] triggerAtMs is an intent extra only: extras do
    // not take part in PendingIntent matching, so cancelAlarm's extra-less
    // intent still cancels the armed one.
    private fun buildPendingIntent(taskId: String, triggerAtMs: Long? = null): PendingIntent {
        val intent = Intent(context, ScheduledTaskAlarmReceiver::class.java).apply {
            action = ACTION_FIRE
            putExtra(EXTRA_TASK_ID, taskId)
            if (triggerAtMs != null) putExtra(EXTRA_TRIGGER_AT_MS, triggerAtMs)
        }
        val requestCode = taskId.hashCode() and 0x7FFFFFFF
        val flags = PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        return PendingIntent.getBroadcast(context, requestCode, intent, flags)
    }

    private fun ensureNotificationChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return
        val nm = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (nm.getNotificationChannel(CHANNEL_ID) != null) return
        val channel = NotificationChannel(
            CHANNEL_ID,
            CHANNEL_NAME,
            NotificationManager.IMPORTANCE_DEFAULT,
        ).apply {
            description = "Posts when a scheduled task finishes running."
        }
        nm.createNotificationChannel(channel)
    }

    companion object {
        private const val TAG = "ScheduledTaskManager"
        const val ACTION_FIRE = "com.openminis.app.scheduled.FIRE"
        const val EXTRA_TASK_ID = "task_id"
        // nanoMuse: [GH#557]
        const val EXTRA_TRIGGER_AT_MS = "trigger_at_ms"
        const val EXTRA_RETRY_ATTEMPT = "retry_attempt"
        const val CHANNEL_ID = "minis_scheduled_tasks"
        private const val CHANNEL_NAME = "Scheduled Tasks"
    }
}
