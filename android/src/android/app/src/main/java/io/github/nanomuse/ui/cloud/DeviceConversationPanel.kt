package io.github.nanomuse.ui.cloud

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import com.openminis.app.R
import io.github.nanomuse.cloud.NanoMuseCloud
import io.github.nanomuse.hub.Device
import io.github.nanomuse.hub.DeviceConversations
import io.github.nanomuse.ui.home.DeviceChatStartDialog
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

/**
 * The device conversations on the hub: a list you open, not a dialog you read in.
 *
 * Opening a chat hands the id to [onOpenChat] so the caller can show the
 * full-screen [DeviceChatScreen]; this composable keeps only the list and the
 * "start a conversation" picker.
 */
@Composable
internal fun DeviceConversationPanel(
    devices: List<Device>,
    chatOpen: Boolean,
    onOpenChat: (String) -> Unit,
) {
    val context = LocalContext.current
    val account = NanoMuseCloud.account(context)?.accountId?.takeIf { it.isNotBlank() } ?: return
    val service = remember(context, account) { DeviceConversations.open(context, account) }
    val scope = rememberCoroutineScope()
    var rows by remember(account) { mutableStateOf(emptyList<JSONObject>()) }
    var error by remember(account) { mutableStateOf(false) }
    var choosingDevice by remember(account) { mutableStateOf(false) }

    // Refresh the first prompt shown in the list when the full-screen chat closes.
    LaunchedEffect(service, chatOpen) {
        if (chatOpen) return@LaunchedEffect
        runCatching { withContext(Dispatchers.IO) { service.list() } }
            .onSuccess { rows = it }
            .onFailure { error = true }
    }

    Text(stringResource(R.string.nm_device_chats), style = MaterialTheme.typography.titleMedium)
    TextButton(onClick = { choosingDevice = true }) {
        Text(stringResource(R.string.nm_device_chat_start))
    }
    rows.forEach { row ->
        TextButton(onClick = { onOpenChat(row.getString("id")) }) {
            val current = devices.find { it.id == row.optString("device") }
            val prompt = DeviceConversations.turns(row).firstOrNull()?.optString("text")?.take(48)
                ?: row.getString("id").take(8)
            Text(
                text = "${deviceConversationLabel(row, current)} · $prompt",
                color = deviceConversationColor(row.getString("device")),
            )
        }
    }
    if (error) {
        Text(stringResource(R.string.nm_hub_err_generic), color = MaterialTheme.colorScheme.error)
    }

    if (choosingDevice) DeviceChatStartDialog(
        devices = devices,
        onLocal = { choosingDevice = false },
        onDevice = { target: Device ->
            choosingDevice = false
            scope.launch {
                error = false
                try {
                    val row = withContext(Dispatchers.IO) { service.openOrCreate(target) }
                    onOpenChat(row.getString("id"))
                } catch (cancelled: kotlinx.coroutines.CancellationException) {
                    throw cancelled
                } catch (_: Exception) {
                    error = true
                }
            }
        },
        onDismiss = { choosingDevice = false },
        showLocal = false,
    )
}
