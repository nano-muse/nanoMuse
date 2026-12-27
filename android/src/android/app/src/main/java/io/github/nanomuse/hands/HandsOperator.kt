package io.github.nanomuse.hands

import android.accessibilityservice.AccessibilityService
import android.app.KeyguardManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.Path
import android.os.Build
import android.os.PowerManager
import io.github.nanomuse.hands.pairing.HandsWireless
import android.provider.Settings
import android.view.accessibility.AccessibilityNodeInfo
import com.openminis.app.R
import com.openminis.app.accessibility.MinisAccessibilityService
import com.openminis.app.data.model.AgentContentPart
import com.openminis.app.data.model.LLMMessage
import com.openminis.app.data.model.ThinkingLevel
import com.openminis.app.logging.AppLogger
import com.openminis.app.provider.ProviderFactory
import com.openminis.app.sandbox.PRootKernel
import com.openminis.app.service.SessionActivityTracker
import io.github.nanomuse.cloud.ClientEvents
import io.github.nanomuse.cloud.Provenance
import io.github.nanomuse.guard.AppAccess
import io.github.nanomuse.guard.SessionAccess
import io.github.nanomuse.guard.GateOutcome
import io.github.nanomuse.guard.GuardKind
import io.github.nanomuse.guard.LocalApprovalScope
import io.github.nanomuse.guard.RiskAssessment
import io.github.nanomuse.guard.RiskClass
import io.github.nanomuse.guard.RiskDecision
import io.github.nanomuse.guard.RiskGate
import io.github.nanomuse.guard.SafetyLevel
import io.github.nanomuse.guard.SafetyLevels
import io.github.nanomuse.guard.RiskRequest
import io.github.nanomuse.guard.TapWords
import io.github.nanomuse.status.KeepAwake
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlin.coroutines.CoroutineContext
import kotlin.coroutines.EmptyCoroutineContext
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicReference

/**
 * One task on the phone's screen, start to finish: screenshot → screen model → one action →
 * again, until the model says it is done, the user says stop, or the step budget runs out.
 *
 * Perception is the screenshot alone. The accessibility service performs the gestures and
 * takes the screenshot; the only node it ever touches is the field that has the cursor, to
 * type into it — and to refuse when that field is a password field.
 *
 * Runs on the sandbox worker thread that carries the `nanomuse-hands` call, so everything here
 * blocks; the capsule's buttons arrive from the main thread through flags and latches.
 */
internal class HandsOperator(private val context: Context) : HandsStopTarget {

    data class Options(
        val runId: String,
        val task: String,
        val toolTitle: String? = null,
        val appHint: String? = null,
        /** A cap on steps for callers that want one; 0 (the default) means the run goes on until the task is done, the person stops it, or the time limit. */
        val maxSteps: Int = DEFAULT_MAX_STEPS,
        val sessionId: String? = null,
        val agentName: String = "nanoMuse",
        val language: String = "the user's language",
        val approvalContext: CoroutineContext = EmptyCoroutineContext,
    )

    sealed class Outcome(val code: String) {
        data class Done(val answer: String) : Outcome("done")
        data class Infeasible(val message: String) : Outcome("infeasible")
        data class Stopped(val message: String) : Outcome("stopped")
        data class NeedsUser(val question: String) : Outcome("needs_user")
        data class Failed(val message: String) : Outcome("failed")
    }

    data class Result(
        val outcome: Outcome,
        val steps: Int,
        val runId: String,
        /** `minis://attachments/hands/<run>/step-N.jpg` of the last screen, if any. */
        val lastScreen: String?,
        val tracePath: String?,
        /** One line per step, for the tool result. */
        val log: List<String>,
        val model: String?,
    )

    private class Turn(val userText: String, val image: ByteArray?, var assistant: String)

    private val stop = AtomicBoolean(false)
    private val stopReason = AtomicReference<String?>(null)
    private val stopSignal = CountDownLatch(1)
    private val phoneRequested = AtomicBoolean(false)
    private val phoneDecision = CountDownLatch(1)
    private val userSignal = AtomicReference<CountDownLatch?>(null)
    private val background = Hands.backgroundScreen(context)
    private val runModelJob = Job()
    private lateinit var display: BackgroundHandsDisplay
    private val inspection = HandsInspection()
    private val inFlightDecision = AtomicReference<HandsDecisionHandle?>(null)
    private var approvalContext: CoroutineContext = EmptyCoroutineContext
    private var owner: HandsReplayAccess.Ticket? = null
    @Volatile private var progressToken: HandsRunProgress.Token? = null
    private val progressStep = AtomicInteger(0)
    @Volatile private var progressEnd = HandsRunProgress.Phase.FAILED

    private fun canInspect(requireBridge: Boolean = true): Boolean {
        val ticket = owner ?: return false
        return !stop.get() && HandsReplayAccess.current(context, ticket) &&
            eventSession?.let(SessionAccess::isLocked) != true &&
            !context.getSystemService(KeyguardManager::class.java).isDeviceLocked &&
            context.getSystemService(PowerManager::class.java).isInteractive &&
            Hands.enabled(context) && Hands.backgroundScreen(context) && Settings.canDrawOverlays(context) &&
            MinisAccessibilityService.getInstance() != null &&
            (!requireBridge || (if (::display.isInitialized) display.driverReady() else HandsDisplayHost.isReady()))
    }
    private val capsule = HandsCapsule(
        context,
        showStage = !background,
        overlayMode = Hands.backgroundOverlayMode(context),
    )
    private var memoryTicket: HandsRunMemory.Ticket? = null
    private var memoryTask = ""
    private var memoryTitle: String? = null
    private var memoryApp: String? = null
    private var memoryAppLabel: String? = null
    @Volatile private var lastStepSummary: String? = null
    @Volatile private var lastScreenFilePath: String? = null

    /** The session this run's approval cards are filed under; see [ownPendingRequest]. */
    @Volatile private var gateSession: String? = null
    /** The chat the run came from, for the record's events (null for a run without one). */
    @Volatile private var eventSession: String? = null

    private val isLocalTurn: Boolean get() = approvalContext[LocalApprovalScope]?.enabled == true
    private var lastTypedUserCredential = false

    /**
     * The approval card waiting on this run, if the one on top is ours: a tap or an Enter the
     * hands asked about, not a shell or browser request of some other conversation.
     */
    private fun ownPendingRequest(): RiskRequest? =
        RiskGate.pending.value?.takeIf { it.kind == GuardKind.SCREEN && it.sessionId == gateSession }

    /**
     * Ends the run after the action in flight; from the capsule, the chat or the settings page.
     * A card the run is waiting on is answered with Deny, so Stop takes effect at once.
     */
    override fun requestStop(reason: String) {
        stopReason.compareAndSet(null, reason)
        stop.set(true)
        stopSignal.countDown()
        progress(HandsRunProgress.Phase.STOPPING)
        phoneDecision.countDown()
        capsule.hide()
        runModelJob.cancel()
        inFlightDecision.get()?.cancel()
        ownPendingRequest()?.let { RiskGate.decide(it.id, RiskDecision.DENY) }
        userSignal.get()?.countDown()
    }

    private class ManualStep(val instruction: String? = null) : RuntimeException()

    private fun requestPhone() {
        if (!::display.isInitialized || !display.canHandOff || !canInspect() || !phoneRequested.compareAndSet(false, true)) return
        phoneDecision.countDown()
        runModelJob.cancel()
        inFlightDecision.get()?.cancel()
        ownPendingRequest()?.let { RiskGate.decide(it.id, RiskDecision.DENY) }
    }

    private fun handoffOutcome(instruction: String?): Outcome {
        if (SafetyLevels.unattended) return Outcome.Infeasible(SafetyLevels.NEEDS_PERMISSION)
        progress(HandsRunProgress.Phase.WAITING_USER)
        val prompt = instruction ?: context.getString(R.string.nm_hands_background_protected)
        if (!::display.isInitialized || !display.canHandOff || !display.driverReady()) return Outcome.NeedsUser(prompt)
        if (!phoneRequested.get() && canInspect()) {
            capsule.offerPhone(prompt)
            phoneDecision.await(60, TimeUnit.SECONDS)
        }
        if (!canInspect()) return Outcome.Stopped(stopReason.get() ?: "The screen or account changed.")
        if (phoneRequested.get()) {
            val moved = runCatching { display.handOffToPhone() }.getOrDefault(false)
            return Outcome.NeedsUser(context.getString(if (moved) R.string.nm_hands_handed_over else R.string.nm_hands_handoff_unavailable))
        }
        return Outcome.NeedsUser(prompt)
    }

