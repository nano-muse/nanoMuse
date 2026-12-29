package io.github.nanomuse.ui.cloud

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBars
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.ArrowUpward
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.openminis.app.R
import com.openminis.app.ui.chat.InputCircleButton
import com.openminis.app.ui.theme.ChatColors
import io.github.nanomuse.cloud.NanoMuseCloud
import io.github.nanomuse.hub.Device
import io.github.nanomuse.hub.DeviceConversations
import io.github.nanomuse.hub.Hub
import io.github.nanomuse.hub.HubStatus
import io.github.nanomuse.ui.chat.NM_CHAT_COMPOSER_BOTTOM_GAP
import io.github.nanomuse.ui.chat.NmChatBottomLayout
import io.github.nanomuse.ui.chat.rememberChatBackgroundColor
import io.github.nanomuse.ui.home.MuseTones
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

/**
 * Edge-to-edge host for a device conversation.
 *
 * The old panel drew the whole conversation inside an [androidx.compose.material3.AlertDialog]:
 * a 440dp scroll box, a single-line field and two buttons in the dialog slots. That
 * reads as a prompt, not as a conversation, so the chat now gets the main chat's
 * chrome instead — an overlay header the transcript slides under, and a composer
 * pill pinned to the bottom.
 *
 * Kept as a full-bleed [Dialog] so both entry points (the drawer's device chats and
 * the Devices page) can open it without threading a navigation route through.
 */
