package io.github.nanomuse.avatar

import android.content.ContentResolver
import android.content.Context
import android.graphics.Bitmap
import android.graphics.drawable.BitmapDrawable
import android.net.Uri
import androidx.compose.ui.graphics.asImageBitmap
import coil.imageLoader
import coil.request.CachePolicy
import coil.request.ImageRequest
import coil.request.SuccessResult
import coil.size.Precision
import coil.size.Scale
import io.github.nanomuse.sync.ConversationSync
import java.io.File
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.withContext

/** A display override on this phone. Keep it out of the studio files used by models and ProfileSync. */
internal object OwnPhoto {
    // Each account load gets a distinct selection, even when neither account has a photo.
    class Selection(bitmap: Bitmap?) {
        val image = bitmap?.asImageBitmap()
    }

    private val _current = MutableStateFlow(Selection(null))
    val current: StateFlow<Selection> = _current

    private fun file() = File(AvatarStore.root(), "own-photo.png")
    private fun tempFile() = File(AvatarStore.root(), "own-photo.tmp")

    /** Drop the image and invalidate any picker before the account's files start moving. */
    fun accountLeaving() {
        _current.value = Selection(null)
    }

    fun rescan() {
        _current.value = runCatching { Selection(AvatarStore.decodeBitmap(file())) }
            .getOrElse { Selection(null) }
        runCatching { tempFile().delete() }
    }

    /** Coil handles orientation and downsampling. Only the square seen in the preview is kept. */
    suspend fun preview(context: Context, uri: Uri): Bitmap? = withContext(Dispatchers.IO) {
        if (uri.scheme != ContentResolver.SCHEME_CONTENT) return@withContext null
        try {
            val request = ImageRequest.Builder(context)
                .data(uri)
                .size(AvatarStore.STORED_PX)
                .scale(Scale.FIT)
                .precision(Precision.EXACT)
                .allowHardware(false)
                .memoryCachePolicy(CachePolicy.DISABLED)
                .diskCachePolicy(CachePolicy.DISABLED)
                .networkCachePolicy(CachePolicy.DISABLED)
                .build()
            val result = context.imageLoader.execute(request) as? SuccessResult
            val source = (result?.drawable as? BitmapDrawable)?.bitmap ?: return@withContext null
            val side = minOf(source.width, source.height, AvatarStore.STORED_PX)
            Bitmap.createBitmap(source, (source.width - side) / 2, (source.height - side) / 2, side, side)
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            null
        }
    }

    /** Commit only while the folder still belongs to the account that opened the picker. */
    suspend fun replace(expected: Selection, bitmap: Bitmap?): Boolean = withContext(Dispatchers.IO) {
        ConversationSync.withStableChats {
            if (_current.value !== expected) return@withStableChats false
            val target = file()
            val tmp = tempFile()
            try {
                if (bitmap == null) {
                    if (target.exists() && !target.delete()) return@withStableChats false
                } else {
                    AvatarStore.root().mkdirs()
                    val written = tmp.outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
                    if (!written || tmp.length() == 0L || !tmp.renameTo(target)) return@withStableChats false
                }
                _current.value = Selection(bitmap)
                true
            } catch (_: java.io.IOException) {
                false
            } finally {
                tmp.delete()
            }
        }
    }
}
