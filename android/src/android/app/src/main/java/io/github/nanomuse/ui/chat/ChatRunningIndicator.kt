package io.github.nanomuse.ui.chat

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.ErrorOutline
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.tooling.preview.Preview
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.openminis.app.R
import com.openminis.app.service.SessionActivityTracker
import io.github.nanomuse.chat.ChatActivityKind
import io.github.nanomuse.chat.ChatRowActivity

/** An active turn is local process state, separate from completion and approval state. */
@Composable
fun ChatRunningIndicator(sessionId: String?, color: Color, modifier: Modifier = Modifier) {
    val activeSessions by SessionActivityTracker.activeSessions.collectAsState()
    if (sessionId == null || sessionId !in activeSessions) return
    RunningMark(color, modifier)
}

/** Trailing status glyph for a drawer chat row: urgent icon when waiting for approval, spinner while working. */
@Composable
fun ChatActivityMark(
    activity: ChatRowActivity,
    workingColor: Color,
    approvalColor: Color = MaterialTheme.colorScheme.error,
    modifier: Modifier = Modifier,
) {
    when (activity.kind) {
        ChatActivityKind.NEEDS_APPROVAL -> {
            val label = if (!activity.remoteDeviceName.isNullOrBlank()) {
                stringResource(R.string.nm_sync_waiting, activity.remoteDeviceName)
            } else {
                stringResource(R.string.nm_risk_needs_approval)
            }
            Icon(
                imageVector = Icons.Outlined.ErrorOutline,
                contentDescription = label,
                tint = approvalColor,
                modifier = modifier.size(16.dp),
            )
        }
        ChatActivityKind.WORKING -> RunningMark(workingColor, modifier)
        ChatActivityKind.IDLE -> Unit
    }
}

/** Single-line subtitle under a drawer chat title describing an approval wait, active tool step, or remote device run. */
@Composable
fun ChatActivitySubtitle(
    activity: ChatRowActivity,
    workingColor: Color,
    approvalColor: Color = MaterialTheme.colorScheme.error,
    modifier: Modifier = Modifier,
) {
    val text = when (activity.kind) {
        ChatActivityKind.NEEDS_APPROVAL -> {
            val base = if (!activity.remoteDeviceName.isNullOrBlank()) {
                stringResource(R.string.nm_sync_waiting, activity.remoteDeviceName)
            } else {
                stringResource(R.string.nm_risk_needs_approval)
            }
            if (!activity.stepDetail.isNullOrBlank()) "$base · ${activity.stepDetail}" else base
        }
        ChatActivityKind.WORKING -> when {
            !activity.remoteDeviceName.isNullOrBlank() && !activity.stepDetail.isNullOrBlank() ->
                stringResource(R.string.nm_sync_working_step, activity.remoteDeviceName, activity.stepDetail)
            !activity.remoteDeviceName.isNullOrBlank() ->
                stringResource(R.string.nm_sync_working, activity.remoteDeviceName)
            !activity.stepDetail.isNullOrBlank() -> activity.stepDetail
            else -> null
        }
        ChatActivityKind.IDLE -> null
    } ?: return

    Text(
        text = text,
        fontSize = 12.sp,
        fontWeight = if (activity.kind == ChatActivityKind.NEEDS_APPROVAL) FontWeight.Medium else FontWeight.Normal,
        color = if (activity.kind == ChatActivityKind.NEEDS_APPROVAL) approvalColor else workingColor,
        maxLines = 1,
        overflow = TextOverflow.Ellipsis,
        modifier = modifier,
    )
}

@Composable
private fun RunningMark(color: Color, modifier: Modifier = Modifier) {
    val label = stringResource(R.string.nm_chat_in_progress)
    CircularProgressIndicator(
        modifier = modifier.size(12.dp).semantics { contentDescription = label },
        color = color,
        strokeWidth = 1.5.dp,
    )
}

/** Layout previews, with sample unread dots; these do not mutate the app's session stores. */
@Composable
private fun RunningIndicatorPreview(dark: Boolean) {
    MaterialTheme(colorScheme = if (dark) darkColorScheme() else lightColorScheme()) {
        val muted = MaterialTheme.colorScheme.onSurfaceVariant
        val urgent = MaterialTheme.colorScheme.error
        Column(
            Modifier.background(MaterialTheme.colorScheme.background).padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            for ((title, activity, unread) in listOf(
                Triple("Deploy check", ChatRowActivity(ChatActivityKind.NEEDS_APPROVAL, stepDetail = "Run rm -rf build"), false),
                Triple("Main chat", ChatRowActivity(ChatActivityKind.WORKING, stepDetail = "Searching 12306…"), false),
                Triple("Synced research", ChatRowActivity(ChatActivityKind.WORKING, stepDetail = "Opening docs", remoteDeviceName = "MacBook"), true),
                Triple("Completed reply", ChatRowActivity.Idle, true),
                Triple("Idle chat", ChatRowActivity.Idle, false),
            )) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(
                            title,
                            color = MaterialTheme.colorScheme.onBackground,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        ChatActivitySubtitle(activity, workingColor = muted, approvalColor = urgent)
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                        ChatActivityMark(activity, workingColor = muted, approvalColor = urgent)
                        if (unread) Box(Modifier.size(8.dp).background(urgent, CircleShape))
                    }
                }
            }
        }
    }
}

@Preview(name = "Chat activity, light", widthDp = 320)
@Composable
private fun ChatActivityLightPreview() = RunningIndicatorPreview(dark = false)

@Preview(name = "Chat activity, dark", widthDp = 320)
@Composable
private fun ChatActivityDarkPreview() = RunningIndicatorPreview(dark = true)
