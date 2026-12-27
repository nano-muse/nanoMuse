package io.github.nanomuse.chat

import com.openminis.app.service.SessionActivityTracker
import io.github.nanomuse.goals.Goal
import io.github.nanomuse.sync.WorkingPresence

/** High-level live state of a chat row in the Muse drawer. */
enum class ChatActivityKind {
    /** Blocked on a Sentinel approval card on this phone or another synced device. */
    NEEDS_APPROVAL,

    /** Actively running a turn or tool on this phone or another synced device. */
    WORKING,

    /** No active turn or pending approval. */
    IDLE,
}

/**
 * Aggregated live state for one chat row in the Muse drawer.
 *
 * Precedence is security-first: an approval wait always takes priority over a running turn,
 * and local state on this phone takes priority over remote presence for the same chat.
 */
data class ChatRowActivity(
    val kind: ChatActivityKind,
    /** Single-line step detail (tool title, formatted tool name, or remote step), if available. */
    val stepDetail: String? = null,
    /** Set when the live activity is reported by another synced device. */
    val remoteDeviceName: String? = null,
) {
    companion object {
        val Idle = ChatRowActivity(ChatActivityKind.IDLE)
    }
}

private val WHITESPACE = Regex("\\s+")

/** Collapses line breaks and repeated spaces so step details stay on a single line. */
internal fun normalizeStepDetail(raw: String?): String? =
    raw?.trim()?.replace(WHITESPACE, " ")?.takeIf { it.isNotEmpty() }

/** Turns a raw tool identifier such as `shell_execute` into a readable fallback label. */
internal fun formatToolNameFallback(toolName: String?): String? =
    normalizeStepDetail(toolName?.replace('_', ' ')?.replace('-', ' '))

internal fun localStepDetail(activity: SessionActivityTracker.SessionToolActivity?): String? {
    if (activity == null) return null
    if (activity.isRunning) {
        return normalizeStepDetail(activity.toolTitle)
            ?: formatToolNameFallback(activity.toolName)
    }
    return normalizeStepDetail(activity.lastToolTitle)
}

/** Goal chats inherit preview protection from the chat that created the goal. */
internal fun protectedDrawerSessions(protected: Set<String>, goals: List<Goal>): Set<String> =
    if (protected.isEmpty()) emptySet() else protected + goals.mapNotNull { goal ->
        if (goal.isProtectedBy(protected)) goal.sessionId else null
    }

/**
 * Resolves the live drawer state for [sessionId] from local approval waits, local active turns,
 * local per-session tool activity, and live remote device presence.
 */
fun resolveChatRowActivity(
    sessionId: String?,
    protectedSessions: Set<String>,
    localWaitingSessions: Set<String>,
    localActiveSessions: Set<String>,
    localSessionTools: Map<String, SessionActivityTracker.SessionToolActivity>,
    remoteWorking: Map<String, WorkingPresence>,
    nowSeconds: Long,
): ChatRowActivity {
    if (sessionId.isNullOrBlank()) return ChatRowActivity.Idle

    val remote = remoteWorking[sessionId]?.takeIf { it.live(nowSeconds) }
    val (kind, remoteSource) = when {
        sessionId in localWaitingSessions -> ChatActivityKind.NEEDS_APPROVAL to null
        remote?.state == WorkingPresence.STATE_WAITING -> ChatActivityKind.NEEDS_APPROVAL to remote
        sessionId in localActiveSessions -> ChatActivityKind.WORKING to null
        remote != null -> ChatActivityKind.WORKING to remote
        else -> return ChatRowActivity.Idle
    }

    // Neither the subtitle nor the accessibility label may preview a protected chat.
    if (sessionId in protectedSessions) return ChatRowActivity(kind)
    if (remoteSource != null) {
        return ChatRowActivity(
            kind = kind,
            stepDetail = normalizeStepDetail(remoteSource.detail),
            remoteDeviceName = normalizeStepDetail(remoteSource.deviceName),
        )
    }

    // The tracker retains lastToolTitle after a turn ends. A separate approval can outlive it.
    val step = if (sessionId in localActiveSessions) localStepDetail(localSessionTools[sessionId]) else null
    return ChatRowActivity(kind, stepDetail = step)
}

/**
 * Orders side chats for the drawer so chats waiting for approval float to the top,
 * while preserving pinned order and most-recent-first order within each group.
 */
fun <T> sortSideChatsByActivity(
    items: List<T>,
    idOf: (T) -> String,
    pinnedAtOf: (T) -> Long?,
    updatedAtOf: (T) -> Long,
    activityOf: (String) -> ChatRowActivity,
): List<T> = items.sortedWith(
    compareByDescending<T> { activityOf(idOf(it)).kind == ChatActivityKind.NEEDS_APPROVAL }
        .thenByDescending { pinnedAtOf(it) ?: 0L }
        .thenByDescending { updatedAtOf(it) },
)
