package io.github.nanomuse.ui.storage

import android.text.format.Formatter
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import com.openminis.app.R
import com.openminis.app.data.db.ChatDao
import com.openminis.app.ui.components.MinisTextButton
import com.openminis.app.ui.settings.SettingsRow
import com.openminis.app.ui.settings.SettingsScaffold
import io.github.nanomuse.guard.SessionAccess
import io.github.nanomuse.storage.SessionSpace
import io.github.nanomuse.storage.SessionStorage
import io.github.nanomuse.storage.StorageAccess
import io.github.nanomuse.storage.StorageChat
import io.github.nanomuse.ui.home.MuseTones
import kotlinx.coroutines.launch

@Composable
internal fun storageSize(bytes: Long?, loading: Boolean): String = when {
    loading -> stringResource(R.string.filepreview_loading)
    bytes == null -> stringResource(R.string.backup_info_unknown)
    else -> Formatter.formatFileSize(LocalContext.current, bytes)
}

@Composable
internal fun SelectActions(count: Int?, start: () -> Unit, cancel: () -> Unit, confirm: () -> Unit) {
    if (count == null) {
        MinisTextButton(onClick = start) { Text(stringResource(R.string.sessionlist_select_action)) }
    } else {
        IconButton(onClick = cancel) {
            Icon(Icons.Default.Close, stringResource(R.string.common_cancel))
        }
        IconButton(onClick = confirm, enabled = count > 0) {
            Icon(Icons.Default.Delete, stringResource(R.string.delete))
        }
    }
}

@Composable
internal fun ConfirmStorageDelete(
    names: List<String>,
    clearChats: Boolean = false,
    onCancel: () -> Unit,
    onConfirm: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onCancel,
        title = {
            Text(
                if (names.size > 1) stringResource(R.string.sessionlist_n_selected, names.size)
                else if (clearChats) stringResource(R.string.storage_clear_confirm_title)
                else stringResource(R.string.filebrowser_delete_title, names.single()),
            )
        },
        text = {
            val warning = stringResource(
                if (clearChats) R.string.nm_storage_clear_chats else R.string.nm_storage_delete_items,
            )
            LazyColumn(Modifier.heightIn(max = 300.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                item { Text(warning) }
                if (clearChats || names.size > 1) items(names.size) { Text(names[it]) }
            }
        },
        confirmButton = {
            MinisTextButton(onClick = onConfirm) {
                Text(stringResource(R.string.delete), color = MaterialTheme.colorScheme.error)
            }
        },
        dismissButton = {
            MinisTextButton(onClick = onCancel) { Text(stringResource(R.string.common_cancel)) }
        },
    )
}

@Composable
internal fun ClearChats(
    chats: List<StorageChat>,
    chatDao: ChatDao,
    storage: SessionStorage,
    access: StorageAccess,
    cancel: () -> Unit,
    reload: () -> Unit,
) {
    var clearing by remember { mutableStateOf(false) }
    var failed by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    if (clearing || failed) {
        AlertDialog(
            onDismissRequest = { if (failed) reload() },
            text = {
                Text(stringResource(if (failed) R.string.nm_storage_delete_failed else R.string.storage_clearing_status))
            },
            confirmButton = {
                if (failed) MinisTextButton(onClick = reload) { Text(stringResource(R.string.ok)) }
            },
        )
        return
    }
    val fallback = stringResource(R.string.move_to_sheet_untitled)
    ConfirmStorageDelete(
        names = chats.map { it.title ?: fallback },
        clearChats = true,
        onCancel = cancel,
        onConfirm = {
            if (!clearing) {
                clearing = true
                scope.launch {
                    val ids = chats.map { it.id }.toSet()
                    val owned = access.owned()
                    if (owned != null && owned.containsAll(ids) &&
                        storage.clear(ids, { access.verifiedMedia(chatDao, ids) }, access::available)
                    ) {
                        reload()
                    } else {
                        failed = true
                    }
                }
            }
        },
    )
}

