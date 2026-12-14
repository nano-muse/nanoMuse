package io.github.nanomuse.ui.chat

import android.content.Context
import android.content.SharedPreferences
import androidx.annotation.StringRes
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.DragHandle
import androidx.compose.material.icons.outlined.KeyboardArrowDown
import androidx.compose.material.icons.outlined.KeyboardArrowUp
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.openminis.app.R
import com.openminis.app.ui.settings.getAppearancePrefs
import sh.calvin.reorderable.ReorderableItem
import sh.calvin.reorderable.rememberReorderableLazyListState

/**
 * Stable identifiers for the items shown in the chat overflow (`...`) menu.
 * Order here is also the factory default; users can drag-reorder items via [ChatMenuOrderSheet].
 */
enum class ChatMenuItemId(@StringRes val labelRes: Int) {
    SESSION_LOCK(R.string.nm_menu_item_session_lock),
    NEW_CHAT(R.string.chat_menu_new_chat),
    RENAME(R.string.nm_chat_menu_rename),
    MODEL(R.string.nm_chat_menu_model),
    COMPACT_NOW(R.string.nm_chat_menu_compact_now),
    CLEAR_CHAT(R.string.chat_menu_clear_chat),
    TERMINAL(R.string.chat_menu_open_terminal),
    BROWSER(R.string.chat_menu_open_browser),
    CHAT_FILES(R.string.chat_menu_browse_chat_files),
    SKILLS(R.string.session_skills_title),
    MCPS(R.string.session_mcps_title),
    MEMORY(R.string.session_memory_title),
    READ_REPLIES(R.string.voice_panel_read_replies),
    TOKEN_USAGE(R.string.settings_token_usage),
    ENHANCED_CACHE(R.string.chat_menu_enhanced_cache),
    FAST_MODE(R.string.chat_menu_fast_mode),
    AUTO_COMPACT(R.string.chat_menu_auto_compact),
}

object ChatOverflowMenuOrderStore {
    const val PREF_KEY = "nm.chat_menu_order"

    val defaultOrder: List<ChatMenuItemId> = ChatMenuItemId.entries.toList()

    fun parse(raw: String?): List<ChatMenuItemId> {
        if (raw.isNullOrBlank()) return defaultOrder
        val known = ChatMenuItemId.entries.associateBy { it.name }
        val seen = LinkedHashSet<ChatMenuItemId>()
        for (token in raw.split(',')) {
            val item = known[token.trim()]
            if (item != null) seen.add(item)
        }
        // Forward-compatible merge: append any newly introduced menu items in default order.
        for (item in defaultOrder) seen.add(item)
        return seen.toList()
    }

    fun load(context: Context): List<ChatMenuItemId> =
        parse(getAppearancePrefs(context).getString(PREF_KEY, null))

    fun save(context: Context, order: List<ChatMenuItemId>) {
        val merged = LinkedHashSet(order).apply { addAll(defaultOrder) }
        getAppearancePrefs(context).edit()
            .putString(PREF_KEY, merged.joinToString(",") { it.name })
            .apply()
    }

    fun reset(context: Context) {
        getAppearancePrefs(context).edit().remove(PREF_KEY).apply()
    }
}

