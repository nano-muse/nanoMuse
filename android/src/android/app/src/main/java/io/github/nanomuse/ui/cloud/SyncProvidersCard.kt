package io.github.nanomuse.ui.cloud

import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.DeleteOutline
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import com.openminis.app.R
import io.github.nanomuse.cloud.NanoMuseCloud
import io.github.nanomuse.sync.ProviderSync
import io.github.nanomuse.ui.muse.MuseCaption
import io.github.nanomuse.ui.muse.MuseCard
import io.github.nanomuse.ui.muse.MuseGap
import io.github.nanomuse.ui.muse.MuseRow
import io.github.nanomuse.ui.muse.MuseRowDivider
import kotlinx.coroutines.launch

/**
 * Data controls → own-key API providers synced across the account's devices:
 * the independent toggle (AES-256-GCM encrypted at rest on nanoMuse Cloud), synced count,
 * and one-tap cloud deletion while keeping local providers intact.
 */
@Composable
fun SyncProvidersCard(signedIn: Boolean, onSignIn: () -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val enabled by ProviderSync.enabled.collectAsState()
    val count by ProviderSync.count.collectAsState()
    val unsupported by ProviderSync.unsupported.collectAsState()
    var busy by remember { mutableStateOf(false) }
    var confirmOff by remember { mutableStateOf(false) }
    var confirmDelete by remember { mutableStateOf(false) }
    var notice by remember { mutableStateOf<String?>(null) }
    var error by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(signedIn) {
        if (signedIn) runCatching { ProviderSync.refreshState(context) }
    }

    if (signedIn && unsupported) return

    fun performFlip(on: Boolean) {
        if (busy) return
        busy = true
        error = null
        scope.launch {
            try {
                ProviderSync.setEnabled(context, on)
                notice = context.getString(if (on) R.string.nm_psync_on_toast else R.string.nm_psync_off_toast)
            } catch (e: Exception) {
                error = NanoMuseCloud.describe(context, e)
            }
            busy = false
        }
    }

    fun requestFlip(on: Boolean) {
        if (!on && count > 0) {
            confirmOff = true
        } else {
            performFlip(on)
        }
    }

    val on = signedIn && enabled
    MuseCard {
        MuseRow(
            title = stringResource(R.string.nm_psync_title),
            chevron = false,
            onClick = { if (signedIn) requestFlip(!on) else onSignIn() },
            trailing = { Switch(checked = on, enabled = !busy && signedIn, onCheckedChange = { requestFlip(it) }) },
        )
    }
    MuseCaption(
        text = buildString {
            append(stringResource(R.string.nm_psync_caption))
            if (!signedIn) {
                append(' ').append(stringResource(R.string.nm_psync_sign_in))
            } else if (count > 0) {
                append(' ').append(stringResource(R.string.nm_psync_kept, count))
            }
        },
    )
    if (signedIn && count > 0) {
        MuseGap()
        MuseCard {
            MuseRow(
                title = stringResource(R.string.nm_psync_delete),
                icon = Icons.Outlined.DeleteOutline,
                titleColor = MaterialTheme.colorScheme.error,
                chevron = false,
                onClick = { if (!busy) confirmDelete = true },
            )
            MuseRowDivider(inset = 16.dp)
            Text(
                text = stringResource(R.string.nm_psync_delete_sub),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 10.dp),
            )
        }
    }
    notice?.let { MuseCaption(text = it) }
    error?.let {
        Text(
            text = it,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.error,
            modifier = Modifier.padding(horizontal = 32.dp, vertical = 8.dp),
        )
    }

    if (confirmOff) {
        AlertDialog(
            onDismissRequest = { confirmOff = false },
            title = { Text(stringResource(R.string.nm_psync_title)) },
            text = { Text(stringResource(R.string.nm_psync_off_confirm)) },
            confirmButton = {
                TextButton(
                    enabled = !busy,
                    onClick = {
                        confirmOff = false
                        performFlip(false)
                    },
                ) { Text(stringResource(R.string.nm_psync_turn_off), color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = {
                TextButton(onClick = { confirmOff = false }) { Text(stringResource(R.string.cancel)) }
            },
        )
    }

    if (confirmDelete) {
        AlertDialog(
            onDismissRequest = { confirmDelete = false },
            title = { Text(stringResource(R.string.nm_psync_delete)) },
            text = { Text(stringResource(R.string.nm_psync_delete_confirm)) },
            confirmButton = {
                TextButton(
                    enabled = !busy,
                    onClick = {
                        busy = true
                        scope.launch {
                            try {
                                ProviderSync.deleteSynced(context)
                                notice = context.getString(R.string.nm_psync_deleted)
                            } catch (e: Exception) {
                                error = NanoMuseCloud.describe(context, e)
                            }
                            busy = false
                            confirmDelete = false
                        }
                    },
                ) { Text(stringResource(R.string.delete), color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = {
                TextButton(onClick = { confirmDelete = false }) { Text(stringResource(R.string.cancel)) }
            },
        )
    }
}
