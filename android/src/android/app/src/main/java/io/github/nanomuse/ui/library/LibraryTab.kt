package io.github.nanomuse.ui.library

import android.content.Intent
import android.net.Uri
import android.widget.Toast
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Archive
import androidx.compose.material.icons.outlined.AudioFile
import androidx.compose.material.icons.outlined.Code
import androidx.compose.material.icons.outlined.Description
import androidx.compose.material.icons.outlined.Image
import androidx.compose.material.icons.automirrored.outlined.InsertDriveFile
import androidx.compose.material.icons.automirrored.outlined.LibraryBooks
import androidx.compose.material.icons.outlined.PictureAsPdf
import androidx.compose.material.icons.outlined.Terminal
import androidx.compose.material.icons.outlined.VideoFile
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.FileProvider
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.repeatOnLifecycle
import coil.compose.AsyncImage
import com.openminis.app.R
import com.openminis.app.data.repository.ChatRepository
import com.openminis.app.ui.chat.ChatLinkAction
import com.openminis.app.ui.chat.ChatLinkResolver
import com.openminis.app.ui.preview.WebPreviewBottomSheet
import com.openminis.app.ui.preview.WebViewHolder
import com.openminis.app.ui.sandbox.FileItem
import com.openminis.app.ui.theme.ChatColors
import io.github.nanomuse.library.LibraryEntry
import io.github.nanomuse.library.LibraryIndex
import io.github.nanomuse.library.LibraryKind
import io.github.nanomuse.account.AccountData
import io.github.nanomuse.guard.AppAccess
import io.github.nanomuse.guard.SessionAccess
import io.github.nanomuse.library.SpaceFiles
import io.github.nanomuse.library.SpaceId
import io.github.nanomuse.library.SpaceIndex
import io.github.nanomuse.ui.home.relativeDay
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext

