package io.github.nanomuse.ui.feed

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.openminis.app.R
import io.github.nanomuse.sync.ActivitySync
import io.github.nanomuse.sync.SharedPost
import kotlinx.coroutines.launch

@Composable
internal fun FeedSource(name: String) {
    Text(stringResource(R.string.nm_sync_from, name), style = MaterialTheme.typography.titleSmall,
        modifier = Modifier.padding(horizontal = 20.dp, vertical = 8.dp).semantics { heading() })
}

/** Plain text, including markdown syntax: a remote post never resolves links or local resources. */
@Composable
internal fun SharedPostCard(post: SharedPost) {
    val scope = rememberCoroutineScope()
    var confirming by remember(post) { mutableStateOf(false) }
    var failed by remember(post) { mutableStateOf(false) }
    FeedCard {
        Column(Modifier.padding(horizontal = 14.dp, vertical = 8.dp)) {
            if (post.title.isNotBlank()) Text(post.title, style = MaterialTheme.typography.titleMedium)
            SelectionContainer { Text(post.text, style = MaterialTheme.typography.bodyLarge) }
            TextButton(onClick = { confirming = true }) { Text(stringResource(R.string.nm_feed_delete)) }
            if (failed) Text(stringResource(R.string.nm_activity_sync_error), color = MaterialTheme.colorScheme.error)
        }
    }
    if (confirming) AlertDialog(
        onDismissRequest = { confirming = false },
        title = { Text(stringResource(R.string.nm_sync_feed_delete)) },
        text = { Text(post.title.ifBlank { post.text.take(120) }) },
        confirmButton = {
            TextButton(onClick = {
                confirming = false
                scope.launch { failed = runCatching { ActivitySync.delete(post) }.isFailure }
            }) { Text(stringResource(R.string.delete), color = MaterialTheme.colorScheme.error) }
        },
        dismissButton = { TextButton(onClick = { confirming = false }) { Text(stringResource(R.string.cancel)) } },
    )
}
