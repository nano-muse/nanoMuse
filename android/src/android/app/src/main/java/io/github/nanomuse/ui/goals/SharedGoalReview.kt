package io.github.nanomuse.ui.goals

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.openminis.app.R
import io.github.nanomuse.sync.ActivitySync
import io.github.nanomuse.sync.ProposalNotice
import io.github.nanomuse.sync.SharedGoal
import kotlinx.coroutines.launch

@Composable
private fun SharedGoal.statusLabel(): String = when {
    decision.isNotEmpty() -> stringResource(R.string.nm_goal_decision_waiting, deviceName)
    pending -> stringResource(R.string.nm_goal_proposal)
    plan.status in listOf("done", "completed") -> stringResource(R.string.nm_goal_status_done)
    plan.status == "paused" -> stringResource(R.string.nm_goal_status_paused)
    plan.status == "active" -> stringResource(R.string.nm_goals_tracking)
    else -> plan.status
}

@Composable
internal fun SharedGoalRow(goal: SharedGoal, open: () -> Unit) {
    Column(Modifier.fillMaxWidth().clickable(role = Role.Button, onClick = open).padding(horizontal = 20.dp, vertical = 10.dp)) {
        Text(goal.plan.title, style = MaterialTheme.typography.titleMedium)
        Text(stringResource(R.string.nm_sync_from, goal.deviceName), style = MaterialTheme.typography.bodySmall)
        Text(goal.statusLabel(), color = if (goal.pending) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
            style = MaterialTheme.typography.bodyMedium)
    }
}

/** The compact Goals tab and the wide chat layout handle the same notification route.
 * On cold start keep it until the current account has a snapshot, never an unverified dialog. */
@Composable
internal fun SharedGoalDialogs(selected: SharedGoal? = null, clearSelection: () -> Unit = {}) {
    val requested by ProposalNotice.requested.collectAsState()
    val route = requested
    if (route == null && selected == null) return
    val activity by ActivitySync.view.collectAsState()
    val context = LocalContext.current
    LaunchedEffect(route) { if (route != null) ActivitySync.syncSoon(context, "goals") }
    val goal = if (route != null) activity.pendingProposal(route) else selected?.takeIf { it in activity.goals }
    fun dismiss() {
        clearSelection()
        if (route != null) ProposalNotice.requested.compareAndSet(route, null)
    }
    when {
        goal != null -> key(goal) { SharedGoalReview(goal) { dismiss() } }
        route == null || activity.goalsAvailable -> LaunchedEffect(route, selected) { dismiss() }
    }
}

/** A review captures one exact revision. A replacement never silently changes the buttons'
 * target while the person is reading. Neither action grants permission to use a tool. */
@Composable
private fun SharedGoalReview(goal: SharedGoal, dismiss: () -> Unit) {
    val scope = rememberCoroutineScope()
    var busy by remember(goal) { mutableStateOf(false) }
    var failed by remember(goal) { mutableStateOf(false) }
    fun decide(accept: Boolean) {
        if (busy) return
        busy = true
        scope.launch {
            try {
                ActivitySync.decide(goal, accept)
                dismiss()
            } catch (_: Exception) {
                failed = true
            } finally {
                busy = false
            }
        }
    }
    AlertDialog(
        onDismissRequest = dismiss,
        title = { Text(stringResource(R.string.nm_sync_from, goal.deviceName)) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                Text(goal.plan.title, style = MaterialTheme.typography.titleMedium)
                if (!goal.pending) Text(goal.statusLabel())
                goal.plan.steps.forEachIndexed { i, step ->
                    val status = when (step.status) {
                        "done", "completed" -> stringResource(R.string.nm_goal_status_done)
                        "pending", "todo" -> ""
                        else -> step.status
                    }
                    Text("${i + 1}. ${step.title}" + if (status.isEmpty()) "" else " · $status", modifier = Modifier.padding(top = 4.dp))
                }
                goal.proposal?.let { plan ->
                    Text(stringResource(R.string.nm_goal_proposal), style = MaterialTheme.typography.titleMedium,
                        modifier = Modifier.padding(top = 16.dp).semantics { heading() })
                    if (plan.reason.isNotBlank()) Text(plan.reason)
                    plan.steps.forEachIndexed { i, text -> Text("${i + 1}. $text", modifier = Modifier.padding(top = 4.dp)) }
                }
                if (failed) Text(stringResource(R.string.nm_activity_sync_error), color = MaterialTheme.colorScheme.error)
            }
        },
        confirmButton = {
            if (goal.pending) {
                TextButton(enabled = !busy, onClick = { decide(true) }) { Text(stringResource(R.string.nm_goal_accept)) }
            } else {
                TextButton(onClick = dismiss) { Text(stringResource(R.string.nm_table_close)) }
            }
        },
        dismissButton = {
            if (goal.pending) TextButton(enabled = !busy, onClick = { decide(false) }) {
                Text(stringResource(R.string.nm_goal_reject), color = MaterialTheme.colorScheme.error)
            }
        },
    )
}