/**
 * Library rows open the existing file or chat HTML preview. Long-press
 * shares or jumps to the conversation the file came from.
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun LibraryTab(
    header: @Composable () -> Unit,
    chatRepository: ChatRepository,
    pins: PinnedSpaces,
    onOpenSpace: (SpaceId) -> Unit,
    onPreview: (FileItem) -> Unit,
    onOpenSession: (String) -> Unit,
    bottomInset: Dp = 0.dp,
) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    var segment by rememberSaveable { mutableStateOf(0) }
    val kind = LibraryKind.entries.getOrElse(segment) { LibraryKind.ARTIFACT }
    val spaces = kind == LibraryKind.SPACE
    var entries by remember(spaces) { mutableStateOf<List<LibraryEntry>?>(null) }

    // Rescan whenever the tab comes back to the foreground: the agent may have written
    // something while the user was in the chat.
    LaunchedEffect(lifecycleOwner, spaces) {
        lifecycleOwner.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            entries = LibraryIndex.scan(context, chatRepository, spacesOnly = spaces)
        }
    }

    val shown = remember(entries, kind) {
        entries.orEmpty().filter { it.kind == kind }
    }

    LazyColumn(
        modifier = Modifier.fillMaxSize().background(ChatColors.background),
        // The last row ends above the floating pill, which overlays the page.
        contentPadding = PaddingValues(bottom = 24.dp + bottomInset),
    ) {
        item(key = "header") { header() }
        item(key = "segments") {
            Segmented(
                labels = listOf(
                    stringResource(R.string.nm_library_artifacts),
                    stringResource(R.string.nm_library_media),
                    stringResource(R.string.nm_library_spaces),
                ),
                selected = segment,
                onSelect = { segment = it },
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 10.dp),
            )
        }
        if (entries != null && shown.isEmpty()) {
            item(key = "empty") {
                Column(
                    modifier = Modifier.fillMaxWidth().padding(top = 36.dp, start = 32.dp, end = 32.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                ) {
                    Icon(
                        Icons.AutoMirrored.Outlined.LibraryBooks,
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.size(34.dp),
                    )
                    Spacer(Modifier.height(14.dp))
                    Text(
                        stringResource(if (kind == LibraryKind.MEDIA) R.string.nm_library_empty_media_title else R.string.nm_library_empty_artifacts_title),
                        fontSize = 16.sp,
                        fontWeight = FontWeight.Medium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Spacer(Modifier.height(4.dp))
                    Text(
                        stringResource(when (kind) {
                            LibraryKind.ARTIFACT -> R.string.nm_library_empty_artifacts_body
                            LibraryKind.MEDIA -> R.string.nm_library_empty_media_body
                            LibraryKind.SPACE -> R.string.nm_library_empty_spaces_body
                        }),
                        fontSize = 12.sp,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        textAlign = TextAlign.Center,
                    )
                }
            }
        } else {
            items(shown, key = { it.item.file.absolutePath }) { entry ->
                val space = if (spaces) entry.sessionId?.let { SpaceId(it, entry.displayName) } else null
                LibraryRow(entry, space, pins, onClick = {
                    if (space != null) onOpenSpace(space) else onPreview(entry.item)
                }, onOpenSession = onOpenSession)
            }
        }
    }
}

/** Resolve the same link as chat, scoped to the session that produced this row. */
@Composable
internal fun SpacePreview(id: SpaceId, account: String, chats: ChatRepository, dismiss: () -> Unit) {
    val context = LocalContext.current
    val protected by SessionAccess.protected.collectAsState()
    val sid = id.sessionId
    fun accessible() = !AppAccess.locked.value && !SessionAccess.isLocked(sid) &&
        account == AccountData.key(context)
    if (sid in protected) {
        // A pinned page can be open without its original chat on screen.
        val lifecycle = LocalLifecycleOwner.current.lifecycle
        DisposableEffect(sid, lifecycle) {
            val observer = LifecycleEventObserver { _, event ->
                if (event == Lifecycle.Event.ON_STOP) SessionAccess.leave(sid)
                if (!accessible()) dismiss()
            }
            lifecycle.addObserver(observer)
            onDispose { lifecycle.removeObserver(observer); SessionAccess.leave(sid) }
        }
        LaunchedEffect(sid) {
            while (accessible()) delay(1000)
            dismiss()
        }
    }
    val scope = rememberCoroutineScope()
    var holder by remember(id, account) { mutableStateOf<WebViewHolder?>(null) }
    LaunchedEffect(id, account) {
        suspend fun visible() = accessible() &&
            chats.getSession(sid) != null && sid !in LibraryIndex.hiddenSessions(context) &&
            accessible()

        val files = withContext(Dispatchers.IO) {
            runCatching {
                if (!id.valid || !visible()) return@runCatching null
                val files = SpaceFiles(context.filesDir, id)
                if (!SpaceIndex.contains(files.workspace, files.page)) return@runCatching null
                val link = "minis://workspace/spaces/${Uri.encode(id.name)}/index.html"
                val action = ChatLinkResolver.resolve(link, sid, context) as? ChatLinkAction.SandboxFile
                files.takeIf { action?.item?.file == it.page }
            }.getOrNull()
        }
        holder = files?.takeIf { accessible() }?.let {
            runCatching {
                WebViewHolder(context.applicationContext, Uri.fromFile(it.page).toString()).apply {
                    installSpaceBridge(this, it, scope, ::visible)
                }
            }.getOrNull()
        }
        if (holder == null) {
            Toast.makeText(context, R.string.nm_library_space_unavailable, Toast.LENGTH_SHORT).show()
            dismiss()
        }
    }
    holder?.let { web ->
        DisposableEffect(web) { onDispose { web.destroy() } }
        WebPreviewBottomSheet(web, onDismiss = dismiss, fallbackTitle = id.name, pinSessionId = sid.takeUnless { it in protected })
    }
}

/** Muse's pill-shaped control: white track with a hairline, grey pill on the active side. */
@Composable
fun Segmented(labels: List<String>, selected: Int, onSelect: (Int) -> Unit, modifier: Modifier = Modifier) {
    Row(
        modifier = modifier
            .fillMaxWidth()
            .height(48.dp)
            .clip(CircleShape)
            .border(BorderStroke(1.dp, io.github.nanomuse.ui.home.MuseTones.hairline), CircleShape)
            .background(io.github.nanomuse.ui.home.MuseTones.surface)
            .padding(4.dp),
    ) {
        labels.forEachIndexed { i, label ->
            val active = i == selected
            Box(
                contentAlignment = Alignment.Center,
                modifier = Modifier
                    .weight(1f)
                    .fillMaxSize()
                    .clip(CircleShape)
                    .background(if (active) io.github.nanomuse.ui.home.MuseTones.fill else io.github.nanomuse.ui.home.MuseTones.surface)
                    .clickable { onSelect(i) },
            ) {
                Text(
                    label,
                    fontSize = 14.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = MaterialTheme.colorScheme.onSurface,
                )
            }
        }
    }
}

