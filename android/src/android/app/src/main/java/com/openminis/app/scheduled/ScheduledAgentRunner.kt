package com.openminis.app.scheduled

import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.Uri
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import com.openminis.app.MinisApp
import com.openminis.app.R // nanoMuse
import com.openminis.app.debug.HeadlessChatRunner
import com.openminis.app.logging.AppLogger
import com.openminis.app.service.AgentForegroundService
import com.openminis.app.service.SessionActivityTracker
import io.github.nanomuse.account.AccountData
import io.github.nanomuse.scheduled.AlarmWork
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/**
 * [T-android-scheduled-tasks-design] Headless agent launch for scheduled
 * tasks. Mirrors the shape of iOS SendPromptIntent.perform():
 *
 *  - resolve a session id (NEW_SESSION → create row; APPEND_TO → reuse)
 *  - run the prompt through the existing agent loop (via [HeadlessChatRunner])
 *  - post a "completed" notification with a deep-link back to the session
 *  - hand the result preview back to [ScheduledTaskManager] for the row
 *
 * nanoMuse: a new scheduled prompt must own its turn immediately. A busy chat
 * rejects it instead of queuing it behind an unrelated reply.
 */
object ScheduledAgentRunner {

    private const val TAG = "ScheduledAgentRunner"
    private const val RUN_TIMEOUT_MS = 10 * 60 * 1000L  // 10 min ceiling
    private const val MAX_DOZE_RETRIES = 2
    private val DOZE_RETRY_DELAYS_MS = longArrayOf(2 * 60 * 1000L, 5 * 60 * 1000L)

