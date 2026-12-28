package com.openminis.app.ui.settings

import com.openminis.app.R
// nanoMuse: measure chats independently of Alpine and reuse confirmed, account-scoped cleanup.
import io.github.nanomuse.storage.SessionSpace
import io.github.nanomuse.storage.SessionStorage
import io.github.nanomuse.storage.StorageAccess
import io.github.nanomuse.storage.StorageChat
import io.github.nanomuse.ui.guard.SessionAccessGate
import io.github.nanomuse.ui.storage.ClearChats
import io.github.nanomuse.ui.storage.StorageChatList
import io.github.nanomuse.ui.storage.storageSize
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.res.stringResource
import com.openminis.app.data.db.ChatDao
import java.io.File

@Composable
fun StorageManagementScreen(
    chatDao: ChatDao,
    onBack: () -> Unit,
    onRootfsClick: () -> Unit,
    onSessionClick: (sessionId: String) -> Unit = {},
) {
    // nanoMuse: list chats while rootfs, database and file sizes are still being measured.
    StorageChatList(chatDao, onBack, onSessionClick) { shell, database, sessions ->
        SettingsSection(header = stringResource(R.string.storage_section_overview)) {
            StorageOverviewRow(
                color = Color(0xFF8E8E93),
                label = stringResource(R.string.storage_overview_shell),
                value = shell,
                onClick = onRootfsClick,
                showDivider = true,
            )
            StorageOverviewRow(
                color = Color(0xFF015CFB),
                label = stringResource(R.string.storage_overview_database),
                value = database,
                showDivider = true,
            )
            StorageOverviewRow(
                color = Color(0xFF5856D6),
                label = stringResource(R.string.storage_overview_sessions),
                value = sessions,
                showDivider = false,
            )
        }
    }
}

@Composable
fun SessionStorageDetailScreen(
    sessionId: String,
    chatDao: ChatDao,
    onBack: () -> Unit,
    onBrowseFiles: (rootPath: String) -> Unit = {},
) {
    // nanoMuse: recheck chat ownership and protection before browsing or clearing its files.
    if (!SessionAccessGate(sessionId)) return
    val context = LocalContext.current
    val storage = remember(context) { SessionStorage(context.filesDir) }
    val access = remember(context) { StorageAccess(context.applicationContext) }
    var revision by remember(sessionId) { mutableIntStateOf(0) }
    var chat by remember(sessionId, revision) { mutableStateOf<StorageChat?>(null) }
    var size by remember(sessionId, revision) { mutableStateOf<SessionSpace?>(null) }
    var confirm by remember(sessionId, revision) { mutableStateOf(false) }
    val sessionsDir = File(context.filesDir, "minis-sessions")

    LaunchedEffect(sessionId, revision) {
        chat = access.chats(chatDao, sessionId)?.singleOrNull()
        if (chat == null) size = SessionSpace(null, null)
        else storage.scan(setOf(sessionId)) { _, result -> size = result }
    }

    SettingsScaffold(title = chat?.title ?: stringResource(R.string.storage_title), onBack = onBack) {
        SettingsSection(header = stringResource(R.string.storage_section_minis_files)) {
            SettingsValueRow(
                title = stringResource(R.string.storage_browse_files),
                value = storageSize(size?.files, size == null),
                onClick = if (chat == null || size?.files == 0L) null else ({
                    onBrowseFiles(File(sessionsDir, sessionId).absolutePath)
                }),
                showDivider = false,
            )
        }
        SettingsSection {
            SettingsValueRow(
                title = stringResource(R.string.storage_section_media),
                value = storageSize(size?.media, size == null),
                showDivider = false,
            )
        }
        // nanoMuse: describe retained media before the user starts cleanup.
        SettingsSection(footer = stringResource(R.string.nm_storage_clear_chats)) {
            SettingsRow(
                title = stringResource(R.string.storage_clear_session_button),
                titleColor = if (chat != null && size?.total != 0L) MaterialTheme.colorScheme.error
                    else MaterialTheme.colorScheme.onSurfaceVariant,
                onClick = if (chat == null || size?.total == 0L) null else ({ confirm = true }),
                showChevron = false,
                showDivider = false,
                trailing = { Text(storageSize(size?.total, size == null)) },
            )
        }
        Spacer(Modifier.height(24.dp))
    }
    if (confirm) chat?.let {
        ClearChats(listOf(it), chatDao, storage, access, cancel = { confirm = false }, reload = { revision++ })
    }
}

@Composable
private fun StorageOverviewRow(
    color: Color,
    label: String,
    value: String,
    onClick: (() -> Unit)? = null,
    showDivider: Boolean,
) {
    Column {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier)
                .padding(horizontal = 16.dp, vertical = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(
                modifier = Modifier
                    .size(21.dp)
                    .clip(CircleShape)
                    .background(color),
            )
            Spacer(Modifier.width(12.dp))
            Text(label, style = MaterialTheme.typography.bodyLarge, modifier = Modifier.weight(1f))
            Text(value, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            if (onClick != null) {
                Spacer(Modifier.width(4.dp))
                Icon(
                    Icons.AutoMirrored.Filled.KeyboardArrowRight,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.5f),
                    modifier = Modifier.size(20.dp),
                )
            }
        }
        if (showDivider) {
            val divider = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.5f)
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(start = 16.dp)
                    .height(0.5.dp)
                    .background(divider),
            )
        }
    }
}
