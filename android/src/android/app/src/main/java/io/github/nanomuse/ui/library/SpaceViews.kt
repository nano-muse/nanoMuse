package io.github.nanomuse.ui.library

import android.content.Context
import android.content.SharedPreferences
import android.graphics.BitmapFactory
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import io.github.nanomuse.account.AccountData
import io.github.nanomuse.guard.SessionAccess
import io.github.nanomuse.library.SpaceFiles
import io.github.nanomuse.library.SpaceId
import io.github.nanomuse.library.SpacePins
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext

/** Shared by Library and the drawer. AccountData also moves these preferences on sign-out. */
class PinnedSpaces(private val context: Context, val account: String) {
    private val prefs = context.getSharedPreferences("nanomuse", Context.MODE_PRIVATE)
    private val key = SpacePins.key(account)
    var items by mutableStateOf(SpacePins.decode(prefs.getString(key, null)))
        private set

    fun change(id: SpaceId, pin: Boolean) {
        if (account != AccountData.key(context) || !id.valid || pin == (id in items)) return
        items = if (pin) items + id else items - id
        prefs.edit().putString(key, SpacePins.encode(items)).apply()
    }

    fun observe(): () -> Unit {
        val listener = SharedPreferences.OnSharedPreferenceChangeListener { _, changed ->
            if (changed == null || changed == key) items = SpacePins.decode(prefs.getString(key, null))
        }
        prefs.registerOnSharedPreferenceChangeListener(listener)
        // A sign-in can restore the preferences between composition and registration.
        items = SpacePins.decode(prefs.getString(key, null))
        return { prefs.unregisterOnSharedPreferenceChangeListener(listener) }
    }
}

@Composable
internal fun rememberPinnedSpaces(account: String): PinnedSpaces {
    val context = LocalContext.current.applicationContext
    val pins = remember(account) { PinnedSpaces(context, account) }
    DisposableEffect(pins) { onDispose(pins.observe()) }
    return pins
}

@Composable
internal fun SpaceIcon(id: SpaceId, account: String, size: Dp, visible: Boolean = true) {
    val context = LocalContext.current
    val protected by SessionAccess.protected.collectAsState()
    val show = visible && id.sessionId !in protected
    key(account, id, show) {
        val bitmap by produceState<ImageBitmap?>(null) {
            if (show && id.valid) value = withContext(Dispatchers.IO) {
                if (AccountData.key(context) != account) return@withContext null
                val data = SpaceFiles(context.filesDir, id).icon() ?: return@withContext null
                runCatching {
                    val options = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                    BitmapFactory.decodeByteArray(data, 0, data.size, options)
                    if (options.outMimeType != "image/png") return@runCatching null
                    options.inSampleSize = SpaceFiles.iconSampleSize(options.outWidth, options.outHeight)
                        ?: return@runCatching null
                    options.inJustDecodeBounds = false
                    BitmapFactory.decodeByteArray(data, 0, data.size, options)?.asImageBitmap()
                }.getOrNull()?.takeIf { account == AccountData.key(context) }
            }
        }
        val icon = bitmap
        // nanoMuse: Use NmBrandMark's corner radius only for PNGs.
        val radius = if (icon == null) 8.dp else size * 0.24f
        Box(
            Modifier.size(size).clip(RoundedCornerShape(radius)).background(Color(0xFF435985)),
            contentAlignment = Alignment.Center,
        ) {
            if (icon != null) {
                Image(
                    bitmap = icon,
                    contentDescription = null,
                    modifier = Modifier.fillMaxSize(),
                    alignment = Alignment.Center,
                    contentScale = ContentScale.Crop,
                )
            } else {
                Text(id.name.substring(0, id.name.offsetByCodePoints(0, 1)), color = Color.White)
            }
        }
    }
}