    /**
     * App-scoped scope for fire-and-forget completion work when a caller asks
     * NOT to wait (the "Run now" button). Outlives the editor screen so the
     * agent loop + completion notification finish even after the user leaves.
     */
    private val bgScope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    /**
     * Fire a scheduled task.
     *
     * @param waitForCompletion when true, suspend until the agent loop
     *   finishes, then mark-fired + post the completion notification before
     *   returning. When false, return as soon as the session is resolved and
     *   the prompt is dispatched — the agent keeps running in the background
     *   and the completion (mark-fired + notification) is finished off an
     *   app-scoped coroutine. Mirrors iOS SendPromptIntent's waitForResult
     *   flag.
     *
     *   [GH#197] NEVER pass true from a BroadcastReceiver. Waiting here can
     *   take up to [RUN_TIMEOUT_MS] (10 min) and the wait lands on the main
     *   thread (HeadlessChatRunner.prompt/retry are
     *   `withContext(Dispatchers.Main)`), so a receiver that waits blows its
     *   ~10s broadcast budget and gets the whole process ANR-killed, along
     *   with every PRoot sandbox child. The alarm path passing the default
     *   `true` was exactly that bug. Waiting is only safe off a broadcast —
     *   e.g. the minis-scheduled CLI, which runs in its own offload thread.
     * @param firedTriggerAtMs nanoMuse: [GH#557] the trigger instant the
     *   alarm was armed for, recorded on the run so the history can show
     *   which of the task's times it belongs to. Null for runs started by
     *   hand (Run now, the CLI), which belong to no scheduled time.
     * @param fromAlarm nanoMuse: transfer ownership synchronously and return null immediately.
     *   The app scope resolves the session after the broadcast has finished.
     * @return for callers outside a receiver, the session id once the action has been DISPATCHED (resolved +
     *   prompt sent), or null when the runner couldn't even start (no provider,
     *   target chat gone, MinisApp not initialized).
     */
    suspend fun run(
        context: Context,
        task: ScheduledTask,
        waitForCompletion: Boolean = true,
        firedTriggerAtMs: Long? = null, // nanoMuse: [GH#557] armed trigger instant
        requireEnabledFeed: Boolean = false,
        retryAttempt: Int = 0,
        feedWrite: io.github.nanomuse.feed.FeedWriteRequest? = null, // nanoMuse: explicit Feed button only
        fromAlarm: Boolean = false, // nanoMuse: owns a service lease before resolving a session.
    ): String? {
        val app = context.applicationContext as? MinisApp ?: run {
            AppLogger.error(TAG, "Application is not MinisApp — skipping task ${task.id}")
            return null
        }
        if (!app.subsystemsReady()) {
            AppLogger.error(
                TAG,
                "MinisApp subsystems not initialized (safe-mode or failed init) — skipping task ${task.id}",
            )
            ScheduledTaskManager(app).markFired(
                task.id, null, "App subsystems not ready", ok = false, scheduledForMs = firedTriggerAtMs,
            )
            return null
        }

        // nanoMuse: never dispatch an old Feed button request as a regular tool-enabled task.
        val preparation = io.github.nanomuse.feed.FeedPreparationRunner.identify(app, task, feedWrite)
        if (feedWrite != null && (preparation == null || requireEnabledFeed || firedTriggerAtMs != null)) return null

        // nanoMuse: capture the owner and Feed identity before the alarm leaves the receiver.
        val owner = if (fromAlarm) AccountData.key(app) else null
        fun current(): Boolean = owner == null || (
            AlarmWork.current(task, ScheduledTaskStore(app).get(task.id), owner, AccountData.key(app)) &&
                (preparation == null || io.github.nanomuse.feed.FeedPreparationRunner.current(app, preparation))
            )

        suspend fun resolve(): String? {
            val id = withContext(Dispatchers.IO) {
                // A cold provider load may outlast the broadcast's 8 s deadline.
                withTimeoutOrNull(10_000L) { app.providerRepository.awaitConfigLoaded() }
                if (current()) resolveSessionId(app, task) else null
            }
            if (id == null && current()) {
                ScheduledTaskManager(app).markFired(
                    task.id, null, app.getString(R.string.scheduled_task_run_now_failed),
                    ok = false, scheduledForMs = firedTriggerAtMs,
                )
            }
            return id
        }

        suspend fun executeAndRecord(sessionId: String) {
            val netReady = waitForNetwork(app, maxWaitMs = 30_000L)
            if (!netReady) AppLogger.warning(TAG, "task=${task.id}: network not validated after 30s Doze wake")
            currentCoroutineContext().ensureActive()
            if (!current()) return
            AppLogger.info(TAG, "dispatch task=${task.id} retry=$retryAttempt networkReady=$netReady")
            val result = dispatch(app, task, sessionId, preparation, requireEnabledFeed || firedTriggerAtMs != null) // nanoMuse: always await this particular run.
            currentCoroutineContext().ensureActive()
            if (!current() || preparation != null && !io.github.nanomuse.feed.FeedPreparationRunner.current(app, preparation)) return
            // nanoMuse: an interrupted turn may already have performed actions.
            val preview = result.responseText?.take(200)?.takeIf { it.isNotBlank() } ?: when (result.status) {
                "Blocked" -> app.getString(R.string.scheduled_task_run_now_failed)
                "Failed", "Cancelled", "Timeout" -> app.getString(R.string.nm_device_chat_interrupted)
                else -> "(no response)"
            }
            val ok = result.status == "Completed" && !result.timedOut
            AppLogger.info(TAG, "finished task=${task.id} status=${result.status}")
            // Never replay a timed-out turn. The underlying chat may still be finishing an action.
            if (result.status == "Error" && !result.timedOut && firedTriggerAtMs != null &&
                retryAttempt < MAX_DOZE_RETRIES && isTransientMorningFailure(preview, !netReady)
            ) {
                val delayMs = DOZE_RETRY_DELAYS_MS.getOrElse(retryAttempt) { 300_000L }
                ScheduledTaskManager(app).scheduleRetry(task.id, firedTriggerAtMs, retryAttempt + 1, delayMs)
            }
            ScheduledTaskManager(app).markFired(
                task.id, sessionId, preview, ok = ok, scheduledForMs = firedTriggerAtMs,
            )
            postCompletionNotification(app, task, sessionId, preview, ok, result.responseText)
        }

        val wakeLock = acquireWakeLock(app, task.id)
        if (fromAlarm) {
            SessionActivityTracker.alarmWork.handoff(
                scope = bgScope,
                start = SessionActivityTracker::refreshAlarmService,
                finish = {
                    releaseWakeLock(wakeLock)
                    SessionActivityTracker.refreshAlarmService()
                },
            ) {
                try {
                    resolve()?.let { executeAndRecord(it) }
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    AppLogger.error(TAG, "alarm task=${task.id} failed: ${e.javaClass.simpleName}")
                    if (current()) ScheduledTaskManager(app).markFired(
                        task.id, null, app.getString(R.string.scheduled_task_run_now_failed),
                        ok = false, scheduledForMs = firedTriggerAtMs,
                    )
                }
            }
            return null
        }

        // Manual callers still need the actual session ID before returning to their UI.
        var transferred = false
        try {
            if (preparation == null) AlarmWork.requestService({
                AgentForegroundService.startService(app, 1, app.getString(R.string.notif_one_task_running))
            }) { AppLogger.warning(TAG, "FGS start refused: ${it.javaClass.simpleName}") }
            val id = resolve() ?: return null
            if (waitForCompletion) executeAndRecord(id)
            else {
                bgScope.launch { executeAndRecord(id) }.invokeOnCompletion { releaseWakeLock(wakeLock) }
                transferred = true
            }
            return id
        } finally {
            if (!transferred) releaseWakeLock(wakeLock)
        }
    }