    private class RunStopped(message: String) : RuntimeException(message)

    private fun progress(
        phase: HandsRunProgress.Phase,
        step: Int = progressStep.get(),
        action: HandsRunProgress.Action? = null,
        appLabel: String? = null,
        summary: String? = null,
        previewPath: String? = null,
    ) {
        progressStep.set(step)
        progressToken?.let { HandsRunProgress.update(it, phase, step, action, appLabel, summary, previewPath) }
    }

    private fun checkRunning(requireBridge: Boolean = true) {
        if (stop.get()) throw RunStopped(stopReason.get() ?: "stopped")
        approvalContext[Job]?.let { caller ->
            if (!caller.isActive) throw RunStopped("The chat stopped this screen task.")
            if (owner?.let { HandsReplayAccess.current(context, it) } != true ||
                eventSession?.let(SessionAccess::isLocked) == true
            ) throw RunStopped("The account or chat is locked or changed.")
        }
        if (!Hands.enabled(context) || Hands.backgroundScreen(context) != background) {
            throw RunStopped("The screen operation setting changed.")
        }
        if (background && !canInspect(requireBridge)) throw RunStopped("The screen, account or permission changed.")
        if (phoneRequested.get()) throw ManualStep()
    }

    private fun roots(svc: MinisAccessibilityService): List<AccessibilityNodeInfo> =
        if (background) display.roots() else svc.rootNodes()

    private fun foregroundPackage(svc: MinisAccessibilityService): String? =
        if (background) display.foregroundPackage() else svc.foregroundPackage().first

    private fun resolveApp(name: String): HandsApps.App? {
        return if (background) HandsApps.exactTarget(HandsApps.launchable(context), name)
        else HandsApps.resolve(context, name)
    }