@Composable
internal fun StorageChatList(
    chatDao: ChatDao,
    onBack: () -> Unit,
    onSessionClick: (String) -> Unit,
    overview: @Composable (String, String, String) -> Unit,
) {
    val context = LocalContext.current
    val storage = remember(context) { SessionStorage(context.filesDir) }
    val access = remember(context) { StorageAccess(context.applicationContext) }
    val protected by SessionAccess.protected.collectAsState()
    var revision by remember { mutableIntStateOf(0) }
    var chats by remember(revision) { mutableStateOf<List<StorageChat>?>(null) }
    var failed by remember(revision) { mutableStateOf(false) }
    var shell by remember { mutableStateOf<Long?>(null) }
    var database by remember { mutableStateOf<Long?>(null) }
    var shellLoading by remember { mutableStateOf(true) }
    var databaseLoading by remember { mutableStateOf(true) }
    val sizes = remember(revision) { mutableStateMapOf<String, SessionSpace>() }
    var selection by remember(revision, protected) { mutableStateOf<Set<String>?>(null) }
    var pending by remember(revision, protected) { mutableStateOf<List<StorageChat>?>(null) }

    LaunchedEffect(storage) {
        shell = storage.shellBytes()
        shellLoading = false
    }
    LaunchedEffect(storage) {
        database = storage.databaseBytes(context.getDatabasePath("minis.db"))
        databaseLoading = false
    }
    LaunchedEffect(revision, chatDao) {
        val rows = access.chats(chatDao)
        if (rows == null) {
            failed = true
            return@LaunchedEffect
        }
        chats = rows
        storage.scan(rows.map { it.id }.toSet()) { id, size -> sizes[id] = size }
        chats = rows.sortedByDescending { sizes[it.id]?.total }
    }

    val rows = chats.orEmpty()
    val measuring = !failed && (chats == null || sizes.size < rows.size)
    val total = if (failed || measuring || sizes.values.any { it.total == null }) null
    else sizes.values.sumOf { it.total ?: 0L }
    val shellLabel = storageSize(shell, shellLoading)
    val dbLabel = storageSize(database, databaseLoading)
    val sessionsLabel = storageSize(total, measuring)
    val leave = { if (selection == null) onBack() else selection = null }
    BackHandler(enabled = selection != null, onBack = leave)
    SettingsScaffold(
        title = selection?.let { stringResource(R.string.sessionlist_n_selected, it.size) }
            ?: stringResource(R.string.storage_title),
        onBack = leave,
        scrollable = false,
        actions = {
            if (rows.isNotEmpty()) SelectActions(
                count = selection?.size,
                start = { selection = emptySet() },
                cancel = { selection = null },
                confirm = { pending = rows.filter { it.id in selection.orEmpty() } },
            )
        },
    ) {
        LazyColumn(contentPadding = PaddingValues(bottom = 24.dp)) {
            item {
                overview(shellLabel, dbLabel, sessionsLabel)
                Text(
                    stringResource(R.string.storage_section_sessions),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(start = 32.dp, end = 32.dp, top = 24.dp, bottom = 8.dp),
                )
                when {
                    failed -> MinisTextButton(onClick = { revision++ }, modifier = Modifier.padding(horizontal = 24.dp)) {
                        Text(stringResource(R.string.chat_longpress_retry))
                    }
                    chats == null -> LinearProgressIndicator(Modifier.fillMaxWidth().padding(horizontal = 16.dp))
                    rows.isEmpty() -> Text(stringResource(R.string.storage_no_sessions), Modifier.padding(horizontal = 32.dp))
                }
            }
            itemsIndexed(rows, key = { _, chat -> chat.id }) { index, chat ->
                val size = sizes[chat.id]
                val selected = selection
                val locked = chat.id in protected
                Box(Modifier.padding(horizontal = 16.dp).background(MuseTones.surface)) {
                    SettingsRow(
                        title = if (locked) stringResource(R.string.nm_session_protected)
                            else chat.title ?: stringResource(R.string.move_to_sheet_untitled),
                        onClick = when {
                            selected == null -> { { onSessionClick(chat.id) } }
                            locked -> null
                            else -> { {
                                selection = if (chat.id in selected) selected - chat.id else selected + chat.id
                            } }
                        },
                        showChevron = selected == null,
                        showDivider = index < rows.lastIndex,
                        trailing = {
                            Text(storageSize(size?.total, size == null), style = MaterialTheme.typography.bodyMedium)
                            if (selected != null) Checkbox(chat.id in selected, onCheckedChange = null, enabled = !locked)
                        },
                    )
                }
            }
        }
    }
    pending?.let { ClearChats(it, chatDao, storage, access, cancel = { pending = null }, reload = { revision++ }) }
}
