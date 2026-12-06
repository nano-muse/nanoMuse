package io.github.nanomuse.ui.community

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.openminis.app.R
import com.openminis.app.ui.components.openExternalUrl
import io.github.nanomuse.cloud.NanoMuseCloud
import io.github.nanomuse.community.Announcement
import io.github.nanomuse.community.AnnouncementScope
import io.github.nanomuse.community.AnnouncementState
import io.github.nanomuse.community.Announcements
import io.github.nanomuse.ui.muse.MuseTopAppBar
import kotlinx.coroutines.delay

const val ROUTE_ANNOUNCEMENTS = "nm_announcements"

/** Called only from unlocked app content. The feed is independent of chat state. */
@Composable
private fun announcementState(): Pair<AnnouncementState, Long> {
    val context = LocalContext.current
    val signedIn by NanoMuseCloud.signedIn(context).collectAsState()
    val selected = AnnouncementScope(
        NanoMuseCloud.baseUrl(context).trimEnd('/'), NanoMuseCloud.account(context)?.accountId.orEmpty(),
    )
    val state by Announcements.state.collectAsState()
    LaunchedEffect(selected, signedIn) { Announcements.refresh(context) }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    DisposableEffect(lifecycle, context) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_START) Announcements.refresh(context)
        }
        lifecycle.addObserver(observer)
        onDispose { lifecycle.removeObserver(observer) }
    }
    fun currentTime(): Long = state.clock?.now(System.currentTimeMillis(), android.os.SystemClock.elapsedRealtime())
        ?: System.currentTimeMillis() / 1000
    val now by produceState(currentTime(), lifecycle, state) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (true) {
                value = currentTime()
                val next = state.items.flatMap { listOfNotNull(it.publishedAt, it.expiresAt) }
                    .filter { it > value }.minOrNull()
                delay(if (next == null) 60_000 else ((next - value).coerceAtMost(60) * 1000))
            }
        }
    }
    // Never show the previous account's cache while a new scope is being selected.
    return (if (state.scope == selected) state else AnnouncementState(scope = selected)) to now
}

@Composable
fun AnnouncementBanner(modifier: Modifier = Modifier) {
    val (state, now) = announcementState()
    val context = LocalContext.current
    val language = LocalConfiguration.current.locales[0].language
    val item = state.banner(now) ?: return
    var opened by remember(state.scope, item.dismissalKey) { mutableStateOf(false) }
    Surface(
        modifier = modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 4.dp),
        shape = RoundedCornerShape(16.dp),
        color = MaterialTheme.colorScheme.secondaryContainer,
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(
                modifier = Modifier.weight(1f).clickable { opened = true }
                    .padding(horizontal = 16.dp, vertical = 10.dp),
            ) {
                Text(stringResource(R.string.nm_announcements_official), style = MaterialTheme.typography.labelSmall)
                Text(item.title.forLanguage(language), style = MaterialTheme.typography.bodyMedium,
                    maxLines = 2, overflow = TextOverflow.Ellipsis)
            }
            IconButton(onClick = { state.scope?.let { Announcements.dismiss(context, it, item) } }) {
                Icon(Icons.Default.Close, stringResource(R.string.nm_announcements_dismiss))
            }
        }
    }
    if (opened) AnnouncementDetails(item) { opened = false }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AnnouncementsScreen(onBack: () -> Unit) {
    val context = LocalContext.current
    val language = LocalConfiguration.current.locales[0].language
    val (state, now) = announcementState()
    val current = state.current(now)
    var selectedKey by remember(state.scope) { mutableStateOf<String?>(null) }
    Scaffold(topBar = {
        MuseTopAppBar(
            title = { Text(stringResource(R.string.nm_announcements_title)) },
            navigationIcon = {
                IconButton(onClick = onBack) {
                    Icon(Icons.AutoMirrored.Default.ArrowBack, stringResource(R.string.nm_announcements_back))
                }
            },
            actions = {
                IconButton(onClick = { Announcements.refresh(context, force = true) }, enabled = !state.loading) {
                    Icon(Icons.Default.Refresh, stringResource(R.string.nm_announcements_refresh))
                }
            },
        )
    }) { padding ->
        LazyColumn(
            modifier = Modifier.fillMaxSize().padding(padding).padding(horizontal = 16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (state.loading && current.isEmpty()) item { CircularProgressIndicator(Modifier.padding(16.dp)) }
            if (state.failed) item { Text(stringResource(R.string.nm_announcements_unavailable)) }
            if (current.isEmpty() && !state.loading && !state.failed) item {
                Text(stringResource(R.string.nm_announcements_empty), Modifier.padding(vertical = 16.dp))
            }
            items(current, key = { it.dismissalKey }) { announcement ->
                Surface(
                    onClick = { selectedKey = announcement.dismissalKey },
                    shape = RoundedCornerShape(20.dp),
                    color = MaterialTheme.colorScheme.surfaceContainer,
                ) {
                    Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Text(stringResource(R.string.nm_announcements_official), style = MaterialTheme.typography.labelSmall)
                        Text(announcement.title.forLanguage(language), style = MaterialTheme.typography.titleMedium)
                        Text(announcement.body.forLanguage(language), maxLines = 3, overflow = TextOverflow.Ellipsis)
                    }
                }
            }
        }
    }
    current.firstOrNull { it.dismissalKey == selectedKey }?.let { AnnouncementDetails(it) { selectedKey = null } }
}

@Composable
private fun AnnouncementDetails(item: Announcement, onClose: () -> Unit) {
    val context = LocalContext.current
    val language = LocalConfiguration.current.locales[0].language
    AlertDialog(
        onDismissRequest = onClose,
        title = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(stringResource(R.string.nm_announcements_official), style = MaterialTheme.typography.labelMedium)
                Text(item.title.forLanguage(language))
            }
        },
        text = {
            Text(item.body.forLanguage(language), Modifier.heightIn(max = 400.dp).verticalScroll(rememberScrollState()))
        },
        confirmButton = {
            item.action?.let { action ->
                TextButton(onClick = { openExternalUrl(context, action.url) }) { Text(action.label.forLanguage(language)) }
            }
        },
        dismissButton = { TextButton(onClick = onClose) { Text(stringResource(R.string.nm_announcements_close)) } },
    )
}