    /**
     * [T-android-scheduled-tasks-full] Branch on target mode, mirroring the iOS
     * App Intent set:
     *   NewSession / AppendToSession → HeadlessChatRunner.prompt (the prompt is
     *     sent as a fresh user turn; for append it lands in the existing
     *     session, for new it's the first turn of the freshly-created one).
     *   RerunMessage → HeadlessChatRunner.retry from the chosen message id (the
     *     message is replayed; task.prompt is ignored, matching iOS
     *     RetryRunIntent which has no prompt param).
     */
    private suspend fun dispatch(
        app: MinisApp,
        task: ScheduledTask,
        sessionId: String,
        preparation: io.github.nanomuse.feed.FeedPreparationRunner.Run?, // nanoMuse: a tool-free Feed request
        automatic: Boolean,
    ): HeadlessChatRunner.PromptResult = runCatching {
        if (preparation != null) return@runCatching io.github.nanomuse.feed.FeedPreparationRunner.prepare(app, preparation, task, automatic)
        val mode = task.targetMode
        if (mode is ScheduledTargetMode.RerunMessage) {
            HeadlessChatRunner.retry(
                context = app,
                sessionId = sessionId,
                messageId = mode.messageId,
                wait = true, // nanoMuse: execution already runs outside the alarm receiver.
                timeoutMs = RUN_TIMEOUT_MS,
            )
        } else {
            // nanoMuse: only a saved turn may attach its label to a chat row.
            HeadlessChatRunner.prompt(
                context = app,
                sessionId = sessionId,
                text = task.prompt,
                attachments = emptyList(),
                thinkingLevel = null,
                wait = true,
                timeoutMs = RUN_TIMEOUT_MS,
                routineLabel = task.label,
            )
        }
    }.getOrElse { t ->
        // nanoMuse: an unexpected exception is not evidence that dispatch failed before any action.
        if (t is CancellationException) throw t
        AppLogger.error(TAG, "task ${task.id} dispatch failed: ${t.javaClass.simpleName}")
        HeadlessChatRunner.PromptResult(
            status = if (preparation != null) "Error" else "Failed",
            responseText = app.getString(R.string.scheduled_task_run_now_failed),
            timedOut = false,
        )
    }

