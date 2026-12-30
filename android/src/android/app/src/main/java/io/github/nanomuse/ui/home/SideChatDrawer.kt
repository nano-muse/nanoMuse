package io.github.nanomuse.ui.home

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding

import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Computer
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material.icons.outlined.Description
import androidx.compose.material.icons.outlined.Devices
import androidx.compose.material.icons.outlined.Edit
import androidx.compose.material.icons.outlined.Forum
import androidx.compose.material.icons.outlined.Home
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material.icons.outlined.Settings
import androidx.compose.material.icons.outlined.Smartphone
import androidx.compose.material.icons.outlined.Terminal
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LocalTextStyle
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.res.pluralStringResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import io.github.nanomuse.library.SpaceId
import io.github.nanomuse.ui.library.PinnedSpaces
import io.github.nanomuse.ui.library.SpaceIcon
import com.openminis.app.R
import com.openminis.app.data.db.ChatSessionEntity
import com.openminis.app.data.repository.ChatRepository
import com.openminis.app.service.SessionActivityTracker
import com.openminis.app.ui.theme.ChatColors
import io.github.nanomuse.chat.ChatRowActivity
import io.github.nanomuse.chat.protectedDrawerSessions
import io.github.nanomuse.chat.resolveChatRowActivity
import io.github.nanomuse.chat.sortSideChatsByActivity
import io.github.nanomuse.cloud.NanoMuseCloud
import io.github.nanomuse.feed.FeedFlow
import io.github.nanomuse.guard.RiskGate
import io.github.nanomuse.guard.SessionAccess
import io.github.nanomuse.hub.DeviceConversations
import io.github.nanomuse.hub.Hub
import io.github.nanomuse.hub.HubStatus
import io.github.nanomuse.sync.ConversationSync
import io.github.nanomuse.ui.chat.ChatActivityMark
import io.github.nanomuse.ui.chat.ChatActivitySubtitle
import io.github.nanomuse.ui.cloud.deviceConversationColor
import io.github.nanomuse.ui.cloud.deviceConversationLabel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.text.DateFormat
import java.util.Date

