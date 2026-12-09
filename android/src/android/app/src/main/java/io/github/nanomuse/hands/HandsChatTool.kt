package io.github.nanomuse.hands

import android.content.Context
import com.openminis.app.data.EnvVarRedactor
import com.openminis.app.data.model.AgentToolDefinition
import com.openminis.app.data.model.AgentToolParam
import com.openminis.app.tools.ToolExecutionResult
import io.github.nanomuse.guard.LocalApprovalScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import org.json.JSONException
import org.json.JSONObject
import kotlin.coroutines.CoroutineContext
import kotlin.coroutines.EmptyCoroutineContext

/** Runs the same Hands operator directly, with the lifetime and permissions of a chat turn. */
internal object HandsChatTool {
    const val NAME = "hands_run"

    fun definition() = AgentToolDefinition(
        name = NAME,
        description = "Operate an installed app on this phone. Use this directly for screen work requested in chat. The result reports confirmed progress and any blocked step.",
        parameters = mapOf(
            "tool_title" to AgentToolParam("string", "Short description shown in the chat, in the user's language."),
            "task" to AgentToolParam("string", "One specific screen task based on the user's request."),
            "app" to AgentToolParam("string", "Installed app name or package. Required for Background screen."),
            "max_steps" to AgentToolParam("integer", "Optional positive cap on screen steps."),
        ),
        required = listOf("tool_title", "task"),
        propertyOrdering = listOf("tool_title", "task", "app", "max_steps"),
    )

    suspend fun execute(context: Context, sessionId: String, argsJson: String): ToolExecutionResult {
        val args = try {
            JSONObject(argsJson)
        } catch (_: JSONException) {
            return ToolExecutionResult("Invalid screen task arguments.", false)
        }
        val task = args.optString("task").trim()
        val title = args.optString("tool_title")
        if (task.isEmpty()) return ToolExecutionResult("A screen task is required.", false, toolTitle = title)
        if (sessionId.isBlank()) return ToolExecutionResult("The chat is unavailable.", false, toolTitle = title)
        val result = try {
            HandsOffloadHandler(context).runInChat(
                task = task,
                app = args.optString("app").takeIf { it.isNotBlank() },
                maxSteps = args.optInt("max_steps").takeIf { it > 0 },
                sessionId = sessionId,
                toolTitle = title.trim().takeIf { it.isNotEmpty() },
            )
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            return ToolExecutionResult("The screen task stopped. Check the app before retrying any action that may already have run.", false, toolTitle = title)
        }
        val (output, _) = EnvVarRedactor.redactIfEnabled(result.output)
        val imagePath = resolveLastScreenFile(context, sessionId, result.output)
        return ToolExecutionResult(output, result.exitCode == 0, imageFilePath = imagePath, toolTitle = title)
    }

    private fun resolveLastScreenFile(context: Context, sessionId: String, rawOutput: String): String? = runCatching {
        val body = JSONObject(rawOutput.trimStart())
        val lastScreen = body.optString("last_screen", "").trim()
        val prefix = "minis://attachments/hands/"
        if (!lastScreen.startsWith(prefix)) return@runCatching null
        val rel = lastScreen.removePrefix(prefix)
        if (rel.contains("..")) return@runCatching null
        val file = java.io.File(context.filesDir, "minis-sessions/$sessionId/attachments/hands/$rel")
        if (file.isFile) file.absolutePath else null
    }.getOrNull()

    /** Only the app's running coroutine can contribute these elements. */
    fun approvalContext(caller: CoroutineContext): CoroutineContext =
        (caller[Job] ?: EmptyCoroutineContext) + (caller[LocalApprovalScope] ?: EmptyCoroutineContext)
}