    private suspend fun resolveSessionId(app: MinisApp, task: ScheduledTask): String? {
        return when (val mode = task.targetMode) {
            is ScheduledTargetMode.AppendToSession -> {
                // Follow-up: the target session must still exist. If the user
                // deleted it, abort rather than silently spawning a new chat.
                if (app.chatRepository.getSession(mode.sessionId) == null) {
                    AppLogger.warning(TAG, "task ${task.id}: follow-up session ${mode.sessionId} gone — abort")
                    null
                } else {
                    mode.sessionId
                }
            }
            is ScheduledTargetMode.RerunMessage -> {
                if (app.chatRepository.getSession(mode.sessionId) == null) {
                    AppLogger.warning(TAG, "task ${task.id}: re-run session ${mode.sessionId} gone — abort")
                    null
                } else {
                    mode.sessionId
                }
            }
            ScheduledTargetMode.NewSession -> {
                // Resolution priority (mirrors the UI's normal-chat boot):
                //   1. task.modelBinding (user picked a group or specific entry
                //      on the task editor) → write it through verbatim so the
                //      new session lights up the same group/entry chip.
                //   2. legacy task.modelId (pre-binding, kept for backcompat) →
                //      pin to that entry, no binding.
                //   3. default primary group → write a group binding so the
                //      session boots through the user's default group.
                //   4. first visible entry → last-resort fallback.
                val explicitBinding = task.modelBinding
                val pinnedModelId = task.modelId
                val defaultGroupId =
                    if (explicitBinding == null && pinnedModelId == null) {
                        app.providerRepository.defaultPrimaryGroupId
                    } else null

                // Derive the seed modelId for the session row (must be valid
                // even before restoreFromBinding runs).
                val seedModelId: String = pinnedModelId
                    ?: run {
                        // Try to peek a member from whichever binding we'll
                        // write — explicit takes priority, then default group.
                        val groupIdForSeed: String? = explicitBinding
                            ?.let { parseGroupIdFromBinding(it) }
                            ?: defaultGroupId
                        val entryIdForSeed: String? = explicitBinding
                            ?.let { parseEntryIdFromBinding(it) }

                        // Entry binding → use that entry's model id.
                        entryIdForSeed
                            ?.let { eid -> app.providerRepository.config.value.modelEntries.firstOrNull { it.id == eid }?.model?.id }
                            ?: groupIdForSeed
                                ?.let { gid -> app.providerRepository.group(gid) }
                                // [T-android-group-resolve-skip-uncredentialed]
                                // Credential-aware filter — a scheduled run
                                // seeded with an uncredentialed member would
                                // fail unattended, with no user around to see
                                // the auth error.
                                ?.let { g -> app.providerRepository.availableMemberEntries(g).firstOrNull()?.model?.id }
                    }
                    ?: app.providerRepository.allVisibleEntries().firstOrNull()?.baseModel?.id
                    ?: run {
                        AppLogger.warning(TAG, "task ${task.id}: no provider — abort")
                        return null
                    }
                val title = task.label.ifBlank { "Scheduled task" }
                val memoryOn = com.openminis.app.data.MemoryGlobalPrefs.isGlobalEnabled(app)
                val session = app.chatRepository.createSession(
                    modelId = seedModelId,
                    title = title,
                    memoryEnabled = memoryOn,
                )
                app.chatRepository.dao.updateSource(session.id, "scheduled")

                // Write a model_binding when the task carried one OR when we
                // fell back to defaultPrimaryGroupId. Pinned modelId (no
                // binding) leaves modelBinding null so the chat layer treats
                // it as a hard-pinned entry, matching what the user picked.
                val bindingToWrite: String? = explicitBinding
                    ?: defaultGroupId?.let { """{"type":"group","groupId":"$it"}""" }
                if (bindingToWrite != null) {
                    app.chatRepository.updateSessionBinding(session.id, bindingToWrite, seedModelId)
                }
                session.id
            }
        }
    }

    // Mirrors ChatViewModel.restoreFromBinding's JSON shape. Robust against
    // malformed JSON — both parsers return null and the caller fall-backs.
    private fun parseGroupIdFromBinding(json: String): String? = runCatching {
        val o = org.json.JSONObject(json)
        if (o.optString("type") == "group") {
            o.optString("groupId").takeIf { it.isNotEmpty() }
        } else null
    }.getOrNull()

    private fun parseEntryIdFromBinding(json: String): String? = runCatching {
        val o = org.json.JSONObject(json)
        if (o.optString("type") == "entry") {
            o.optString("entryId").takeIf { it.isNotEmpty() }
        } else null
    }.getOrNull()