@Composable
internal fun DeviceChatOverlay(
    devices: List<Device>,
    chatId: String,
    onBack: () -> Unit,
) {
    Dialog(
        onDismissRequest = onBack,
        properties = DialogProperties(
            usePlatformDefaultWidth = false,
            decorFitsSystemWindows = false,
        ),
    ) {
        DeviceChatScreen(devices = devices, chatId = chatId, onBack = onBack)
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
internal fun DeviceChatScreen(
    devices: List<Device>,
    chatId: String,
    onBack: () -> Unit,
) {
    val context = LocalContext.current
    val account = NanoMuseCloud.account(context)?.accountId?.takeIf { it.isNotBlank() } ?: return
    val service = remember(context, account) { DeviceConversations.open(context, account) }
    val hubStatus by Hub.status.collectAsState()
    val scope = rememberCoroutineScope()

    var row by remember(account, chatId) { mutableStateOf<JSONObject?>(null) }
    val draft = remember(account, chatId) { DeviceChatDraft() }
    var events by remember(account, chatId) { mutableStateOf(emptyList<JSONObject>()) }
    var error by remember(account, chatId) { mutableStateOf(false) }
    var sending by remember(account, chatId) { mutableStateOf(false) }

    val chat = row
    val pendingTurn = chat?.let { DeviceConversations.pending(it) }
    val pending = pendingTurn != null
    val target = chat?.let { DeviceConversations.target(it, pendingTurn) }
    val device = devices.find { it.id == target }
    val online = device?.online == true && hubStatus == HubStatus.CONNECTED
    val deviceName = device?.name ?: pendingTurn?.optJSONObject("destination")?.optString("name")
        ?: chat?.optString("name").orEmpty()

    LaunchedEffect(service, chatId) {
        runCatching {
            withContext(Dispatchers.IO) {
                val fresh = service.list().firstOrNull { it.optString("id") == chatId }
                fresh to fresh?.optString("draft").orEmpty()
            }
        }.onSuccess { (fresh, saved) ->
            // A send or a settled row can land before this read; keep the newer one.
            if (row == null) row = fresh
            draft.load(saved)
        }.onFailure { error = true }
    }

    // Same 2.5s progress poll the panel used, only while a turn is still open. An
    // offline target makes refresh() return the locally stored row without asking the
    // device, so a reply already saved on this phone still appears before the next poll.
    LaunchedEffect(service, chatId, pending) {
        if (!pending) return@LaunchedEffect
        while (true) {
            runCatching { withContext(Dispatchers.IO) { service.refresh(chatId) } }
                .onSuccess { (fresh, progress) ->
                    row = fresh
                    events = progress
                }
            delay(2500)
        }
    }

    // Saving waits for the stored draft to arrive: run on the first frame, this effect would
    // write the empty initial field over the saved draft before the load came back.
    LaunchedEffect(service, chatId, draft.text) {
        delay(400)
        if (!draft.canSave) return@LaunchedEffect
        val text = draft.text
        runCatching { withContext(Dispatchers.IO) { service.saveDraft(chatId, text) } }
            .onFailure { error = true }
    }

    // The debounced save above is cancelled with the screen; flush the last edit on close.
    DisposableEffect(service, chatId, draft) {
        onDispose {
            draft.flushOnClose()?.let { text ->
                runCatching { service.saveDraft(chatId, text) }
            }
        }
    }

    fun send() {
        val text = draft.text
        if (text.isBlank()) return
        // Clear the field up front: send() returns when the device takes the prompt, and
        // even that is a round trip through the hub.
        draft.clearSubmitted()
        events = emptyList()
        sending = true
        scope.launch {
            error = false
            try {
                row = withContext(Dispatchers.IO) {
                    service.saveDraft(chatId, text)
                    service.send(chatId, text).also { service.clearDraftIfUnchanged(chatId, text) }
                }
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                // Give the text back unless something newer was typed meanwhile.
                draft.restore(text)
                error = true
            } finally {
                sending = false
            }
        }
    }

    fun stop() {
        scope.launch {
            error = false
            try {
                withContext(Dispatchers.IO) { service.stop(chatId) }
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                error = true
            }
        }
    }

    fun approve(approvalId: String, allow: Boolean) {
        scope.launch {
            error = false
            try {
                withContext(Dispatchers.IO) { service.approve(chatId, approvalId, allow) }
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                error = true
            }
        }
    }

    val maySend = chat != null && hubStatus == HubStatus.CONNECTED &&
        (draft.text.trimStart().startsWith("@") ||
            (online && "task.status" in device.actions &&
                DeviceConversations.turns(chat).none { !it.has("destination") && it.optString("error") == "context_lost" }))

    val background = rememberChatBackgroundColor()
    val listState = rememberLazyListState()
    var headerHeightPx by remember { mutableStateOf(0) }
    val headerHeight = with(LocalDensity.current) { headerHeightPx.toDp() }

    // reverseLayout puts index 0 at the bottom, so the newest turn stays pinned
    // without a scroll effect; events belong under the last turn.
    val feed = remember(row, events, pending) {
        buildList<DeviceChatRow> {
            if (pending) events.asReversed().forEach { add(DeviceChatRow.Event(it)) }
            row?.let { DeviceConversations.turns(it) }?.asReversed()?.forEach { add(DeviceChatRow.Turn(it)) }
        }
    }

    Scaffold(
        containerColor = background,
        contentWindowInsets = WindowInsets(0),
        topBar = {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .background(
                        Brush.verticalGradient(
                            0f to background.copy(alpha = 0.92f),
                            0.7f to background.copy(alpha = 0.55f),
                            1f to Color.Transparent,
                        )
                    )
                    .onGloballyPositioned { headerHeightPx = it.size.height },
            ) {
                TopAppBar(
                    windowInsets = WindowInsets.statusBars,
                    colors = TopAppBarDefaults.topAppBarColors(
                        containerColor = Color.Transparent,
                        scrolledContainerColor = Color.Transparent,
                    ),
                    navigationIcon = {
                        IconButton(onClick = onBack) {
                            Icon(
                                imageVector = Icons.AutoMirrored.Filled.ArrowBack,
                                contentDescription = stringResource(R.string.nm_back),
                                tint = ChatColors.primaryText,
                            )
                        }
                    },
                    title = {
                        Column {
                            Text(
                                text = deviceName.ifBlank { stringResource(R.string.nm_device_chats) },
                                style = MaterialTheme.typography.titleMedium,
                                color = ChatColors.primaryText,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            Text(
                                text = stringResource(
                                    if (online && pendingTurn?.optString("state") == "accepted") {
                                        R.string.nm_coding_working
                                    } else hubStatus.peerLabel(online)
                                ),
                                style = MaterialTheme.typography.labelSmall,
                                color = ChatColors.secondaryText,
                                maxLines = 1,
                            )
                        }
                    },
                )
            }
        },
    ) { padding ->
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(bottom = padding.calculateBottomPadding())
                .imePadding(),
        ) {
            NmChatBottomLayout(
                modifier = Modifier.fillMaxSize(),
                bottomInset = 0.dp,
                content = { bottomChromeHeight ->
                    LazyColumn(
                        state = listState,
                        modifier = Modifier.fillMaxSize(),
                        reverseLayout = true,
                        contentPadding = PaddingValues(
                            start = 16.dp,
                            end = 16.dp,
                            top = headerHeight + 12.dp,
                            bottom = bottomChromeHeight + 12.dp,
                        ),
                        verticalArrangement = Arrangement.spacedBy(14.dp),
                    ) {
                        items(feed) { item ->
                            when (item) {
                                is DeviceChatRow.Event -> DeviceEventLine(
                                    event = item.event,
                                    onApprove = { allow ->
                                        approve(item.event.optString("approval_id"), allow)
                                    },
                                )
                                is DeviceChatRow.Turn -> DeviceTurnRow(turn = item.turn)
                            }
                        }
                    }
                },
                bottomContent = {
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .navigationBarsPadding()
                            .padding(horizontal = 12.dp)
                            .padding(bottom = NM_CHAT_COMPOSER_BOTTOM_GAP),
                    ) {
                        if (error) {
                            Text(
                                text = stringResource(R.string.nm_hub_err_generic),
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.error,
                                modifier = Modifier.padding(start = 8.dp, bottom = 6.dp),
                            )
                        }
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .shadow(
                                    elevation = 4.dp,
                                    shape = RoundedCornerShape(26.dp),
                                    clip = false,
                                    ambientColor = Color.Black.copy(alpha = 0.06f),
                                    spotColor = Color.Black.copy(alpha = 0.12f),
                                )
                                .clip(RoundedCornerShape(26.dp))
                                .background(MuseTones.bubble)
                                .padding(start = 16.dp, end = 6.dp, top = 6.dp, bottom = 6.dp),
                            verticalAlignment = Alignment.Bottom,
                        ) {
                            Box(
                                modifier = Modifier
                                    .weight(1f)
                                    .padding(vertical = 8.dp),
                            ) {
                                if (draft.text.isEmpty()) {
                                    Text(
                                        text = stringResource(R.string.nm_coding_send_hint, deviceName),
                                        style = MaterialTheme.typography.bodyLarge,
                                        color = ChatColors.tertiaryText,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                    )
                                }
                                BasicTextField(
                                    value = draft.text,
                                    onValueChange = { draft.edit(it) },
                                    modifier = Modifier.fillMaxWidth(),
                                    textStyle = MaterialTheme.typography.bodyLarge.copy(color = ChatColors.primaryText),
                                    cursorBrush = SolidColor(MuseTones.action),
                                    maxLines = 6,
                                )
                            }
                            if (pending) {
                                InputCircleButton(onClick = { if (online) stop() }) {
                                    Icon(
                                        imageVector = Icons.Filled.Stop,
                                        contentDescription = stringResource(R.string.nm_coding_stop),
                                        tint = if (online) ChatColors.primaryText else ChatColors.disabledText,
                                        modifier = Modifier.size(20.dp),
                                    )
                                }
                            } else {
                                InputCircleButton(
                                    onClick = { if (maySend && !sending) send() },
                                ) {
                                    Icon(
                                        imageVector = Icons.Filled.ArrowUpward,
                                        contentDescription = stringResource(R.string.nm_coding_send),
                                        tint = if (maySend && draft.text.isNotBlank() && !sending) MuseTones.action else ChatColors.disabledText,
                                        modifier = Modifier.size(20.dp),
                                    )
                                }
                            }
                        }
                    }
                },
            )
        }
    }
}