/**
 * Muse's chats drawer: the agent's name, the "main chat" row, then side chats by topic, with
 * search, settings and "new" along the bottom. The archive glyph beside the section title opens
 * the full OpenMinis session list (folders, groups, search, bulk actions) — nothing upstream is
 * lost, it just moved one tap away.
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun SideChatDrawer(
    pins: PinnedSpaces,
    showSpaceIcons: Boolean,
    onOpenSpace: (SpaceId) -> Unit,
    agentName: String,
    chatRepository: ChatRepository,
    mainSessionId: String?,
    currentSessionId: String?,
    currentDeviceChatId: String? = null,
    onOpenMain: () -> Unit,
    onOpenSession: (String) -> Unit,
    onOpenDeviceChat: (String) -> Unit = {},
    onNewChat: () -> Unit,
    onAllChats: () -> Unit = {},
    onSettings: () -> Unit,
    onSetMain: (String) -> Unit,
    onDeleteSession: ((String) -> Unit)? = null,
    onDeleteAllSideChats: ((List<String>) -> Unit)? = null,
    onSystemFiles: (() -> Unit)? = null,
    onDevices: (() -> Unit)? = null,
    onCoding: (() -> Unit)? = null,
) {
    val scope = rememberCoroutineScope()
    var renameTarget by remember { mutableStateOf<ChatSessionEntity?>(null) }
    var renameText by remember { mutableStateOf("") }
    var deleteTarget by remember { mutableStateOf<ChatSessionEntity?>(null) }
    var deleteAllConfirm by remember { mutableStateOf(false) }
    val sessions by chatRepository.observeSessions().collectAsState(initial = emptyList())
    // nanoMuse: the account's other devices, for the row under the main chat
    val hubStatus by Hub.status.collectAsState()
    val hubDevices by Hub.devices.collectAsState()
    val context = androidx.compose.ui.platform.LocalContext.current
    var query by remember { mutableStateOf("") }
    val accountId = NanoMuseCloud.account(context)?.accountId?.takeIf { it.isNotBlank() }
    var deviceChats by remember(accountId) { mutableStateOf(emptyList<JSONObject>()) }
    LaunchedEffect(accountId, currentDeviceChatId) {
        deviceChats = if (accountId == null) emptyList() else runCatching {
            withContext(Dispatchers.IO) { DeviceConversations.open(context, accountId).list() }
        }.getOrDefault(emptyList())
    }
    val drawerScope = rememberCoroutineScope()
    val visibleDeviceChats = remember(deviceChats, hubDevices, query, currentDeviceChatId) {
        deviceChats.filter { row ->
            val id = row.optString("id")
            val hasTurnsOrDraft = DeviceConversations.turns(row).isNotEmpty() || row.optString("draft").isNotBlank()
            if (!hasTurnsOrDraft && id != currentDeviceChatId) return@filter false
            val target = hubDevices.find { it.id == row.optString("device") }
            query.isBlank() || (target?.name ?: row.optString("name")).contains(query, ignoreCase = true)
        }
    }
    val othersOnline = remember(hubDevices) { hubDevices.count { it.online && it.kind != "web" && it.id != Hub.deviceId(context) } }
    // nanoMuse: computers whose runtime can show and steer coding agents (Cursor, Codex, Claude Code)
    val codingComputers = remember(hubDevices) {
        hubDevices.count { it.online && it.actions.contains("coding.sessions") && it.id != Hub.deviceId(context) }
    }
    val trackedGoals by remember(context) { io.github.nanomuse.goals.GoalStore.get(context).goals }.collectAsState()
    val goalSessionIds = remember(trackedGoals) { trackedGoals.mapNotNull { it.sessionId }.toSet() }
    val protected by SessionAccess.protected.collectAsState()
    val protectedSessions = remember(protected, trackedGoals) { protectedDrawerSessions(protected, trackedGoals) }
    // nanoMuse: live drawer activity aggregated once for all rows (local approvals, active turns,
    // per-session tool steps, and remote device presence from ConversationSync).
    val localWaitingSessions by RiskGate.waitingSessions.collectAsState()
    val localActiveSessions by SessionActivityTracker.activeSessions.collectAsState()
    val localSessionTools by SessionActivityTracker.sessionTools.collectAsState()
    val remoteWorking by ConversationSync.working.collectAsState()
    val nowSeconds by produceState(System.currentTimeMillis() / 1000, remoteWorking) {
        value = System.currentTimeMillis() / 1000
        if (remoteWorking.isEmpty()) return@produceState
        while (true) {
            delay(30_000)
            value = System.currentTimeMillis() / 1000
        }
    }
    val activities = remember(
        protectedSessions, localWaitingSessions, localActiveSessions, localSessionTools, remoteWorking, nowSeconds,
    ) {
        (localWaitingSessions + localActiveSessions + remoteWorking.keys).associateWith { id ->
            resolveChatRowActivity(
                sessionId = id,
                protectedSessions = protectedSessions,
                localWaitingSessions = localWaitingSessions,
                localActiveSessions = localActiveSessions,
                localSessionTools = localSessionTools,
                remoteWorking = remoteWorking,
                nowSeconds = nowSeconds,
            )
        }
    }
    fun activityFor(id: String?): ChatRowActivity = activities[id] ?: ChatRowActivity.Idle
    val mainActivity = activityFor(mainSessionId)
    // nanoMuse: a chat from another device of the account is the same chat here (contract C8) — no
    // badge per chat; the turns written elsewhere carry "From Pixel 8" in the bubble instead
    val sideChats = remember(sessions, mainSessionId, query, activities) {
        sortSideChatsByActivity(
            items = sessions
                .filter { it.id != mainSessionId }
                .filter { query.isBlank() || (it.title ?: "").contains(query, ignoreCase = true) },
            idOf = { it.id },
            pinnedAtOf = { it.pinnedAt },
            updatedAtOf = { it.updatedAt },
            activityOf = ::activityFor,
        )
    }
    // #959: bulk "Delete all side chats" must never wipe tracked goal sessions.
    val deletableSideChatIds = remember(sideChats, goalSessionIds) {
        sideChats.map { it.id }.filterNot { it in goalSessionIds }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(ChatColors.background)
            .statusBarsPadding()
            .navigationBarsPadding(),
    ) {
        // nanoMuse: Muse's drawer voice: the agent name big and plain, rows in
        // quiet pills, everything monochrome.
        val nmDark = ChatColors.isDark
        val nmRowSelected = if (nmDark) Color.White.copy(alpha = 0.09f) else Color.Black.copy(alpha = 0.06f)
        val nmInk = ChatColors.primaryText
        val nmMuted = ChatColors.secondaryText
        Text(
            text = agentName,
            fontSize = 28.sp,
            fontWeight = FontWeight.Bold,
            color = nmInk,
            modifier = Modifier.padding(start = 20.dp, top = 22.dp, end = 20.dp, bottom = 18.dp),
        )

        // Main chat row — selected when it is what the chat tab shows.
        val mainSelected = currentSessionId == null || currentSessionId == mainSessionId
        Row(
            verticalAlignment = Alignment.CenterVertically,
            modifier = Modifier
                .padding(horizontal = 12.dp)
                .fillMaxWidth()
                .clip(RoundedCornerShape(12.dp))
                .background(if (mainSelected) nmRowSelected else Color.Transparent)
                .clickable(onClick = onOpenMain)
                .padding(horizontal = 14.dp, vertical = 13.dp),
        ) {
            Icon(Icons.Outlined.Home, contentDescription = null, modifier = Modifier.size(22.dp), tint = nmInk)
            Spacer(Modifier.size(14.dp))
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = stringResource(R.string.nm_drawer_main_chat),
                    fontSize = 16.sp,
                    fontWeight = FontWeight.Medium,
                    color = nmInk,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                ChatActivitySubtitle(
                    activity = mainActivity,
                    workingColor = nmMuted,
                    approvalColor = MaterialTheme.colorScheme.error,
                )
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                ChatActivityMark(
                    activity = mainActivity,
                    workingColor = nmMuted,
                    approvalColor = MaterialTheme.colorScheme.error,
                )
                io.github.nanomuse.ui.chat.UnreadReplyDot(mainSessionId)
            }
        }

        // nanoMuse: Devices — the account's other Muses, one tap away like a chat (docs/every-device.md)
        if (onDevices != null) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier
                    .padding(horizontal = 12.dp)
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(12.dp))
                    .clickable(onClick = onDevices)
                    .padding(horizontal = 14.dp, vertical = 13.dp),
            ) {
                Icon(Icons.Outlined.Devices, contentDescription = null, modifier = Modifier.size(22.dp), tint = nmInk)
                Spacer(Modifier.size(14.dp))
                Text(
                    text = stringResource(R.string.nm_devices_title),
                    fontSize = 16.sp,
                    fontWeight = FontWeight.Medium,
                    color = nmInk,
                    modifier = Modifier.weight(1f),
                )
                Text(
                    text = when {
                        hubStatus != HubStatus.CONNECTED -> stringResource(hubStatus.label)
                        othersOnline == 0 -> stringResource(R.string.nm_hub_service_alone_short)
                        else -> pluralStringResource(R.plurals.nm_hub_service_devices, othersOnline, othersOnline)
                    },
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                    fontSize = 13.sp,
                    color = nmMuted,
                )
            }
        }

        // nanoMuse: Coding — the coding agents on the account's computers, shown once one is online
        if (onCoding != null && codingComputers > 0) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier
                    .padding(horizontal = 12.dp)
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(12.dp))
                    .clickable(onClick = onCoding)
                    .padding(horizontal = 14.dp, vertical = 13.dp),
            ) {
                Icon(Icons.Outlined.Terminal, contentDescription = null, modifier = Modifier.size(22.dp), tint = nmInk)
                Spacer(Modifier.size(14.dp))
                Text(
                    text = stringResource(R.string.nm_coding_title),
                    fontSize = 16.sp,
                    fontWeight = FontWeight.Medium,
                    color = nmInk,
                    modifier = Modifier.weight(1f),
                )
                Text(
                    text = codingComputers.toString(),
                    fontSize = 13.sp,
                    color = nmMuted,
                )
            }
        }

        if (visibleDeviceChats.isNotEmpty()) {
            Text(
                text = stringResource(R.string.nm_device_chats).uppercase(),
                fontSize = 12.sp,
                fontWeight = FontWeight.SemiBold,
                letterSpacing = 1.sp,
                color = nmMuted,
                modifier = Modifier.padding(start = 26.dp, end = 12.dp, top = 14.dp, bottom = 4.dp),
            )
            Column(Modifier.heightIn(max = 200.dp).fillMaxWidth().verticalScroll(rememberScrollState())) {
                visibleDeviceChats.forEach { row ->
                    val id = row.getString("id")
                    val deviceId = row.getString("device")
                    val target = hubDevices.find { it.id == deviceId }
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        modifier = Modifier
                            .padding(horizontal = 12.dp, vertical = 1.dp)
                            .fillMaxWidth()
                            .clip(RoundedCornerShape(12.dp))
                            .background(if (id == currentDeviceChatId) nmRowSelected else Color.Transparent)
                            .clickable { onOpenDeviceChat(id) }
                            .padding(horizontal = 14.dp, vertical = 10.dp),
                    ) {
                        Icon(
                            imageVector = if ((target?.kind ?: row.optString("kind")) == "phone") {
                                Icons.Outlined.Smartphone
                            } else {
                                Icons.Outlined.Computer
                            },
                            contentDescription = null,
                            tint = deviceConversationColor(deviceId),
                            modifier = Modifier.padding(end = 10.dp).size(18.dp),
                        )
                        val firstSnippet = DeviceConversations.turns(row).firstOrNull()?.optString("text")?.trim()?.take(40).orEmpty()
                        val statusLabel = stringResource(hubStatus.peerLabel(target?.online == true))
                        Column(Modifier.weight(1f)) {
                            Text(
                                text = "${target?.name ?: row.getString("name")} · ${deviceId.takeLast(6)}",
                                fontSize = 14.sp,
                                color = deviceConversationColor(deviceId),
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                            Text(
                                text = if (firstSnippet.isNotEmpty()) "$statusLabel · $firstSnippet" else statusLabel,
                                fontSize = 12.sp,
                                color = nmMuted,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        if (accountId != null) {
                            IconButton(
                                onClick = {
                                    drawerScope.launch {
                                        runCatching {
                                            withContext(Dispatchers.IO) {
                                                DeviceConversations.open(context, accountId).delete(id)
                                            }
                                            deviceChats = deviceChats.filterNot { it.optString("id") == id }
                                        }
                                    }
                                },
                                modifier = Modifier.size(32.dp),
                            ) {
                                Icon(
                                    imageVector = Icons.Outlined.Delete,
                                    contentDescription = stringResource(R.string.common_delete),
                                    tint = nmMuted,
                                    modifier = Modifier.size(16.dp),
                                )
                            }
                        }
                    }
                }
            }
        }

        Row(
            verticalAlignment = Alignment.CenterVertically,
            modifier = Modifier.padding(start = 26.dp, end = 12.dp, top = 14.dp, bottom = 4.dp),
        ) {
            Text(
                text = stringResource(R.string.nm_drawer_side_chats).uppercase(),
                fontSize = 12.sp,
                fontWeight = FontWeight.SemiBold,
                letterSpacing = 1.sp,
                color = nmMuted,
                modifier = Modifier.weight(1f),
            )
            if (deletableSideChatIds.size >= 2 && query.isBlank()) {
                Text(
                    text = stringResource(R.string.nm_drawer_delete_all_side),
                    fontSize = 12.sp,
                    color = nmMuted,
                    modifier = Modifier
                        .clip(RoundedCornerShape(8.dp))
                        .clickable { deleteAllConfirm = true }
                        .padding(horizontal = 8.dp, vertical = 4.dp),
                )
            }
        }

        val hidden by ConversationSync.hidden.collectAsState()
        val feed by FeedFlow.hidden.collectAsState()
        val spaces = remember(pins.items, hidden, feed, query) {
            pins.items.filter {
                it.sessionId !in hidden && it.sessionId !in feed &&
                    (query.isBlank() || it.name.contains(query, ignoreCase = true))
            }
        }
        val names = remember(spaces) { spaces.groupingBy { it.name }.eachCount() }
        val sessionById = remember(sessions) { sessions.associateBy { it.id } }
        if (sideChats.isEmpty() && visibleDeviceChats.isEmpty() && spaces.isEmpty()) {
            Column(
                modifier = Modifier.weight(1f).fillMaxWidth().padding(horizontal = 32.dp),
                verticalArrangement = Arrangement.Center,
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Icon(
                    Icons.Outlined.Forum,
                    contentDescription = null,
                    tint = nmMuted,
                    modifier = Modifier.size(30.dp),
                )
                Spacer(Modifier.height(10.dp))
                Text(
                    text = stringResource(R.string.nm_drawer_empty_title),
                    fontSize = 17.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = nmInk,
                )
                Spacer(Modifier.height(4.dp))
                Text(
                    text = stringResource(R.string.nm_drawer_empty_body),
                    fontSize = 13.sp,
                    color = nmMuted,
                    textAlign = TextAlign.Center,
                )
            }
        } else {
            LazyColumn(modifier = Modifier.weight(1f).fillMaxWidth(), contentPadding = androidx.compose.foundation.layout.PaddingValues(vertical = 4.dp)) {
                items(spaces, key = { "space/${it.sessionId}/${it.name}" }) { id ->
                    var menu by remember(pins) { mutableStateOf(false) }
                    val source = sessionById[id.sessionId]
                    Box {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(12.dp),
                            modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp)
                                .combinedClickable(onClick = { onOpenSpace(id) }, onLongClick = { menu = true })
                                .padding(horizontal = 26.dp, vertical = 8.dp),
                        ) {
                            SpaceIcon(id, pins.account, 30.dp, visible = showSpaceIcons && source != null)
                            Column(Modifier.weight(1f)) {
                                Text(id.name, color = nmInk, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                if (names[id.name] != 1 && id.sessionId !in protectedSessions) {
                                    source?.title?.takeIf { it.isNotBlank() }?.let {
                                        Text(it, color = nmMuted, fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                    }
                                }
                            }
                        }
                        DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                            DropdownMenuItem(
                                text = { Text(stringResource(R.string.nm_space_unpin)) },
                                onClick = { menu = false; pins.change(id, false) },
                            )
                        }
                    }
                }
                items(sideChats, key = { it.id }) { session ->
                    SideChatRow(
                        session = session,
                        activity = activityFor(session.id),
                        selected = session.id == currentSessionId,
                        selectedFill = nmRowSelected,
                        ink = nmInk,
                        muted = nmMuted,
                        onClick = { onOpenSession(session.id) },
                        onSetMain = { onSetMain(session.id) },
                        onRename = {
                            renameTarget = session
                            renameText = session.title.orEmpty()
                        },
                        onDelete = { deleteTarget = session },
                    )
                }
            }
        }

        // Bottom strip: settings · search · new, Muse's circular buttons round a search pill.
        Row(
            verticalAlignment = Alignment.CenterVertically,
            modifier = Modifier
                .fillMaxWidth()
                .padding(start = 12.dp, end = 12.dp, bottom = 10.dp, top = 6.dp),
        ) {
            Box(
                modifier = Modifier
                    .size(44.dp)
                    .clip(CircleShape)
                    .background(nmRowSelected)
                    .clickable(onClick = onSettings),
                contentAlignment = Alignment.Center,
            ) {
                Icon(Icons.Outlined.Settings, contentDescription = stringResource(R.string.nm_drawer_settings), tint = nmInk, modifier = Modifier.size(22.dp))
            }
            if (onSystemFiles != null) {
                Spacer(Modifier.size(8.dp))
                Box(
                    modifier = Modifier
                        .size(44.dp)
                        .clip(CircleShape)
                        .background(nmRowSelected)
                        .clickable(onClick = onSystemFiles),
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(Icons.Outlined.Description, contentDescription = stringResource(R.string.nm_sysfiles_title), tint = nmInk, modifier = Modifier.size(22.dp))
                }
            }
            Spacer(Modifier.size(8.dp))
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier
                    .weight(1f)
                    .height(44.dp)
                    .clip(CircleShape)
                    .background(nmRowSelected)
                    .padding(horizontal = 14.dp),
            ) {
                Icon(Icons.Outlined.Search, contentDescription = null, tint = nmMuted, modifier = Modifier.size(18.dp))
                Spacer(Modifier.size(8.dp))
                Box(Modifier.weight(1f)) {
                    if (query.isEmpty()) {
                        Text(
                            stringResource(R.string.nm_drawer_search),
                            color = nmMuted,
                            fontSize = 15.sp,
                        )
                    }
                    BasicTextField(
                        value = query,
                        onValueChange = { query = it },
                        singleLine = true,
                        textStyle = LocalTextStyle.current.copy(color = nmInk, fontSize = 15.sp),
                        cursorBrush = SolidColor(nmInk),
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
            }
            Spacer(Modifier.size(8.dp))
            Box(
                modifier = Modifier
                    .size(44.dp)
                    .clip(CircleShape)
                    .background(nmRowSelected)
                    .clickable(onClick = onNewChat),
                contentAlignment = Alignment.Center,
            ) {
                Icon(Icons.Outlined.Edit, contentDescription = stringResource(R.string.nm_drawer_new_chat), tint = nmInk, modifier = Modifier.size(22.dp))
            }
        }
    }

    renameTarget?.let { target ->
        AlertDialog(
            onDismissRequest = { renameTarget = null },
            title = { Text(stringResource(R.string.nm_chat_menu_rename)) },
            text = {
                OutlinedTextField(
                    value = renameText,
                    onValueChange = { renameText = it },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        val trimmed = renameText.trim()
                        renameTarget = null
                        if (trimmed.isNotEmpty()) {
                            scope.launch(Dispatchers.IO) {
                                chatRepository.updateSessionTitle(target.id, trimmed)
                            }
                        }
                    },
                ) { Text(stringResource(android.R.string.ok)) }
            },
            dismissButton = {
                TextButton(onClick = { renameTarget = null }) { Text(stringResource(android.R.string.cancel)) }
            },
        )
    }

    deleteTarget?.let { target ->
        AlertDialog(
            onDismissRequest = { deleteTarget = null },
            title = { Text(stringResource(R.string.delete)) },
            text = {
                Text(target.title?.takeIf { it.isNotBlank() } ?: stringResource(R.string.nm_drawer_untitled))
            },
            confirmButton = {
                TextButton(
                    onClick = {
                        val id = target.id
                        deleteTarget = null
                        if (onDeleteSession != null) {
                            onDeleteSession(id)
                        } else {
                            scope.launch(Dispatchers.IO) {
                                chatRepository.deleteSession(id)
                            }
                        }
                    },
                ) { Text(stringResource(R.string.delete), color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = {
                TextButton(onClick = { deleteTarget = null }) { Text(stringResource(android.R.string.cancel)) }
            },
        )
    }

    if (deleteAllConfirm) {
        val ids = deletableSideChatIds
        AlertDialog(
            onDismissRequest = { deleteAllConfirm = false },
            title = { Text(stringResource(R.string.nm_drawer_delete_all_side_title)) },
            text = { Text(stringResource(R.string.nm_drawer_delete_all_side_confirm, ids.size)) },
            confirmButton = {
                TextButton(
                    onClick = {
                        deleteAllConfirm = false
                        if (ids.isEmpty()) return@TextButton
                        if (onDeleteAllSideChats != null) {
                            onDeleteAllSideChats(ids)
                        } else {
                            scope.launch(Dispatchers.IO) {
                                for (id in ids) chatRepository.deleteSession(id)
                            }
                        }
                    },
                ) { Text(stringResource(R.string.delete), color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = {
                TextButton(onClick = { deleteAllConfirm = false }) { Text(stringResource(android.R.string.cancel)) }
            },
        )
    }
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun SideChatRow(
    session: ChatSessionEntity,
    activity: ChatRowActivity,
    selected: Boolean,
    selectedFill: androidx.compose.ui.graphics.Color,
    ink: androidx.compose.ui.graphics.Color,
    muted: androidx.compose.ui.graphics.Color,
    onClick: () -> Unit,
    onSetMain: () -> Unit,
    onRename: () -> Unit,
    onDelete: () -> Unit,
) {
    var menu by remember { mutableStateOf(false) }
    Box {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            modifier = Modifier
                .padding(horizontal = 12.dp, vertical = 1.dp)
                .fillMaxWidth()
                .clip(RoundedCornerShape(12.dp))
                .background(if (selected) selectedFill else Color.Transparent)
                .combinedClickable(onClick = onClick, onLongClick = { menu = true })
                .padding(horizontal = 14.dp, vertical = 11.dp),
        ) {
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = session.title?.takeIf { it.isNotBlank() } ?: stringResource(R.string.nm_drawer_untitled),
                    fontSize = 15.sp,
                    color = ink,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                ChatActivitySubtitle(
                    activity = activity,
                    workingColor = muted,
                    approvalColor = MaterialTheme.colorScheme.error,
                )
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                ChatActivityMark(
                    activity = activity,
                    workingColor = muted,
                    approvalColor = MaterialTheme.colorScheme.error,
                )
                io.github.nanomuse.ui.chat.UnreadReplyDot(session.id)
            }
            Spacer(Modifier.size(10.dp))
            Text(
                text = relativeDay(androidx.compose.ui.platform.LocalContext.current, session.updatedAt),
                fontSize = 12.sp,
                color = muted,
            )
        }
        DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
            DropdownMenuItem(
                text = { Text(stringResource(R.string.nm_drawer_set_main)) },
                onClick = { menu = false; onSetMain() },
            )
            DropdownMenuItem(
                text = { Text(stringResource(R.string.nm_chat_menu_rename)) },
                leadingIcon = { Icon(Icons.Outlined.Edit, contentDescription = null, modifier = Modifier.size(18.dp)) },
                onClick = { menu = false; onRename() },
            )
            DropdownMenuItem(
                text = { Text(stringResource(R.string.delete), color = MaterialTheme.colorScheme.error) },
                leadingIcon = { Icon(Icons.Outlined.Delete, contentDescription = null, tint = MaterialTheme.colorScheme.error, modifier = Modifier.size(18.dp)) },
                onClick = { menu = false; onDelete() },
            )
        }
    }
}

internal fun relativeDay(context: android.content.Context, ms: Long): String {
    val now = System.currentTimeMillis()
    val diff = now - ms
    return when {
        diff < 60_000L -> context.getString(R.string.nm_time_just_now)
        android.text.format.DateUtils.isToday(ms) -> DateFormat.getTimeInstance(DateFormat.SHORT).format(Date(ms))
        diff < 7L * 24 * 3600_000L -> java.text.SimpleDateFormat("EEE", java.util.Locale.getDefault()).format(Date(ms))
        else -> DateFormat.getDateInstance(DateFormat.SHORT).format(Date(ms))
    }
}