    private fun postCompletionNotification(
        context: Context,
        task: ScheduledTask,
        sessionId: String,
        preview: String,
        success: Boolean, // nanoMuse: keep failed tasks visible
        response: String?, // nanoMuse: match quiet results before preview truncation
    ) {
        // nanoMuse: protected goals, including those created in a protected conversation, stay out of notices.
        if (io.github.nanomuse.goals.GoalFlow.isProtectedSession(context, sessionId, task.goalId)) return
        // nanoMuse: the feed's routine tells of its posts itself (and opens the Feed, not a chat).
        if (io.github.nanomuse.feed.FeedFlow.notifyIfFeed(context, task, success, response)) return
        val deepLink = Uri.parse("minis://session/$sessionId")
        // nanoMuse: to MainActivity by name; the manifest no longer registers the `minis` scheme
        val openIntent: Intent = io.github.nanomuse.deeplink.OwnScheme.intent(context, deepLink, flags = 0)
        val notificationId = task.id.hashCode() and 0x7FFFFFFF
        val contentPi = PendingIntent.getActivity(
            context,
            notificationId,
            openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        // nanoMuse: the agent's own name, as on every other notification it sends.
        val title = "${io.github.nanomuse.identity.NanoMuseIdentity.name(context)}: ${task.label.ifBlank { "Scheduled task" }}"
        val notification = NotificationCompat.Builder(context, ScheduledTaskManager.CHANNEL_ID)
            .setSmallIcon(R.drawable.ic_stat_nanomuse) // nanoMuse: flat status-bar mark
            .setLargeIcon(io.github.nanomuse.identity.NanoMuseIdentity.face(context)) // nanoMuse: the agent is the sender
            .setContentTitle(title)
            .setContentText(preview)
            .setStyle(NotificationCompat.BigTextStyle().bigText(preview))
            .setContentIntent(contentPi)
            .setAutoCancel(true)
            .setPriority(NotificationCompat.PRIORITY_DEFAULT)
            .build()
        try {
            val nm = context.getSystemService(Context.NOTIFICATION_SERVICE)
                as android.app.NotificationManager
            nm.notify(notificationId, notification)
        } catch (e: SecurityException) {
            AppLogger.warning(TAG, "POST_NOTIFICATIONS denied — completion notice suppressed")
        }
    }

    private fun acquireWakeLock(app: Context, taskId: String): PowerManager.WakeLock? = runCatching {
        val pm = app.getSystemService(Context.POWER_SERVICE) as? PowerManager ?: return null
        pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "nanomuse:scheduled-$taskId").apply {
            setReferenceCounted(false)
            acquire(RUN_TIMEOUT_MS + 60_000L)
        }
    }.getOrNull()

    private fun releaseWakeLock(wl: PowerManager.WakeLock?) {
        runCatching { if (wl?.isHeld == true) wl.release() }
    }

    private fun isTransientMorningFailure(preview: String, offline: Boolean): Boolean {
        if (offline) return true
        val lower = preview.lowercase()
        return listOf(
            "network", "timeout", "timed out", "unable to resolve", "unknownhost",
            "connect", "socket", "eof", "502", "503", "504", "429", "no response", "任务失败",
        ).any { it in lower }
    }

    /** Wait up to [maxWaitMs] for validated internet connectivity after an overnight Doze wake. */
    private suspend fun waitForNetwork(app: Context, maxWaitMs: Long): Boolean {
        val cm = app.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return true
        fun hasInternet(): Boolean {
            val active = cm.activeNetwork ?: return false
            val caps = cm.getNetworkCapabilities(active) ?: return false
            return caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) &&
                caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
        }
        // nanoMuse: Android can validate the network while registration is still returning.
        return AlarmWork.awaitNetwork(maxWaitMs, ::hasInternet) { ready ->
            val callback = object : ConnectivityManager.NetworkCallback() {
                override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
                    if (caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) &&
                        caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
                    ) ready()
                }
            }
            cm.registerDefaultNetworkCallback(callback)
            fun detach() { runCatching { cm.unregisterNetworkCallback(callback) } }
            ::detach
        }
    }
}