private sealed interface DeviceChatRow {
    class Turn(val turn: JSONObject) : DeviceChatRow
    class Event(val event: JSONObject) : DeviceChatRow
}

/** One prompt and the device's reply, in the main chat's bubble grammar. */
@Composable
private fun DeviceTurnRow(turn: JSONObject) {
    Column(
        modifier = Modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        turn.optJSONObject("destination")?.let { destination ->
            Text(
                text = "${destination.optString("name")} · ${destination.optString("id").takeLast(6)}",
                style = MaterialTheme.typography.labelSmall,
                color = ChatColors.tertiaryText,
                modifier = Modifier.padding(start = 4.dp),
            )
        }
        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
            Text(
                text = turn.optString("text"),
                style = MaterialTheme.typography.bodyLarge,
                color = ChatColors.onUserBubble,
                modifier = Modifier
                    .widthIn(max = 300.dp)
                    .clip(RoundedCornerShape(18.dp))
                    .background(ChatColors.userBubble)
                    .padding(horizontal = 14.dp, vertical = 10.dp),
            )
        }
        val answer = turn.optString("answer")
        if (answer.isNotBlank()) {
            Text(
                text = answer,
                style = MaterialTheme.typography.bodyLarge,
                color = ChatColors.primaryText,
                modifier = Modifier
                    .widthIn(max = 320.dp)
                    .clip(RoundedCornerShape(18.dp))
                    .background(ChatColors.assistantBubble)
                    .padding(horizontal = 14.dp, vertical = 10.dp),
            )
        }
        turnStatus(turn)?.let { status ->
            Text(
                text = status,
                style = MaterialTheme.typography.labelMedium,
                color = ChatColors.secondaryText,
                modifier = Modifier.padding(start = 4.dp),
            )
        }
    }
}

