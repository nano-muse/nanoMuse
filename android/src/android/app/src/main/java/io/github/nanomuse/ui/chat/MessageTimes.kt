package io.github.nanomuse.ui.chat

import android.content.SharedPreferences
import android.text.format.DateUtils
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.State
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
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.openminis.app.R
import com.openminis.app.ui.settings.getAppearancePrefs
import kotlinx.coroutines.delay
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

internal const val SHOW_MESSAGE_TIMES = "nm.show_message_times"

/** One clock per visible chat, read only inside the individual captions. */
@Composable
internal fun rememberMessageClock(): State<Long>? {
    val context = LocalContext.current
    val prefs = remember(context) { getAppearancePrefs(context) }
    var enabled by remember(prefs) { mutableStateOf(prefs.getBoolean(SHOW_MESSAGE_TIMES, false)) }
    DisposableEffect(prefs) {
        val listener = SharedPreferences.OnSharedPreferenceChangeListener { changed, key ->
            if (key == null || key == SHOW_MESSAGE_TIMES) {
                enabled = changed.getBoolean(SHOW_MESSAGE_TIMES, false)
            }
        }
        prefs.registerOnSharedPreferenceChangeListener(listener)
        enabled = prefs.getBoolean(SHOW_MESSAGE_TIMES, false)
        onDispose { prefs.unregisterOnSharedPreferenceChangeListener(listener) }
    }
    if (!enabled) return null
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    return produceState(System.currentTimeMillis(), lifecycle) {
        lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (true) {
                value = System.currentTimeMillis()
                delay(60_000)
            }
        }
    }
}

internal enum class MessageTimeStyle { NOW, RECENT, DATE, EXACT }

internal fun messageTimeStyle(createdAt: Long?, now: Long, expanded: Boolean): MessageTimeStyle? {
    if (createdAt == null || createdAt <= 0L) return null
    if (expanded) return MessageTimeStyle.EXACT
    // A new message can be newer than the last clock tick. A larger discrepancy
    // (for instance, a device with a different clock) should show the actual date.
    return when (now - createdAt) {
        in -59_999L..59_999L -> MessageTimeStyle.NOW
        in 60_000L until 7 * 86_400_000L -> MessageTimeStyle.RECENT
        else -> MessageTimeStyle.DATE
    }
}

internal fun absoluteMessageTime(ms: Long, exact: Boolean, zone: ZoneId, locale: Locale): String {
    val pattern = if (exact) "yyyy-MM-dd HH:mm:ss VV (xxx)" else "yyyy-MM-dd HH:mm"
    return DateTimeFormatter.ofPattern(pattern, locale).format(Instant.ofEpochMilli(ms).atZone(zone))
}

@Composable
internal fun MessageTime(clock: State<Long>?, createdAt: Long?, end: Boolean) {
    if (clock == null || createdAt == null) return
    var expanded by remember(createdAt) { mutableStateOf(false) }
    val now = clock.value
    val style = messageTimeStyle(createdAt, now, expanded) ?: return
    val locale = LocalConfiguration.current.locales[0]
    val zone = ZoneId.systemDefault()
    val label = when (style) {
        MessageTimeStyle.NOW -> stringResource(R.string.nm_time_just_now)
        MessageTimeStyle.RECENT -> remember(createdAt, now, locale) {
            DateUtils.getRelativeTimeSpanString(
                createdAt, now, DateUtils.MINUTE_IN_MILLIS, DateUtils.FORMAT_ABBREV_RELATIVE,
            ).toString()
        }
        else -> remember(createdAt, expanded, locale, zone) {
            absoluteMessageTime(createdAt, expanded, zone, locale)
        }
    }
    Box(Modifier.fillMaxWidth(), contentAlignment = if (end) Alignment.CenterEnd else Alignment.CenterStart) {
        Text(
            text = label,
            fontSize = 11.sp,
            lineHeight = 14.sp,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.clickable(role = Role.Button) { expanded = !expanded }
                .padding(horizontal = 12.dp, vertical = 4.dp),
        )
    }
}
