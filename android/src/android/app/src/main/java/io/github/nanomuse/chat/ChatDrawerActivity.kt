package io.github.nanomuse.chat

import com.openminis.app.service.SessionActivityTracker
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

/**
 * Resolves the live drawer state for [sessionId] from local approval waits, local active turns,
 * local per-session tool activity, and live remote device presence.
 */
fun resolveChatRowActivity(
    sessionId: String?,
    localWaitingSessions: Set<String>,
    localActiveSessions: Set<String>,
    localSessionTools: Map<String, SessionActivityTracker.SessionToolActivity>,
    remoteWorking: Map<String, WorkingPresence>,
    nowSeconds: Long,
): ChatRowActivity {
    if (sessionId.isNullOrBlank()) return ChatRowActivity.Idle

    val localToolStep = localStepDetail(localSessionTools[sessionId])
    if (sessionId in localWaitingSessions) {
        return ChatRowActivity(
            kind = ChatActivityKind.NEEDS_APPROVAL,
            stepDetail = localToolStep,
        )
    }

    val remote = remoteWorking[sessionId]?.takeIf { it.live(nowSeconds) }
    if (remote != null && remote.state == WorkingPresence.STATE_WAITING) {
        return ChatRowActivity(
            kind = ChatActivityKind.NEEDS_APPROVAL,
            stepDetail = normalizeStepDetail(remote.detail),
            remoteDeviceName = normalizeStepDetail(remote.deviceName),
        )
    }

    if (sessionId in localActiveSessions) {
        return ChatRowActivity(
            kind = ChatActivityKind.WORKING,
            stepDetail = localToolStep,
        )
    }

    if (remote != null) {
        return ChatRowActivity(
            kind = ChatActivityKind.WORKING,
            stepDetail = normalizeStepDetail(remote.detail),
            remoteDeviceName = normalizeStepDetail(remote.deviceName),
        )
    }

    return ChatRowActivity.Idle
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
