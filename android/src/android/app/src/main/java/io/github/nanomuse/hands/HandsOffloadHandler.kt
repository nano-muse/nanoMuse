package io.github.nanomuse.hands

import android.content.Context
import com.openminis.app.logging.AppLogger
import com.openminis.app.sandbox.NativeOffloadHandler
import com.openminis.app.sandbox.NativeOffloadRequest
import com.openminis.app.sandbox.NativeOffloadResult
import io.github.nanomuse.identity.NanoMuseIdentity
import io.github.nanomuse.media.MediaOffloadHandler
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.runInterruptible
import org.json.JSONArray
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.UUID
import kotlin.coroutines.CoroutineContext
import kotlin.coroutines.EmptyCoroutineContext

/**
 * `nanomuse-hands` — the phone's screen as a hand, from the sandbox shell:
 *
 *     nanomuse-hands status
 *     nanomuse-hands apps
 *     nanomuse-hands run --task "<one clear task>" [--app "<app name>"] [--max-steps N]
 *
 * `run` blocks for the whole task (minutes) and answers with one JSON object. Off by default;
 * with the switch off or a prerequisite missing it exits 3 with the reason and the settings
 * link, so the agent tells the user instead of guessing. Registered in `MinisApp` next to
 * `nanomuse-media`.
 */
class HandsOffloadHandler(private val context: Context) : NativeOffloadHandler {

    override fun handle(request: NativeOffloadRequest): NativeOffloadResult {
        val args = MediaOffloadHandler.Args(request.argv.drop(1))
        return when (args.positional.firstOrNull()) {
            null, "help", "--help", "-h" -> NativeOffloadResult(0, HELP)
            "status" -> ok(status())
            "apps" -> ok(apps())
            "run" -> run(
                task = args.get("task").orEmpty(),
                appHint = args.get("app"),
                maxSteps = args.get("max-steps")?.toIntOrNull(),
                sessionId = request.sessionId,
            )
            "stop" -> { Hands.stopCurrent("stopped from the shell"); ok(JSONObject().put("ok", true)) }
            else -> NativeOffloadResult(2, "nanomuse-hands: unknown subcommand '${args.positional.first()}'\n$HELP")
        }
    }

    private fun status(): JSONObject {
        val r = Hands.readiness(context)
        return JSONObject()
            .put("enabled", Hands.enabled(context))
            .put("ready", r.ready)
            .put("screen_mode", if (r.backgroundScreen) "background" else "foreground")
            .put("requires_app", r.backgroundScreen)
            .put("android_14_or_newer", r.backgroundAndroidOk)
            .put("secondary_displays", r.secondaryDisplays)
            .put("shizuku_ready", r.shizukuReady)
            .put("background_bridge_ready", r.backgroundBridgeReady)
            .put("can_start", r.canStart)
            .put("missing", JSONArray(r.missing()))
            .put("android_11_or_newer", r.androidOk)
            .put("accessibility_service", r.serviceOn)
            .put("draw_over_apps", r.overlayOk)
            .put("screen_model", r.model?.let { JSONObject().put("model", it.modelId).put("provider", it.instance.label) } ?: JSONObject.NULL)
            .put("running", Hands.active.value)
            .put("settings", Hands.DEEP_LINK)
    }

    private fun apps(): JSONObject {
        val list = HandsApps.launchable(context)
        return JSONObject()
            .put("count", list.size)
            .put("apps", JSONArray().apply { list.forEach { put(JSONObject().put("name", it.label).put("package", it.packageName)) } })
    }

    internal suspend fun runInChat(
        task: String,
        app: String?,
        maxSteps: Int?,
        sessionId: String,
        toolTitle: String? = null,
    ): NativeOffloadResult {
        val approvalContext = HandsChatTool.approvalContext(currentCoroutineContext())
        return runInterruptible(Dispatchers.IO) { run(task, app, maxSteps, sessionId, approvalContext, toolTitle) }
    }