private fun iconFor(item: FileItem): ImageVector = when (item.iconRes) {
    "text" -> Icons.Outlined.Description
    "code" -> Icons.Outlined.Code
    "terminal" -> Icons.Outlined.Terminal
    "image" -> Icons.Outlined.Image
    "audio" -> Icons.Outlined.AudioFile
    "video" -> Icons.Outlined.VideoFile
    "archive" -> Icons.Outlined.Archive
    "pdf" -> Icons.Outlined.PictureAsPdf
    else -> Icons.AutoMirrored.Outlined.InsertDriveFile
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun LibraryRow(
    entry: LibraryEntry, space: SpaceId?, pins: PinnedSpaces,
    onClick: () -> Unit, onOpenSession: (String) -> Unit,
) {
    val context = LocalContext.current
    var menu by remember { mutableStateOf(false) }
    val item = entry.item
    Box {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            modifier = Modifier
                .fillMaxWidth()
                .combinedClickable(onClick = onClick, onLongClick = { menu = true })
                .padding(horizontal = 16.dp, vertical = 8.dp),
        ) {
            Box(
                modifier = Modifier
                    .size(46.dp)
                    .clip(RoundedCornerShape(10.dp))
                    .background(io.github.nanomuse.ui.home.MuseTones.fill),
                contentAlignment = Alignment.Center,
            ) {
                if (space != null) {
                    SpaceIcon(space, pins.account, 46.dp)
                } else if (item.isImageFile) {
                    AsyncImage(model = item.file, contentDescription = null, modifier = Modifier.fillMaxSize(), contentScale = androidx.compose.ui.layout.ContentScale.Crop)
                } else {
                    Icon(iconFor(item), contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(22.dp))
                }
            }
            Spacer(Modifier.width(14.dp))
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(
                    entry.displayName,
                    fontSize = 15.sp,
                    fontWeight = FontWeight.Medium,
                    color = MaterialTheme.colorScheme.onSurface,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    listOfNotNull(
                        relativeDay(context, item.modifiedMs),
                        android.text.format.Formatter.formatShortFileSize(LocalContext.current, item.size),
                        entry.sessionTitle ?: when {
                            entry.sessionId == null -> stringResource(R.string.nm_library_from_shared)
                            entry.kind == LibraryKind.SPACE -> stringResource(R.string.nm_drawer_untitled)
                            else -> null
                        },
                    ).joinToString(" · "),
                    fontSize = 12.sp,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
        DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
            if (space != null) {
                val pinned = space in pins.items
                DropdownMenuItem(
                    text = { Text(stringResource(if (pinned) R.string.nm_space_unpin else R.string.nm_space_pin)) },
                    onClick = { menu = false; pins.change(space, !pinned) },
                )
            }
            DropdownMenuItem(
                text = { Text(stringResource(R.string.nm_library_share)) },
                onClick = {
                    menu = false
                    runCatching {
                        val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", item.file)
                        val send = Intent(Intent.ACTION_SEND).apply {
                            type = context.contentResolver.getType(uri) ?: "*/*"
                            putExtra(Intent.EXTRA_STREAM, uri)
                            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                        }
                        context.startActivity(Intent.createChooser(send, item.name))
                    }.onFailure { Toast.makeText(context, context.getString(R.string.nm_library_share_failed), Toast.LENGTH_SHORT).show() }
                },
            )
            entry.sessionId?.let { sid ->
                DropdownMenuItem(
                    text = { Text(stringResource(R.string.nm_library_open_chat)) },
                    onClick = { menu = false; onOpenSession(sid) },
                )
            }
        }
    }
}