@Composable
private fun turnStatus(turn: JSONObject): String? = when (turn.optString("state")) {
    "accepted" -> stringResource(R.string.nm_coding_working)
    "unknown" -> stringResource(R.string.nm_device_chat_uncertain)
    "interrupted" -> stringResource(R.string.nm_device_chat_interrupted)
    "cancelled" -> stringResource(R.string.nm_coding_stopped)
    "failed" -> stringResource(R.string.nm_coding_failed, turn.optString("error"))
    else -> null
}

/** A live step from the device, with the approval buttons inline when it asks. */
@Composable
private fun DeviceEventLine(event: JSONObject, onApprove: (Boolean) -> Unit) {
    val text = event.optString("text")
        .ifBlank { event.optString("summary") }
        .ifBlank { event.optString("preview") }
    Column(
        modifier = Modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Row(verticalAlignment = Alignment.Top) {
            Box(
                modifier = Modifier
                    .padding(top = 7.dp)
                    .size(5.dp)
                    .background(ChatColors.tertiaryText, CircleShape),
            )
            Spacer(Modifier.width(10.dp))
            Text(
                text = text,
                style = MaterialTheme.typography.bodyMedium,
                color = ChatColors.secondaryText,
            )
        }
        if (event.optString("stage") == "approval") {
            Row(
                modifier = Modifier.padding(start = 15.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                TextButton(onClick = { onApprove(true) }) {
                    Text(stringResource(R.string.nm_risk_allow_once))
                }
                TextButton(onClick = { onApprove(false) }) {
                    Text(stringResource(R.string.nm_risk_deny))
                }
            }
        }
    }
}