    private fun run(
        task: String,
        appHint: String?,
        maxSteps: Int?,
        sessionId: String?,
        approvalContext: CoroutineContext = EmptyCoroutineContext,
        toolTitle: String? = null,
    ): NativeOffloadResult {
        val goal = task.trim()
        if (goal.isEmpty()) return NativeOffloadResult(2, "A screen task is required.\n")
        if (!Hands.enabled(context)) return refused("off", "Operating the screen is switched off in Settings → Hands.")
        // Keep the selected display fixed through validation, execution and cleanup.
        if (!Hands.claim()) return refused("busy", "The hands are already working on something; wait for it to finish or stop it.")
        val runId = SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(Date()) +
            "-" + UUID.randomUUID().toString().take(8)
        val operator = HandsOperator(context)
        Hands.attachCurrent(operator, sessionId, runId)
        return try {
            runClaimed(
                operator,
                HandsOperator.Options(
                    runId = runId,
                    task = goal,
                    toolTitle = toolTitle?.trim()?.takeIf { it.isNotEmpty() },
                    appHint = appHint?.trim()?.takeIf { it.isNotEmpty() },
                    maxSteps = maxSteps?.coerceAtLeast(0) ?: HandsOperator.DEFAULT_MAX_STEPS,
                    sessionId = sessionId,
                    agentName = NanoMuseIdentity.name(context),
                    language = Locale.getDefault().getDisplayLanguage(Locale.ENGLISH).ifBlank { "the user's language" },
                    approvalContext = approvalContext,
                ),
            )
        } finally {
            Hands.releaseCurrent(operator)
            Hands.setActive(false)
        }
    }

    private fun runClaimed(operator: HandsOperator, opts: HandsOperator.Options): NativeOffloadResult {
        val r = Hands.readiness(context)
        if (!r.canStart) return refused("not_ready", r.missing().joinToString("; ") + ".")
        if (r.backgroundScreen && opts.appHint == null) {
            return NativeOffloadResult(2, "An app name or package is required for a background screen task.\n")
        }
        AppLogger.info(TAG, "run: ${opts.task.take(80)} app=${opts.appHint} maxSteps=${opts.maxSteps}")
        val result = operator.run(opts)
        val body = JSONObject()
            .put("ok", result.outcome is HandsOperator.Outcome.Done)
            .put("outcome", result.outcome.code)
            .put("steps", result.steps)
            .put("run_id", result.runId)
            .put("model", result.model ?: JSONObject.NULL)
            .put("last_screen", result.lastScreen ?: JSONObject.NULL)
            .put("trace", result.tracePath ?: JSONObject.NULL)
            .put("log", JSONArray(result.log))
        when (val o = result.outcome) {
            is HandsOperator.Outcome.Done -> body.put("answer", o.answer)
            is HandsOperator.Outcome.Infeasible -> body.put("message", o.message)
                .put("tell_user", "Report the confirmed changes and which step stopped, using the reason above. Mark uncertain results as unverified. Do not retry or guess at settings.")
            is HandsOperator.Outcome.Stopped -> body.put("message", o.message)
                .put("tell_user", "The user stopped it. Say so in one line and do not start it again.")
            is HandsOperator.Outcome.NeedsUser -> body.put("question", o.question)
                .put("tell_user", if (r.backgroundScreen) {
                    "The background run ended. Explain what needs their attention. Never ask for credentials or restart without their direction."
                } else "Ask the user this question in their language and wait; then run again with the answer in the task.")
            is HandsOperator.Outcome.Failed -> body.put("message", o.message)
                .put("tell_user", "Tell the user what went wrong in their language; the settings are at ${Hands.DEEP_LINK}.")
        }
        val code = when (result.outcome) {
            is HandsOperator.Outcome.Done -> 0
            is HandsOperator.Outcome.Failed -> 1
            else -> 4
        }
        return NativeOffloadResult(code, body.toString(2) + "\n")
    }

    private fun refused(error: String, message: String): NativeOffloadResult = NativeOffloadResult(
        3,
        JSONObject().put("ok", false).put("error", error).put("message", message)
            .put("tell_user", "Tell the user in one line, in their language, and give the link ${Hands.DEEP_LINK} so they can switch it on or fix the setting. Do not use android-a11y-cli instead.")
            .toString(2) + "\n",
    )

    private fun ok(body: JSONObject): NativeOffloadResult = NativeOffloadResult(0, body.toString(2) + "\n")

    companion object {
        private const val TAG = "nanomuse-hands"
        const val HELP = """nanomuse-hands — the phone's screen as a hand: taps, types and swipes in apps that have no API

Usage:
  nanomuse-hands status
  nanomuse-hands apps
  nanomuse-hands run --task "<one clear task, with every detail the hands need>" [--app "<app name>"] [--max-steps N]
  nanomuse-hands stop

With Background screen selected, --app requires an exact package name or a unique installed app label from
nanomuse-hands apps. Stay in one app, do not go Home, and end the run for user handover.
The screen model uses screenshots and leaves passwords and codes to the user. The app checks
the safety level before protected actions. Choose it in Settings → Permissions → Safety level.
Turn Hands on in Settings → Hands (动手操作屏幕).
Exit codes: 0 done · 1 failed · 2 usage · 3 off or not ready · 4 stopped, infeasible or needs the user.
"""
    }
}