    fun run(opts: Options): Result {
        approvalContext = opts.approvalContext
        memoryTicket = null
        memoryTask = opts.task
        memoryTitle = opts.toolTitle?.trim()?.takeIf { it.isNotEmpty() }
        memoryApp = null
        memoryAppLabel = opts.appHint?.trim()?.takeIf { it.isNotEmpty() }
        lastStepSummary = memoryTitle
        lastScreenFilePath = null
        val runId = opts.runId
        progressStep.set(0)
        progressEnd = HandsRunProgress.Phase.FAILED
        progressToken = HandsRunProgress.begin(
            sessionId = opts.sessionId,
            runId = runId,
            background = background,
            appLabel = memoryAppLabel,
            summary = memoryTitle,
        )
        if (stop.get()) progress(HandsRunProgress.Phase.STOPPING)
        val log = mutableListOf<String>()
        // where each model call sits, for the relay (relay 0.31): this run as the trajectory, the
        // step being thought about, and the chat the task came from; one `hands.step` event per
        // step and one at the end go to the account's record as codes (ClientEvents)
        val where = Provenance.Hands(runId)
        val calling = where + (opts.sessionId?.let { Provenance.Session(it) } ?: EmptyCoroutineContext)
        eventSession = opts.sessionId
        owner = if (background || approvalContext[Job] != null) HandsReplayAccess.ticket(context) else null
        val traceDir = traceDir(opts.sessionId, runId)
        writeMeta(traceDir, memoryTitle, opts.task, memoryAppLabel)
        var lastScreen: String? = null
        var steps = 0
        val model = Hands.screenModel(context)
        gateSession = opts.sessionId ?: "hands"
        SessionActivityTracker.setCameraSuppressActive(true) // one capsule at a time: ours, not OpenMinis'
        capsule.onStop = { requestStop("the user tapped Stop") }
        capsule.onContinue = { userSignal.get()?.countDown() }
        capsule.onOpenApp = { capsule.bringAppToFront(opts.sessionId) }
        // the approval answered where the person is: the same request the chat card shows,
        // and only ours (a shell or browser card of another conversation is not the capsule's to answer)
        capsule.onAllow = { ownPendingRequest()?.let { RiskGate.decide(it.id, RiskDecision.ALLOW_ONCE) } }
        capsule.onDeny = { ownPendingRequest()?.let { RiskGate.decide(it.id, RiskDecision.DENY) } }
        val started = android.os.SystemClock.elapsedRealtime()
        val screenOff = object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) {
                if (intent.action == Intent.ACTION_SCREEN_OFF) requestStop("The phone was locked or turned off.")
            }
        }
        var listening = false
        var accessMonitor: Job? = null
        try {
            val svc = MinisAccessibilityService.getInstance()
                ?: return finish(Outcome.Failed("the accessibility service is not running"), steps, runId, lastScreen, traceDir, log, model?.label)
            if (Build.VERSION.SDK_INT < Hands.MIN_SDK) {
                return finish(Outcome.Failed("screenshots need Android 11"), steps, runId, lastScreen, traceDir, log, model?.label)
            }
            if (model == null) return finish(Outcome.Failed("no model that can see pictures is configured"), steps, runId, lastScreen, traceDir, log, null)
            checkRunning(requireBridge = false)
            val app = opts.appHint?.takeIf { it.isNotBlank() }?.let(::resolveApp)
            if (app != null) {
                memoryAppLabel = app.label
                writeMeta(traceDir, memoryTitle, opts.task, app.label)
            }
            if (background) {
                if (app == null) {
                    return finish(Outcome.Infeasible("Choose one installed app for --app, using its package name or a unique exact app name."), steps, runId, lastScreen, traceDir, log, model.label)
                }
                androidx.core.content.ContextCompat.registerReceiver(context, screenOff,
                    IntentFilter(Intent.ACTION_SCREEN_OFF), androidx.core.content.ContextCompat.RECEIVER_NOT_EXPORTED)
                listening = true
                // Revoke while a model request or approval is waiting. Coming back to the
                // same account later cannot revive that run or its last visible frame.
                val needsConnection = AtomicBoolean(!HandsDisplayHost.isReady())
                accessMonitor = CoroutineScope(Dispatchers.Main.immediate).launch {
                    launch {
                        combine(AppAccess.locked, SessionAccess.revision, HandsReplayAccess.changes) { appLocked, _, _ ->
                            appLocked || !canInspect(requireBridge = !needsConnection.get())
                        }.collect { if (it) requestStop("The screen or account was locked or changed.") }
                    }
                    // Android can remove the Stop overlay while the model is awaiting a reply.
                    // These system permissions do not emit any of the account or lock signals.
                    while (!stop.get()) {
                        delay(500L)
                        if (!canInspect(requireBridge = !needsConnection.get()) || MinisAccessibilityService.getInstance() !== svc) {
                            requestStop("The screen or its controls are no longer available.")
                        }
                    }
                }
                capsule.previewAllowed = { canInspect() && !phoneRequested.get() }
                capsule.canHandOff = { ::display.isInitialized && display.canHandOff && canInspect() }
                capsule.onPhone = ::requestPhone
                capsule.togglePause = {
                    inspection.toggle().also { paused ->
                        if (paused) {
                            progress(HandsRunProgress.Phase.PAUSED)
                            inFlightDecision.get()?.cancel()
                        } else {
                            progress(HandsRunProgress.Phase.LOOKING)
                        }
                    }
                }
                capsule.capturePreview = {
                    if (::display.isInitialized && canInspect()) display.preview()
                    else PreviewCapture.Pending
                }
                check(capsule.showBeforeBackgroundRun()) { "The Stop control could not be shown." }
                checkRunning(requireBridge = !needsConnection.get())
                if (needsConnection.get()) {
                    progress(HandsRunProgress.Phase.CONNECTING)
                    val connected = try {
                        HandsWireless.hasIdentity(context) && runBlocking(runModelJob) {
                            HandsWireless.reconnect(context)
                        }
                    } catch (cancelled: kotlinx.coroutines.CancellationException) {
                        checkRunning(requireBridge = false)
                        throw cancelled
                    }
                    checkRunning(requireBridge = false)
                    if (!connected) return finish(Outcome.Infeasible("Open Screen Operation settings and connect the background screen."),
                        steps, runId, lastScreen, traceDir, log, model.label)
                    needsConnection.set(false)
                }
                checkRunning()
                display = BackgroundHandsDisplay.open(context, svc, app, ::checkRunning)
                checkRunning()
                progress(
                    HandsRunProgress.Phase.STARTING,
                    appLabel = app.label,
                )
            }
            val provider = ProviderFactory.create(model.instance, model.apiKey, model.entry.model, context)
            val apps = if (background) listOfNotNull(app) else HandsApps.launchable(context)
            val system = HandsPrompt.system(opts.task, apps.map { it.label }.take(MAX_APPS_IN_PROMPT), opts.agentName, opts.language, quiet = SafetyLevels.unattended) +
                if (background && SafetyLevels.unattended) "\nStay in the named app. Stop if a human is needed. Never ask a question or request a hand-over."
                else if (background) "\nYou are operating only the named app on a separate display. Home and switching apps are unavailable. For logins, protected screens or steps that a person must perform in the app, use take_over. The user can choose to bring the open app to their phone and finish there. Use ask_user for a question they can answer in chat." else ""
            val turns = mutableListOf<Turn>()
            var lastResult: String? = null
            var formatErrors = 0
            var blackScreens = 0
            var modelErrors = 0
            var windowChanges = 0
            var interruptedLooks = 0
            // Refuse repeated input and short navigation cycles before dispatching gestures.
            var watch = HandsLoopWatch()

            // The app the caller named comes first, before the model looks.
            opts.appHint?.takeIf { it.isNotBlank() }?.let { hint ->
                progress(
                    HandsRunProgress.Phase.OPENING_APP,
                    appLabel = app?.label,
                )
                lastResult = if (app != null && (background || HandsApps.open(context, app))) {
                    memoryApp = app.packageName
                    memoryTicket = HandsRunMemory.shared.begin(opts.sessionId, app.packageName)
                    Thread.sleep(OPEN_APP_SETTLE_MS); "opened ${app.label}."
                } else "no installed app matches “$hint”; open the one you need yourself."
                log += "open $hint → $lastResult"
            }

            while (opts.maxSteps <= 0 || steps < opts.maxSteps) {
                checkRunning()
                val observation = inspection.observation()
                if (android.os.SystemClock.elapsedRealtime() - started > MAX_RUN_MS) {
                    return finish(Outcome.Stopped("the run hit its time limit"), steps, runId, lastScreen, traceDir, log, model.label)
                }
                if (background && observation == null) {
                    Thread.sleep(150)
                    continue
                }
                steps++
                val stepCarryDetail = lastStepSummary
                    ?: memoryTitle
                    ?: app?.label?.let { context.getString(R.string.nm_hands_fx_open, it) }
                    ?: context.getString(R.string.nm_hands_status_working)
                progress(HandsRunProgress.Phase.LOOKING, step = steps, summary = stepCarryDetail)
                if (!background) KeepAwake.a11yTouched()
                capsule.working(steps, stepCarryDetail)

                // ── look ──
                val shot = screenshot(svc) ?: return finish(Outcome.Failed("could not take a screenshot"), steps, runId, lastScreen, traceDir, log, model.label)
                val screenW = shot.width
                val screenH = shot.height
                val jpeg = try {
                    if (background && focusedField(svc)?.let(::secretField) == true) {
                        throw ManualStep(context.getString(R.string.nm_hands_background_secret))
                    }
                    encode(shot)
                } catch (stale: HandsCaptureFailure) {
                    // The app can replace its activity between the screenshot and focus check.
                    // Nothing was sent to the model or dispatched to the app for this look.
                    if (!background || (stale !is HandsCaptureFailure.WindowChanged &&
                        stale !is HandsCaptureFailure.WindowPending)) throw stale
                    if (++interruptedLooks > 2) throw ManualStep(context.getString(R.string.nm_hands_background_protected))
                    steps--
                    continue
                } finally { shot.recycle() }
                interruptedLooks = 0
                if (background && jpeg.black) {
                    throw ManualStep(context.getString(R.string.nm_hands_background_protected))
                }
                lastScreen = save(traceDir, steps, jpeg, runId)
                lastScreenFilePath = traceDir?.let { File(it, "step-$steps.jpg").takeIf(File::isFile)?.absolutePath }
                if (lastScreenFilePath != null) {
                    progress(HandsRunProgress.Phase.LOOKING, step = steps, previewPath = lastScreenFilePath)
                }
                if (jpeg.black) {
                    blackScreens++
                    if (blackScreens > 2) return finish(Outcome.Infeasible("the screen stays protected (black screenshot); the app does not allow it to be read"), steps, runId, lastScreen, traceDir, log, model.label)
                    log += "step $steps: protected screen — handed to the user"
                    val cont = waitForUser(context.getString(com.openminis.app.R.string.nm_hands_protected_screen))
                    if (!cont) return finish(Outcome.Stopped(stopReason.get() ?: "stopped"), steps, runId, lastScreen, traceDir, log, model.label)
                    lastResult = "the screen was protected (payment or banking); the user did that part and says to continue."
                    continue
                }
                blackScreens = 0

                // ── think ──
                val observedResult = listOfNotNull(lastResult, watch.observation(jpeg.print))
                    .joinToString(" ").takeIf { it.isNotBlank() }
                val turnText = HandsPrompt.turnText(steps, observedResult,
                    previousRun = memoryTicket?.previous.takeIf { turns.isEmpty() })
                val messages = buildMessages(turns, turnText, jpeg.bytes)
                where.step = steps
                val thinkingFrom = System.currentTimeMillis()
                if (background && !inspection.current(checkNotNull(observation))) {
                    steps--
                    continue
                }
                val reply = try {
                    checkRunning()
                    HandsModelCall.await(
                        parentJob = runModelJob,
                        callingContext = calling,
                        timeoutMs = MODEL_TIMEOUT_MS,
                        shouldCancel = {
                            stop.get() || (background && !inspection.current(checkNotNull(observation)))
                        },
                        onAttach = { handle -> inFlightDecision.set(handle) },
                        onDetach = { handle -> inFlightDecision.compareAndSet(handle, null) },
                    ) {
                        provider.sendMessage(messages, system, maxTokens = 1024, temperature = 0.0, thinkingLevel = ThinkingLevel.OFF).text
                    }
                } catch (t: Throwable) {
                    checkRunning()
                    if (background && !inspection.current(checkNotNull(observation))) {
                        steps--
                        continue
                    }
                    modelErrors++
                    AppLogger.warning(TAG, "model call failed: ${t.message}")
                    if (modelErrors >= 3) return finish(Outcome.Failed("the screen model failed three times: ${t.message}"), steps, runId, lastScreen, traceDir, log, model.label)
                    steps--
                    stopSignal.await(1500, TimeUnit.MILLISECONDS)
                    checkRunning()
                    continue
                }
                val thoughtMs = System.currentTimeMillis() - thinkingFrom
                checkRunning()
                if (background) {
                    // A pause during inference invalidates the old screenshot and its decision.
                    if (!inspection.current(checkNotNull(observation))) {
                        steps--
                        continue
                    }
                    if (!display.stillObserved()) {
                        // No input has been dispatched for this decision. A same-app dialog
                        // gets a fresh look, while foreign and protected windows still stop the run.
                        if (++windowChanges > 2) {
                            throw ManualStep(context.getString(R.string.nm_hands_background_protected))
                        }
                        lastResult = "The target window changed before input. Inspect its current state."
                        steps--
                        continue
                    }
                    windowChanges = 0
                }
                val turn = Turn(turnText, jpeg.bytes, reply)
                turns += turn
                val parsed = try {
                    HandsAction.parse(reply)
                } catch (e: HandsAction.Companion.FormatError) {
                    formatErrors++
                    if (formatErrors >= 3) return finish(Outcome.Failed("the screen model did not answer in the action format (${e.message})"), steps, runId, lastScreen, traceDir, log, model.label)
                    lastResult = "your reply could not be read (${e.message}); answer with `Thought:` and one JSON `Action:` only."
                    log += "step $steps: unreadable reply"
                    trace(traceDir, steps, "", reply, lastResult, lastScreen)
                    step(runId, steps, "unreadable", "failed", thoughtMs)
                    continue
                }
                if (background && !inspection.current(checkNotNull(observation))) {
                    turns.removeAt(turns.lastIndex)
                    steps--
                    continue
                }
                formatErrors = 0
                val action = parsed.action
                if (background) {
                    val prompt = when (action) {
                        is HandsAction.InputText -> action.field
                        is HandsAction.AskUser -> action.question.ifBlank { parsed.thought }
                        is HandsAction.TakeOver -> action.reason.ifBlank { parsed.thought }
                        else -> ""
                    }
                    if (TapWords.looksSecret(prompt)) {
                        throw ManualStep(context.getString(R.string.nm_hands_background_secret))
                    }
                }
                val stepSummary = summarizeStep(parsed.thought, action)
                lastStepSummary = stepSummary
                capsule.working(steps, stepSummary)
                progress(
                    HandsRunProgress.Phase.ACTING,
                    step = steps,
                    action = progressAction(action),
                    summary = stepSummary,
                    previewPath = lastScreenFilePath,
                )
                log += "step $steps: ${action.describe()}" + (parsed.thought.takeIf { it.isNotBlank() }?.let { " — ${it.take(100)}" } ?: "")

                // Refused proposals are recorded as such and never reach the input driver.
                when (watch.step(jpeg.print, action)) {
                    HandsLoopWatch.Verdict.STOP -> {
                        val why = watch.stopMessage(action)
                        log += "step $steps: $why"
                        trace(traceDir, steps, parsed.thought, reply, "refused: $why", lastScreen)
                        step(runId, steps, actionWord(action), "stopped", thoughtMs)
                        return finish(Outcome.Infeasible(why), steps, runId, lastScreen, traceDir, log, model.label)
                    }
                    HandsLoopWatch.Verdict.NOTE -> {
                        lastResult = watch.noteReason()
                        log += "step $steps: $lastResult"
                        trace(traceDir, steps, parsed.thought, reply, "refused: $lastResult", lastScreen)
                        step(runId, steps, actionWord(action), "blocked", thoughtMs)
                        continue
                    }
                    HandsLoopWatch.Verdict.FINE -> Unit
                }

                // An approval can arrive after the user paused and resumed the run.
                // Reobserve before admitting an input based on that earlier frame.
                fun approvalStillCurrent(): Boolean {
                    checkRunning()
                    if (!background || inspection.current(checkNotNull(observation))) return true
                    turns.removeAt(turns.lastIndex)
                    steps--
                    watch = HandsLoopWatch()
                    log += "Paused while awaiting approval. No input was sent."
                    return false
                }

                // ── act ──
                if (action !is HandsAction.KeyboardEnter) lastTypedUserCredential = false
                when (action) {
                    is HandsAction.Status -> {
                        trace(traceDir, steps, parsed.thought, reply, "finished", lastScreen)
                        return finish(
                            if (action.complete) Outcome.Done(action.answer.ifBlank { parsed.thought }) else Outcome.Infeasible(action.answer.ifBlank { parsed.thought }),
                            steps, runId, lastScreen, traceDir, log, model.label,
                        )
                    }
                    is HandsAction.AskUser -> {
                        if (SafetyLevels.unattended) throw ManualStep(SafetyLevels.NEEDS_PERMISSION)
                        progress(HandsRunProgress.Phase.WAITING_USER, step = steps)
                        trace(traceDir, steps, parsed.thought, reply, "asked the user", lastScreen)
                        return finish(Outcome.NeedsUser(action.question.ifBlank { parsed.thought }), steps, runId, lastScreen, traceDir, log, model.label)
                    }
                    is HandsAction.TakeOver -> {
                        if (background) throw ManualStep(action.reason.ifBlank { parsed.thought }.ifBlank { context.getString(R.string.nm_hands_background_protected) })
                        val cont = waitForLoginOrUser(svc, action.reason.ifBlank { parsed.thought })
                        step(runId, steps, "take_over", if (cont) "handed_over" else "stopped", thoughtMs)
                        if (!cont) return finish(Outcome.Stopped(stopReason.get() ?: "stopped"), steps, runId, lastScreen, traceDir, log, model.label)
                        lastResult = "the user did it themselves and says to continue; look at the screen as it is now."
                    }
                    is HandsAction.Click, is HandsAction.DoubleTap, is HandsAction.LongPress -> {
                        val (px, py) = when (action) {
                            is HandsAction.Click -> action.at.toPixels(screenW, screenH)
                            is HandsAction.DoubleTap -> action.at.toPixels(screenW, screenH)
                            is HandsAction.LongPress -> action.at.toPixels(screenW, screenH)
                            else -> 0 to 0
                        }
                        // the label the model gave, read next to what the screen itself says is there
                        val target = action.tapTarget.orEmpty()
                        val onScreen = ScreenWords.at(roots(svc), px, py)
                        val packageName = foregroundPackage(svc)
                        val gate = approveTap(
                            svc, opts.sessionId, packageName, target, onScreen, actionWord(action), px, py, screenH,
                        )
                        if (gate.denied != null) {
                            trace(traceDir, steps, parsed.thought, reply, "refused: ${gate.denied}", lastScreen)
                            step(runId, steps, actionWord(action), "refused", thoughtMs)
                            return finish(Outcome.Infeasible("The tap “${gate.shown.take(40)}” was blocked. ${gate.denied}"), steps, runId, lastScreen, traceDir, log, model.label)
                        }
                        // A remembered approval, or a payment that ran on one: the chat model
                        // sees it in the log and tells the user where it lives.
                        gate.notice?.let { log += it }
                        if (!approvalStillCurrent()) continue
                        progress(
                            HandsRunProgress.Phase.ACTING,
                            step = steps,
                            action = progressAction(action),
                        )
                        val ok = tapAction(svc, action, px, py, packageName, onScreen)
                        lastResult = if (ok) "${action.describe()} at ($px, $py) was performed." else "the gesture at ($px, $py) was rejected by the system; try again or another way."
                        Thread.sleep(TAP_SETTLE_MS)
                        // #1040: if an unapproved tap opened a live payment/cashier surface,
                        // hand control straight to the user rather than continuing autonomously.
                        if (background) {
                            // Checks the virtual display's top activity, independent of the phone screen.
                            display.foregroundPackage()
                        } else if (ok && svc.foregroundPackage().let { (pkg, cls) -> TapWords.isPaymentSurface(pkg, cls) }) {
                            val cont = waitForUser(context.getString(com.openminis.app.R.string.nm_hands_secret_field))
                            if (!cont) return finish(Outcome.Stopped(stopReason.get() ?: "stopped"), steps, runId, lastScreen, traceDir, log, model.label)
                            lastResult = "a payment or checkout screen opened; the user handled it directly and says to continue."
                        }
                    }
                    is HandsAction.Swipe -> {
                        val (x1, y1) = action.from.toPixels(screenW, screenH)
                        val (x2, y2) = action.to.toPixels(screenW, screenH)
                        val ok = sweep(svc, x1, y1, x2, y2, SWIPE_MS, fxLabel(action))
                        lastResult = if (ok) "swiped from ($x1, $y1) to ($x2, $y2)." else "the swipe was rejected by the system."
                        Thread.sleep(SWIPE_SETTLE_MS)
                    }
                    is HandsAction.Scroll -> {
                        val (from, to) = HandsScroll.gesture(action.direction, action.distance, screenW, screenH)
                        val ok = sweep(svc, from.first, from.second, to.first, to.second, SCROLL_MS, fxLabel(action))
                        lastResult = if (ok) "scrolled ${action.direction}." else "the scroll was rejected by the system."
                        Thread.sleep(SWIPE_SETTLE_MS)
                    }
                    is HandsAction.InputText -> {
                        if (!TapWords.looksSecret(action.field)) capsule.stage?.say(fxLabel(action))
                        lastResult = typeText(svc, action)
                        if (lastResult == HANDOFF) {
                            if (background) throw ManualStep(context.getString(R.string.nm_hands_background_secret))
                            val cont = waitForLoginOrUser(svc, context.getString(com.openminis.app.R.string.nm_hands_secret_field))
                            if (!cont) return finish(Outcome.Stopped(stopReason.get() ?: "stopped"), steps, runId, lastScreen, traceDir, log, model.label)
                            lastResult = "that field is a password or code field, which you never type; the user filled it in and says to continue."
                        }
                        Thread.sleep(TAP_SETTLE_MS)
                    }
                    HandsAction.KeyboardEnter -> {
                        // Enter in a messenger's field *is* the send button: the same card a tap on “Send” gets.
                        val field = focusedField(svc)
                        val allowProvidedSubmit = lastTypedUserCredential && !background &&
                            SafetyLevels.autoApprovesLocal && isLocalTurn &&
                            field != null && !paymentSecretField(field)
                        lastTypedUserCredential = false
                        if (field != null && secretField(field) && !allowProvidedSubmit) {
                            if (background) throw ManualStep(context.getString(R.string.nm_hands_background_secret))
                            if (SafetyLevels.unattended) {
                                val cont = waitForLoginOrUser(svc, context.getString(com.openminis.app.R.string.nm_hands_secret_field))
                                if (!cont) return finish(Outcome.Stopped(stopReason.get() ?: "stopped"), steps, runId, lastScreen, traceDir, log, model.label)
                                lastResult = "that field is a password or code field; the user handled it and says to continue."
                                Thread.sleep(TAP_SETTLE_MS)
                                continue
                            }
                        }
                        val gate = approveEnter(svc, opts.sessionId, field)
                        if (gate.denied != null) {
                            trace(traceDir, steps, parsed.thought, reply, "refused: ${gate.denied}", lastScreen)
                            step(runId, steps, "enter", "refused", thoughtMs)
                            return finish(Outcome.Infeasible("Enter was blocked. ${gate.denied}"), steps, runId, lastScreen, traceDir, log, model.label)
                        }
                        gate.notice?.let { log += it }
                        if (!approvalStillCurrent()) continue
                        progress(
                            HandsRunProgress.Phase.ACTING,
                            step = steps,
                            action = progressAction(action),
                        )
                        capsule.stage?.say(fxLabel(action))
                        val verifyField = background || SafetyLevels.autoApprovesLocal
                        lastResult = if (verifyField && focusedField(svc) != field) {
                            "the focused field changed; look at the screen again before submitting."
                        } else pressEnter(if (verifyField) field else focusedField(svc))
                        Thread.sleep(TAP_SETTLE_MS)
                    }
                    is HandsAction.OpenApp -> {
                        val requested = resolveApp(action.appName)
                        progress(
                            HandsRunProgress.Phase.OPENING_APP,
                            step = steps,
                            appLabel = requested?.label,
                        )
                        lastResult = if (background) {
                            if (requested?.packageName != display.foregroundPackage()) {
                                return finish(Outcome.Infeasible("This background task is limited to its selected app."), steps, runId, lastScreen, traceDir, log, model.label)
                            }
                            "the selected app is already open."
                        } else if (requested != null && HandsApps.open(context, requested)) {
                            // A note from a multi-app run must not be reused as one app's history.
                            if (requested.packageName != memoryApp) memoryTicket = null
                            capsule.stage?.say(context.getString(com.openminis.app.R.string.nm_hands_fx_open, requested.label))
                            Thread.sleep(OPEN_APP_SETTLE_MS); "opened ${requested.label}."
                        } else {
                            "no installed app matches “${action.appName}”. Installed: " + apps.take(40).joinToString(", ") { it.label } + ". Open it from the home screen if you must."
                        }
                    }
                    HandsAction.Back -> {
                        capsule.stage?.say(fxLabel(action))
                        val ok = if (background) display.back() else svc.performGlobalAction(AccessibilityService.GLOBAL_ACTION_BACK)
                        lastResult = if (ok) "pressed Back." else "Back is unavailable here."
                        Thread.sleep(TAP_SETTLE_MS)
                    }
                    HandsAction.Home -> {
                        if (background) return finish(Outcome.Infeasible("Home is unavailable in a single-app background task."), steps, runId, lastScreen, traceDir, log, model.label)
                        capsule.stage?.say(fxLabel(action))
                        svc.performGlobalAction(AccessibilityService.GLOBAL_ACTION_HOME)
                        lastResult = "went to the home screen."
                        Thread.sleep(TAP_SETTLE_MS)
                    }
                    is HandsAction.Wait -> {
                        capsule.stage?.say(fxLabel(action))
                        if (background) {
                            phoneDecision.await(action.seconds.toLong(), TimeUnit.SECONDS)
                            checkRunning()
                        } else {
                            stopSignal.await(action.seconds.toLong(), TimeUnit.SECONDS)
                            checkRunning()
                        }
                        lastResult = "waited ${action.seconds}s."
                    }
                }
                trace(traceDir, steps, parsed.thought, reply, lastResult ?: "", lastScreen)
                if (action !is HandsAction.TakeOver) step(runId, steps, actionWord(action), if (lastResult?.contains("rejected by the system") == true) "failed" else "ok", thoughtMs)
            }
            return finish(Outcome.Infeasible("the step limit (${opts.maxSteps}) was reached before the task was done"), steps, runId, lastScreen, traceDir, log, model.label, end = "max_steps")
        } catch (manual: ManualStep) {
            return finish(handoffOutcome(manual.instruction), steps, runId, lastScreen, traceDir, log, model?.label)
        } catch (failure: HandsDisplayInputFailure) {
            AppLogger.warning(TAG, "Background input stopped: ${failure.reason.name}")
            return finish(handoffOutcome(context.getString(R.string.nm_hands_background_input_rejected)),
                steps, runId, lastScreen, traceDir, log, model?.label)
        } catch (_: BackgroundHandsDisplay.ProtectedScreen) {
            return finish(handoffOutcome(context.getString(R.string.nm_hands_background_protected)),
                steps, runId, lastScreen, traceDir, log, model?.label)
        } catch (_: BackgroundHandsDisplay.NeedsUser) {
            return finish(handoffOutcome(null), steps, runId, lastScreen, traceDir, log, model?.label)
        } catch (s: RunStopped) {
            return finish(Outcome.Stopped(s.message ?: "stopped"), steps, runId, lastScreen, traceDir, log, model?.label)
        } catch (t: Throwable) {
            AppLogger.warning(TAG, "run failed: ${t.javaClass.simpleName} ${t.message}")
            return finish(Outcome.Failed("${t.javaClass.simpleName}: ${t.message}"), steps, runId, lastScreen, traceDir, log, model?.label)
        } finally {
            progress(HandsRunProgress.Phase.CLEANING)
            try {
                accessMonitor?.cancel()
                if (listening) runCatching { context.unregisterReceiver(screenOff) }
                runModelJob.cancel()
                inFlightDecision.get()?.cancel()
                if (::display.isInitialized) runCatching { display.close() }.onFailure { AppLogger.warning(TAG, "closing background display: ${it.message}") }
                capsule.hide()
                SessionActivityTracker.setCameraSuppressActive(false)
                if (!background) capsule.bringAppToFront(opts.sessionId)
            } finally {
                progressToken?.let { HandsRunProgress.finish(it, progressEnd, progressStep.get()) }
            }
        }
    }

    private fun finish(outcome: Outcome, steps: Int, runId: String, lastScreen: String?, traceDir: File?, log: List<String>, model: String?, end: String? = null): Result {
        progressEnd = when (outcome) {
            is Outcome.Done -> HandsRunProgress.Phase.DONE
            is Outcome.NeedsUser -> HandsRunProgress.Phase.NEEDS_USER
            is Outcome.Infeasible -> HandsRunProgress.Phase.BLOCKED
            is Outcome.Stopped -> HandsRunProgress.Phase.STOPPED
            is Outcome.Failed -> HandsRunProgress.Phase.FAILED
        }
        progressStep.set(steps)
        // the run's end for the record: `done`, `ask`, `blocked`, `stopped`, `failed`, `max_steps` (docs/cloud.md "Client events")
        val word = end ?: when (outcome) {
            is Outcome.Done -> "done"
            is Outcome.NeedsUser -> "ask"
            is Outcome.Infeasible -> "blocked"
            is Outcome.Stopped -> "stopped"
            is Outcome.Failed -> "failed"
        }
        step(runId, steps, "end", word, null)
        if (traceDir != null) runCatching {
            val target = File(traceDir, "result.json")
            val temporary = File.createTempFile("result-", ".tmp", traceDir)
            try {
                val json = JSONObject()
                    .put("outcome", word)
                    .put("mode", if (background) "background" else "foreground")
                    .put("steps", steps)
                memoryTitle?.takeIf { it.isNotBlank() }?.let { json.put("title", it.take(120)) }
                memoryTask.trim().takeIf { it.isNotEmpty() }?.let { json.put("task", it.take(240)) }
                memoryAppLabel?.takeIf { it.isNotBlank() }?.let { json.put("app", it.take(80)) }
                temporary.writeText(json.toString())
                temporary.renameTo(target)
            } finally { temporary.delete() }
        }
        val summary = when (outcome) {
            is Outcome.Done -> outcome.answer
            is Outcome.NeedsUser -> outcome.question
            is Outcome.Infeasible -> outcome.message
            is Outcome.Stopped -> outcome.message
            is Outcome.Failed -> outcome.message
        }
        HandsRunMemory.shared.finish(memoryTicket, memoryTask, outcome.code, summary, log)
        return Result(outcome, steps, runId, lastScreen, traceDir?.let { "/var/minis/attachments/hands/$runId/trace.jsonl" }, log, model)
    }

    /** One `hands.step` to the record: the trajectory, the step, the action's kind and how it went; never the screen or the words. */
    private fun step(runId: String, step: Int, action: String, outcome: String?, latencyMs: Long?) {
        runCatching { ClientEvents.handsStep(eventSession, runId, step, action, outcome, latencyMs) }
    }

    /** The action's kind, as the record names it. */
    private fun actionWord(a: HandsAction): String = when (a) {
        is HandsAction.Click -> "tap"
        is HandsAction.DoubleTap -> "double_tap"
        is HandsAction.LongPress -> "long_press"
        is HandsAction.Swipe -> "swipe"
        is HandsAction.Scroll -> "scroll"
        is HandsAction.InputText -> "type"
        HandsAction.KeyboardEnter -> "enter"
        is HandsAction.OpenApp -> "open_app"
        HandsAction.Back -> "back"
        HandsAction.Home -> "home"
        is HandsAction.Wait -> "wait"
        is HandsAction.TakeOver -> "take_over"
        is HandsAction.AskUser -> "ask"
        is HandsAction.Status -> "status"
    }

    /** The chat gets an action kind only, never model reasoning, typed text or a target label. */
    private fun progressAction(action: HandsAction): HandsRunProgress.Action = when (action) {
        is HandsAction.Click -> HandsRunProgress.Action.TAP
        is HandsAction.DoubleTap -> HandsRunProgress.Action.DOUBLE_TAP
        is HandsAction.LongPress -> HandsRunProgress.Action.HOLD
        is HandsAction.Swipe -> HandsRunProgress.Action.SWIPE
        is HandsAction.Scroll -> when (action.direction) {
            "up" -> HandsRunProgress.Action.SCROLL_UP
            "left" -> HandsRunProgress.Action.SCROLL_LEFT
            "right" -> HandsRunProgress.Action.SCROLL_RIGHT
            else -> HandsRunProgress.Action.SCROLL_DOWN
        }
        is HandsAction.InputText -> HandsRunProgress.Action.TYPE
        HandsAction.KeyboardEnter -> HandsRunProgress.Action.ENTER
        is HandsAction.OpenApp -> HandsRunProgress.Action.OPEN_APP
        HandsAction.Back -> HandsRunProgress.Action.BACK
        HandsAction.Home -> HandsRunProgress.Action.HOME
        is HandsAction.Wait -> HandsRunProgress.Action.WAIT
        is HandsAction.Status -> HandsRunProgress.Action.CHECK_RESULT
        is HandsAction.TakeOver, is HandsAction.AskUser -> HandsRunProgress.Action.OTHER
    }

    // ── the user's turn ────────────────────────────────────────────────────

    private fun waitForLoginOrUser(svc: MinisAccessibilityService, reason: String): Boolean {
        if (!SafetyLevels.unattended) return waitForUser(reason)
        val field = focusedField(svc) ?: throw ManualStep(SafetyLevels.NEEDS_PERMISSION)
        val (pkg, activity) = svc.foregroundPackage()
        val missing = !background && field.isEditable && field.isVisibleToUser &&
            (field.text.isNullOrBlank() || field.isShowingHintText) && secretField(field)
        val protectedSurface = field.packageName?.toString() != pkg || paymentSecretField(field) ||
            TapWords.isPaymentSurface(pkg, activity) || TapWords.isProtectedInputSurface(pkg, context.packageName)
        if (!SafetyLevels.mayInterruptForLogin(isLocalTurn, missing, protectedSurface)) {
            throw ManualStep(SafetyLevels.NEEDS_PERMISSION)
        }
        return waitForUser(context.getString(R.string.nm_hands_secret_field), verifiedLogin = true)
    }

    /** Shows the take-over card and waits for Continue; false when Stop was tapped or nobody came. */
    private fun waitForUser(reason: String, verifiedLogin: Boolean = false): Boolean {
        if (SafetyLevels.unattended && (!verifiedLogin || !isLocalTurn)) throw ManualStep(SafetyLevels.NEEDS_PERMISSION)
        val latch = CountDownLatch(1)
        userSignal.set(latch)
        progress(HandsRunProgress.Phase.WAITING_USER)
        capsule.takeOver(reason)
        val came = latch.await(TAKE_OVER_TIMEOUT_MS, TimeUnit.MILLISECONDS)
        userSignal.set(null)
        if (!came) requestStop("nobody continued within ${TAKE_OVER_TIMEOUT_MS / 60_000} minutes")
        if (stop.get()) return false
        val resumeDetail = lastStepSummary ?: memoryTitle ?: context.getString(R.string.nm_hands_status_working)
        progress(HandsRunProgress.Phase.LOOKING, summary = resumeDetail)
        capsule.working(progressStep.get(), resumeDetail)
        Thread.sleep(600)
        return true
    }

    /** Null [denied] when the tap may go ahead; [notice] is what the chat model should pass on. */
    private data class TapGate(val denied: String? = null, val notice: String? = null, val shown: String = "")

    /**
     * The approval for a tap whose label says pay, send, post or delete. The person is in the
     * operated app, so the capsule takes the answer itself (Allow once / Deny); the card in the
     * chat and the notification show the same request. Money needs the screen lock, which only
     * the card can ask for: the capsule then offers Open.
     */
    private fun approveTap(
        svc: MinisAccessibilityService,
        sessionId: String?,
        pkg: String?,
        target: String,
        onScreen: String?,
        action: String,
        x: Int,
        y: Int,
        screenHeight: Int,
    ): TapGate {
        val shown = TapWords.shown(target, onScreen)
        if (TapWords.blocksTap(SafetyLevels.level.value, pkg, context.packageName, onScreen)) {
            return TapGate(denied = SafetyLevels.NEEDS_PERMISSION, shown = shown)
        }
        val cls = TapWords.classifyTap(target, onScreen, pkg, y, screenHeight) ?: return TapGate(shown = shown)
        val appLabel = HandsApps.labelOf(context, pkg)
        val short = shown.take(40)
        val assessment = RiskAssessment(cls, TapWords.reason(cls, short, appLabel), appLabel?.let { "app:$it" })
        val decidable = cls != RiskClass.MONEY
        val outcome = runBlocking(approvalContext) {
            RiskGate.check(
                sessionId ?: "hands",
                GuardKind.SCREEN,
                assessment,
                preview = "Tap “$short”",
                pageUrl = appLabel,
                elementText = short,
                canonicalAction = listOf(
                    action, pkg.orEmpty(), x.toString(), y.toString(), target, onScreen.orEmpty(),
                ).joinToString("\u0000"),
                onQuestion = {
                    progress(HandsRunProgress.Phase.WAITING_APPROVAL)
                    capsule.approval(context.getString(if (decidable) com.openminis.app.R.string.nm_hands_approval_here else com.openminis.app.R.string.nm_hands_approval_detail, short), decidable)
                },
            )
        }
        // The user may have opened nanoMuse to answer; put the operated app back in front.
        restoreAfterApproval(svc, pkg)
        capsule.working(progressStep.get(), lastStepSummary ?: memoryTitle ?: context.getString(R.string.nm_hands_status_working))
        return when (outcome) {
            is GateOutcome.Allowed -> TapGate(notice = outcome.notice, shown = shown)
            is GateOutcome.Denied -> TapGate(denied = outcome.message, shown = shown)
        }
    }

    /**
     * Enter with the cursor in a message field sends the message (0.1.31): in a messenger, or
     * when the field's hint says so, it takes the outbound card a tap on “Send” would. Enter in
     * a search box, a form or a terminal is an ordinary key.
     */
    private fun approveEnter(svc: MinisAccessibilityService, sessionId: String?, node: AccessibilityNodeInfo?): TapGate {
        if (node == null) return if (SafetyLevels.level.value == SafetyLevel.LEGACY_UNATTENDED) {
            TapGate(denied = SafetyLevels.NEEDS_PERMISSION)
        } else TapGate()
        val hint = listOfNotNull(node.hintText?.toString(), node.contentDescription?.toString()).joinToString(" ")
        val pkg = foregroundPackage(svc)
        if (SafetyLevels.autoApprovesLocal && TapWords.isProtectedInputSurface(pkg, context.packageName)) {
            return TapGate(denied = SafetyLevels.NEEDS_PERMISSION, shown = "Enter")
        }
        if (!TapWords.entersSend(pkg, hint)) return TapGate()
        val appLabel = HandsApps.labelOf(context, pkg)
        val where = appLabel ?: context.getString(com.openminis.app.R.string.nm_hands_this_phone)
        val assessment = RiskAssessment(RiskClass.OUTBOUND, "presses Enter in a message field, which sends it ($where)", appLabel?.let { "app:$it" })
        val outcome = runBlocking(approvalContext) {
            RiskGate.check(
                sessionId ?: "hands",
                GuardKind.SCREEN,
                assessment,
                preview = "Enter → send",
                pageUrl = appLabel,
                elementText = context.getString(com.openminis.app.R.string.nm_hands_fx_enter),
                canonicalAction = "enter-send\u0000${pkg.orEmpty()}\u0000$hint",
                onQuestion = {
                    progress(HandsRunProgress.Phase.WAITING_APPROVAL)
                    capsule.approval(context.getString(com.openminis.app.R.string.nm_hands_approval_here, context.getString(com.openminis.app.R.string.nm_hands_fx_enter)), decidable = true)
                },
            )
        }
        restoreAfterApproval(svc, pkg)
        capsule.working(progressStep.get(), lastStepSummary ?: memoryTitle ?: context.getString(R.string.nm_hands_status_working))
        return when (outcome) {
            is GateOutcome.Allowed -> TapGate(notice = outcome.notice, shown = "Enter")
            is GateOutcome.Denied -> TapGate(denied = outcome.message, shown = "Enter")
        }
    }

    private fun restoreAfterApproval(svc: MinisAccessibilityService, pkg: String?) {
        checkRunning()
        if (!background && pkg != null && pkg != context.packageName && svc.foregroundPackage().first == context.packageName) {
            HandsApps.launchable(context).firstOrNull { it.packageName == pkg }?.let { HandsApps.open(context, it) }
            Thread.sleep(OPEN_APP_SETTLE_MS)
        }
    }

    // ── the hand ───────────────────────────────────────────────────────────

    private fun tapAction(svc: MinisAccessibilityService, action: HandsAction, px: Int, py: Int, approvedPackage: String?, approvedWords: String?): Boolean {
        fun tapTarget(durationMs: Long): Boolean {
            if (SafetyLevels.autoApprovesLocal && foregroundPackage(svc) != approvedPackage) return false
            if ((background || SafetyLevels.autoApprovesLocal) && ScreenWords.at(roots(svc), px, py) != approvedWords) return false
            return tap(svc, px, py, durationMs)
        }
        fun perform(): Boolean = when (action) {
            is HandsAction.LongPress -> {
                capsule.stage?.hold(LONG_PRESS_MS)
                tapTarget(LONG_PRESS_MS)
            }
            is HandsAction.DoubleTap -> {
                val first = tapTarget(50)
                capsule.stage?.ripple(px, py)
                Thread.sleep(90)
                first && tapTarget(50)
            }
            else -> tapTarget(60)
        }
        if (background) return perform()
        capsule.dodge(px, py)
        capsule.stage?.aim(px, py, fxLabel(action))
        Thread.sleep(AIM_MS)
        return capsule.passThrough { perform() }.also { capsule.stage?.ripple(px, py) }
    }

    private fun tap(svc: MinisAccessibilityService, x: Int, y: Int, durationMs: Long): Boolean {
        checkRunning()
        if (background) return display.tap(x, y, durationMs)
        val path = Path().apply { moveTo(x.toFloat(), y.toFloat()); lineTo(x + 0.5f, y + 0.5f) }
        return svc.dispatchSimpleGesture(path, 0L, durationMs)
    }

    private fun swipe(svc: MinisAccessibilityService, x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Long): Boolean {
        val path = Path().apply { moveTo(x1.toFloat(), y1.toFloat()); lineTo(x2.toFloat(), y2.toFloat()) }
        return svc.dispatchSimpleGesture(path, 0L, durationMs)
    }

    /** A swipe with its picture: the ring waits [AIM_MS] at the start, then travels with the finger. */
    private fun sweep(svc: MinisAccessibilityService, x1: Int, y1: Int, x2: Int, y2: Int, durationMs: Long, label: String): Boolean {
        checkRunning()
        if (background) return display.swipe(x1, y1, x2, y2, durationMs)
        capsule.dodge(x1, y1)
        capsule.stage?.sweep(x1, y1, x2, y2, AIM_MS, durationMs, label)
        Thread.sleep(AIM_MS)
        return capsule.passThrough { swipe(svc, x1, y1, x2, y2, durationMs) }
    }

    /** The action's name for the ring's label, in the user's language. */
    private fun fxLabel(action: HandsAction): String {
        fun target(plain: Int, withTarget: Int, t: String) =
            if (t.isBlank()) context.getString(plain) else context.getString(withTarget, t.take(24))
        return when (action) {
            is HandsAction.Click -> target(R.string.nm_hands_fx_tap, R.string.nm_hands_fx_tap_target, action.target)
            is HandsAction.DoubleTap -> target(R.string.nm_hands_fx_double_tap, R.string.nm_hands_fx_double_tap_target, action.target)
            is HandsAction.LongPress -> target(R.string.nm_hands_fx_hold, R.string.nm_hands_fx_hold_target, action.target)
            is HandsAction.Swipe -> context.getString(R.string.nm_hands_fx_swipe)
            is HandsAction.Scroll -> context.getString(
                when (action.direction) {
                    "up" -> R.string.nm_hands_fx_scroll_up
                    "left" -> R.string.nm_hands_fx_scroll_left
                    "right" -> R.string.nm_hands_fx_scroll_right
                    else -> R.string.nm_hands_fx_scroll_down
                },
            )
            is HandsAction.InputText -> context.getString(R.string.nm_hands_fx_type, action.text.take(24))
            HandsAction.KeyboardEnter -> context.getString(R.string.nm_hands_fx_enter)
            HandsAction.Back -> context.getString(R.string.nm_hands_fx_back)
            HandsAction.Home -> context.getString(R.string.nm_hands_fx_home)
            is HandsAction.OpenApp -> context.getString(R.string.nm_hands_fx_open, action.appName)
            is HandsAction.Wait -> context.getString(R.string.nm_hands_fx_wait, action.seconds)
            else -> ""
        }
    }

    private fun focusedField(svc: MinisAccessibilityService): AccessibilityNodeInfo? =
        roots(svc).firstNotNullOfOrNull { root ->
            runCatching { root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT) }.getOrNull()?.takeIf {
                !background || (it.windowId == root.windowId && it.packageName == root.packageName)
            }
        }

    /** Types into the field with the cursor; [HANDOFF] when that field is a secret. */
    private fun typeText(svc: MinisAccessibilityService, action: HandsAction.InputText): String {
        val allowUserProvided = !background && SafetyLevels.autoApprovesLocal &&
            approvalContext[LocalApprovalScope]?.explicitlyProvided(action.text) == true
        if (SafetyLevels.unattended && TapWords.looksPaymentSecret(action.field)) throw ManualStep(SafetyLevels.NEEDS_PERMISSION)
        val fieldLooksSecret = TapWords.looksSecret(action.field)
        if (fieldLooksSecret && (!allowUserProvided || TapWords.looksPaymentSecret(action.field))) return HANDOFF
        val node = focusedField(svc) ?: return "no text field has the cursor; tap the field first, then type in the next turn."
        val nodeIsSecret = secretField(node)
        if (nodeIsSecret && (!allowUserProvided || paymentSecretField(node))) return HANDOFF
        if (SafetyLevels.autoApprovesLocal && TapWords.isProtectedInputSurface(node.packageName?.toString(), context.packageName)) {
            throw ManualStep(SafetyLevels.NEEDS_PERMISSION)
        }
        checkRunning()
        if ((background || SafetyLevels.autoApprovesLocal) && focusedField(svc) != node) {
            return "the focused field changed; look at the screen again before typing."
        }
        val ok = svc.setNodeText(node, action.text)
        lastTypedUserCredential = ok && (fieldLooksSecret || nodeIsSecret)
        if (ok && !lastTypedUserCredential && confirmFieldValue(node, action.text) != FieldConfirmation.MATCH) {
            return "Android accepted the edit but the field value could not be verified. Check the screen before submitting or typing again."
        }
        val typedDesc = if (fieldLooksSecret || nodeIsSecret) {
            "typed the user-provided credential into the field."
        } else {
            "typed “${action.text.take(60)}” into the field."
        }
        return if (ok) typedDesc else "the field did not accept text (ACTION_SET_TEXT failed); tap it and try again."
    }

    private fun pressEnter(node: AccessibilityNodeInfo?): String {
        if (node == null) return "no text field has the cursor, so there is nothing to submit; tap the search or send button instead."
        val ok = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            node.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.id)
        } else false
        return if (ok) "pressed Enter." else "Enter is not available for this field; tap the search or send button on the screen instead."
    }

    private fun secretField(node: AccessibilityNodeInfo): Boolean {
        if (node.isPassword || BackgroundHandsDisplay.isPasswordInput(node.inputType)) return true
        val hint = listOfNotNull(node.hintText?.toString(), node.contentDescription?.toString()).joinToString(" ")
        return hint.isNotBlank() && TapWords.looksSecret(hint)
    }

    private fun paymentSecretField(node: AccessibilityNodeInfo): Boolean {
        val hint = listOfNotNull(node.hintText?.toString(), node.contentDescription?.toString()).joinToString(" ")
        return hint.isNotBlank() && TapWords.looksPaymentSecret(hint)
    }

    // ── the eyes ───────────────────────────────────────────────────────────

    private fun screenshot(svc: MinisAccessibilityService): Bitmap? {
        if (background) return display.screenshot()
        capsule.hideForCapture()
        try {
            repeat(2) { attempt ->
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                    val shot = svc.captureScreenshot(timeoutMs = 6_000)
                    shot.bitmap?.let { return it }
                    AppLogger.warning(TAG, "screenshot failed (${shot.errorCode}): ${shot.errorMessage}")
                }
                if (attempt == 0) Thread.sleep(400)
            }
            return null
        } finally {
            capsule.restore()
        }
    }

    /** [print]: the grey level of each sampled cell, the fingerprint [HandsLoopWatch] compares. */
    private class Jpeg(val bytes: ByteArray, val black: Boolean, val print: IntArray)

    /** Down to [SHOT_WIDTH] px wide (the grid is relative, so nothing is lost for tapping) and JPEG. */
    private fun encode(shot: Bitmap): Jpeg {
        val scale = SHOT_WIDTH.toFloat() / shot.width
        val scaled = if (scale < 1f) Bitmap.createScaledBitmap(shot, SHOT_WIDTH, (shot.height * scale).toInt().coerceAtLeast(1), true) else shot
        val print = sample(scaled)
        val black = looksBlack(print)
        val out = ByteArrayOutputStream()
        scaled.compress(Bitmap.CompressFormat.JPEG, JPEG_QUALITY, out)
        if (scaled !== shot) scaled.recycle()
        return Jpeg(out.toByteArray(), black, print)
    }

    /** A grid of 12 × 20 pixels, each as a grey level 0–255: enough to tell a black frame and an unchanged screen. */
    private fun sample(b: Bitmap): IntArray {
        val out = ArrayList<Int>(240)
        val stepX = (b.width / 12).coerceAtLeast(1)
        val stepY = (b.height / 20).coerceAtLeast(1)
        var y = stepY / 2
        while (y < b.height) {
            var x = stepX / 2
            while (x < b.width) {
                val c = b.getPixel(x, y)
                out += (Color.red(c) * 299 + Color.green(c) * 587 + Color.blue(c) * 114) / 1000
                x += stepX
            }
            y += stepY
        }
        return out.toIntArray()
    }

    /** A FLAG_SECURE page comes back as a black frame: nearly every sampled cell is dark. */
    private fun looksBlack(print: IntArray): Boolean {
        if (print.isEmpty()) return false
        val dark = print.count { it < 12 }
        return dark * 100 / print.size >= 98
    }

    private fun buildMessages(turns: List<Turn>, currentText: String, current: ByteArray): List<LLMMessage> {
        val out = mutableListOf<LLMMessage>()
        val withImage = turns.size - HISTORY_IMAGES
        turns.forEachIndexed { i, t ->
            val parts = mutableListOf<AgentContentPart>(AgentContentPart.Text(t.userText))
            if (i >= withImage && t.image != null) parts += AgentContentPart.ImageData(t.image, "image/jpeg")
            else parts += AgentContentPart.Text(HandsPrompt.OLDER_SCREEN)
            out += LLMMessage(LLMMessage.Role.USER, content = t.userText, contentParts = parts)
            out += LLMMessage(LLMMessage.Role.ASSISTANT, content = t.assistant)
        }
        out += LLMMessage(
            LLMMessage.Role.USER,
            content = currentText,
            contentParts = listOf(AgentContentPart.Text(currentText), AgentContentPart.ImageData(current, "image/jpeg")),
        )
        return out
    }

    // ── the trace ──────────────────────────────────────────────────────────

    private fun traceDir(sessionId: String?, runId: String): File? {
        val base = if (sessionId != null) File(context.filesDir, "minis-sessions/$sessionId/attachments")
        else PRootKernel.resolveHostPath("/var/minis/attachments")
        val hands = base?.let { File(it, "hands") } ?: return null
        // the person's screen is not kept without bound: older runs keep their trace and last screen
        runCatching { HandsTraces.prune(hands) }
        return File(hands, runId).takeIf { it.mkdirs() }
    }

    private fun save(dir: File?, step: Int, jpeg: Jpeg, runId: String): String? {
        dir ?: return null
        return runCatching {
            File(dir, "step-$step.jpg").writeBytes(jpeg.bytes)
            "minis://attachments/hands/$runId/step-$step.jpg"
        }.getOrNull()
    }

    private fun writeMeta(dir: File?, title: String?, task: String, appLabel: String?) {
        dir ?: return
        runCatching {
            val target = File(dir, "meta.json")
            val temporary = File.createTempFile("meta-", ".tmp", dir)
            try {
                val json = JSONObject().put("mode", if (background) "background" else "foreground")
                title?.trim()?.takeIf { it.isNotEmpty() }?.let { json.put("title", it.take(120)) }
                task.trim().takeIf { it.isNotEmpty() }?.let { json.put("task", it.take(240)) }
                appLabel?.trim()?.takeIf { it.isNotEmpty() }?.let { json.put("app", it.take(80)) }
                temporary.writeText(json.toString())
                temporary.renameTo(target)
            } finally { temporary.delete() }
        }
    }

    private fun summarizeStep(thought: String, action: HandsAction): String {
        if (action is HandsAction.InputText && TapWords.looksSecret(action.field)) {
            return context.getString(R.string.nm_hands_replay_type)
        }
        val clean = thought
            .replace(Regex("[\\p{Cc}\\p{Cf}]"), " ")
            .replace(Regex("\\s+"), " ")
            .trim()
        if (clean.isNotEmpty()) return clean.take(120)
        return action.describe().take(120)
    }

    private fun trace(dir: File?, step: Int, thought: String, reply: String, result: String, screen: String?) {
        dir ?: return
        runCatching {
            val line = JSONObject()
                .put("step", step).put("at", System.currentTimeMillis())
                .put("thought", thought).put("reply", reply).put("result", result).put("screen", screen ?: JSONObject.NULL)
            File(dir, "trace.jsonl").appendText(line.toString() + "\n")
        }
    }

    companion object {
        private const val TAG = "Hands"
        /** No step cap: a task takes as many steps as it takes (the time limit and the Stop button remain). */
        const val DEFAULT_MAX_STEPS = 0
        private const val MAX_APPS_IN_PROMPT = 120
        private const val SHOT_WIDTH = 720
        private const val JPEG_QUALITY = 78
        private const val HISTORY_IMAGES = 1
        private const val MODEL_TIMEOUT_MS = 90_000L
        private const val TAKE_OVER_TIMEOUT_MS = 5 * 60_000L
        private const val MAX_RUN_MS = 30 * 60_000L
        private const val TAP_SETTLE_MS = 900L
        private const val SWIPE_SETTLE_MS = 1100L
        private const val OPEN_APP_SETTLE_MS = 1800L
        /** The ring shows this long before the finger lands, so the eye gets there first. */
        private const val AIM_MS = 260L
        private const val LONG_PRESS_MS = 900L
        private const val SWIPE_MS = 350L
        private const val SCROLL_MS = 400L
        private const val HANDOFF = "\u0000handoff"
    }
}