@Composable
fun rememberChatMenuOrder(): List<ChatMenuItemId> {
    val context = LocalContext.current
    var order by remember { mutableStateOf(ChatOverflowMenuOrderStore.load(context)) }
    DisposableEffect(context) {
        val prefs = getAppearancePrefs(context)
        val listener = SharedPreferences.OnSharedPreferenceChangeListener { _, key ->
            if (key == ChatOverflowMenuOrderStore.PREF_KEY || key == null) {
                order = ChatOverflowMenuOrderStore.load(context)
            }
        }
        prefs.registerOnSharedPreferenceChangeListener(listener)
        onDispose { prefs.unregisterOnSharedPreferenceChangeListener(listener) }
    }
    return order
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ChatMenuOrderSheet(onDismiss: () -> Unit) {
    val context = LocalContext.current
    var items by remember { mutableStateOf(ChatOverflowMenuOrderStore.load(context)) }
    val sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    val listState = rememberLazyListState()
    val reorderState = rememberReorderableLazyListState(listState) { from, to ->
        val fromKey = from.key as? String ?: return@rememberReorderableLazyListState
        val toKey = to.key as? String ?: return@rememberReorderableLazyListState
        val fromIdx = items.indexOfFirst { it.name == fromKey }
        val toIdx = items.indexOfFirst { it.name == toKey }
        if (fromIdx < 0 || toIdx < 0 || fromIdx == toIdx) return@rememberReorderableLazyListState
        val updated = items.toMutableList().apply { add(toIdx, removeAt(fromIdx)) }
        items = updated
        ChatOverflowMenuOrderStore.save(context, updated)
    }

    fun move(index: Int, delta: Int) {
        val target = index + delta
        if (index !in items.indices || target !in items.indices) return
        val updated = items.toMutableList().apply { add(target, removeAt(index)) }
        items = updated
        ChatOverflowMenuOrderStore.save(context, updated)
    }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = sheetState,
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .navigationBarsPadding()
                .padding(horizontal = 16.dp)
                .padding(bottom = 16.dp),
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Text(
                    text = stringResource(R.string.nm_chat_menu_customize_title),
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f),
                )
                TextButton(
                    onClick = {
                        ChatOverflowMenuOrderStore.reset(context)
                        items = ChatOverflowMenuOrderStore.defaultOrder
                    },
                ) {
                    Text(stringResource(R.string.nm_chat_menu_customize_reset))
                }
                TextButton(onClick = onDismiss) {
                    Text(stringResource(R.string.nm_a11y_done))
                }
            }
            Text(
                text = stringResource(R.string.nm_chat_menu_customize_hint),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(bottom = 12.dp),
            )
            LazyColumn(
                state = listState,
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(max = 460.dp),
            ) {
                itemsIndexed(items, key = { _, item -> item.name }) { index, item ->
                    ReorderableItem(state = reorderState, key = item.name) { isDragging ->
                        Column(modifier = Modifier.fillMaxWidth()) {
                            Surface(
                                shape = RoundedCornerShape(12.dp),
                                tonalElevation = if (isDragging) 4.dp else 0.dp,
                                color = if (isDragging) {
                                    MaterialTheme.colorScheme.surfaceContainerHigh
                                } else {
                                    MaterialTheme.colorScheme.surface
                                },
                                modifier = Modifier.fillMaxWidth(),
                            ) {
                                Row(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .padding(horizontal = 8.dp, vertical = 6.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    Icon(
                                        imageVector = Icons.Filled.DragHandle,
                                        contentDescription = null,
                                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                        modifier = with(this@ReorderableItem) {
                                            Modifier
                                                .draggableHandle()
                                                .padding(8.dp)
                                                .size(20.dp)
                                        },
                                    )
                                    Spacer(Modifier.width(4.dp))
                                    Text(
                                        text = stringResource(item.labelRes),
                                        style = MaterialTheme.typography.bodyMedium,
                                        color = MaterialTheme.colorScheme.onSurface,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                        modifier = Modifier.weight(1f),
                                    )
                                    IconButton(
                                        onClick = { move(index, -1) },
                                        enabled = index > 0,
                                        modifier = Modifier.size(32.dp),
                                    ) {
                                        Icon(
                                            imageVector = Icons.Outlined.KeyboardArrowUp,
                                            contentDescription = null,
                                            modifier = Modifier.size(18.dp),
                                        )
                                    }
                                    IconButton(
                                        onClick = { move(index, 1) },
                                        enabled = index < items.lastIndex,
                                        modifier = Modifier.size(32.dp),
                                    ) {
                                        Icon(
                                            imageVector = Icons.Outlined.KeyboardArrowDown,
                                            contentDescription = null,
                                            modifier = Modifier.size(18.dp),
                                        )
                                    }
                                }
                            }
                            if (index < items.lastIndex) {
                                HorizontalDivider(
                                    color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.35f),
                                )
                            }
                        }
                    }
                }
            }
            Spacer(Modifier.height(4.dp))
        }
    }
}
