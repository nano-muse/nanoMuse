package io.github.nanomuse.avatar

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.ImageDecoder
import android.graphics.Movie
import android.graphics.drawable.AnimatedImageDrawable
import android.media.MediaExtractor
import android.media.MediaFormat
import android.media.MediaMetadataRetriever
import android.net.Uri
import android.os.Build
import android.provider.OpenableColumns
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import com.openminis.app.logging.AppLogger
import io.github.nanomuse.ui.avatar.AgentMood
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.io.InputStream
import java.util.UUID

/**
 * A clip of the person's own as the face (#324). One short video, picked from the phone's
 * gallery, plays muted in a loop wherever the face moves: for the mood at rest, and for every
 * other mood too, since there is only the one clip. The stills keep their place where a still is
 * shown: a studio face's mood pictures sit under the clip until its first frame is on screen;
 * with no studio face the clip's own first frame is the still.
 *
 * The clip lives next to the pictures as `avatar/own-clip.mp4` with its first frame in
 * `avatar/own-clip.png`, and nowhere else: it is never sent to the relay ([ProfileSync] reads
 * [AvatarStore] only) and does not follow the account to another device. It survives a new
 * studio face and a reset to the built-in one; only *Default face* removes it.
 */
object OwnClip {
    private const val TAG = "OwnClip"

    /** The longest clip taken, in whole seconds; a clip that rounds down to this is fine. */
    const val MAX_SECONDS = 15

    /** The largest file taken. */
    const val MAX_BYTES = 30L * 1024 * 1024

    /** Video codecs natively decoded by Android MediaPlayer (H.264 + H.265/HEVC). */
    const val H264 = "video/avc"
    const val HEVC = "video/hevc"
    const val GIF = "image/gif"
    val supportedCodecs: Set<String> = setOf(H264, HEVC, "video/mp4v-es", "video/x-vnd.on2.vp9")

    /** The containers taken: MP4 and QuickTime (MOV). */
    val containers: Set<String> = setOf("video/mp4", "video/quicktime", "application/mp4", "video/webm")

    enum class Kind { VIDEO, GIF }

    enum class Refusal { FORMAT, TOO_LONG, TOO_LARGE }

    /** What a look at a picked file found; a null field is one that could not be read. */
    data class Probe(
        val container: String?,
        val videoCodec: String?,
        val durationMs: Long?,
        val bytes: Long?,
        val overSizeLimit: Boolean = false,
    )

    /** A clip that passed the checks and was copied in, waiting for *Use* or *Cancel*. */
    data class Pending(
        val file: File,
        val poster: Bitmap?,
        val durationMs: Long,
        val bytes: Long,
        val kind: Kind = Kind.VIDEO,
    )

    sealed class Outcome {
        data class Ready(val pending: Pending) : Outcome()
        data class Refused(val why: Refusal, val probe: Probe) : Outcome()
        data class Failed(val message: String) : Outcome()
    }

    /**
     * The rule, apart from the phone: the format first (an unreadable file is a format problem,
     * whatever its size), then the length, then the size. Null means the clip is taken.
     */
    fun check(p: Probe): Refusal? {
        val codec = p.videoCodec ?: return Refusal.FORMAT
        val duration = p.durationMs ?: return Refusal.FORMAT
        if (codec == GIF) {
            if (p.container != null && p.container != GIF) return Refusal.FORMAT
        } else {
            if (codec !in supportedCodecs) return Refusal.FORMAT
            if (p.container != null && p.container !in containers) return Refusal.FORMAT
        }
        if (duration <= 0L) return Refusal.FORMAT
        if (duration >= (MAX_SECONDS + 1) * 1000L) return Refusal.TOO_LONG
        if (p.overSizeLimit || (p.bytes != null && p.bytes > MAX_BYTES)) return Refusal.TOO_LARGE
        return null
    }

    /** The clip on disk; [modified] tells a replaced clip from the one before at the same path. */
    data class Clip(val file: File, val modified: Long, val kind: Kind = Kind.VIDEO) {
        val key: String get() = "${file.path}:$modified"
    }

    private val _current = MutableStateFlow<Clip?>(null)

    /** The clip on disk, or null for none. */
    val current: StateFlow<Clip?> = _current
    private val _poster = MutableStateFlow<ImageBitmap?>(null)

    /** The clip's first frame, the still shown under it and in its place when there is no studio face. */
    val poster: StateFlow<ImageBitmap?> = _poster
    private val _moods = MutableStateFlow<Map<AgentMood, Clip>>(emptyMap())
    val moods: StateFlow<Map<AgentMood, Clip>> = _moods
    private val _moodPosters = MutableStateFlow<Map<AgentMood, ImageBitmap>>(emptyMap())
    val moodPosters: StateFlow<Map<AgentMood, ImageBitmap>> = _moodPosters

    fun clipFile(): File = File(AvatarStore.root(), "own-clip.mp4")
    fun gifClipFile(): File = File(AvatarStore.root(), "own-clip.gif")
    fun posterFile(): File = File(AvatarStore.root(), "own-clip.png")
    private fun moodClipFile(mood: AgentMood) = File(AvatarStore.root(), "own-clip-${mood.name.lowercase()}.mp4")
    private fun moodGifClipFile(mood: AgentMood) = File(AvatarStore.root(), "own-clip-${mood.name.lowercase()}.gif")
    private fun moodPosterFile(mood: AgentMood) = File(AvatarStore.root(), "own-clip-${mood.name.lowercase()}.png")

    private fun resolveClip(video: File, gif: File): Clip? {
        val v = video.takeIf { it.isFile && it.length() > 0 }
        val g = gif.takeIf { it.isFile && it.length() > 0 }
        return when {
            v != null && g != null ->
                if (g.lastModified() >= v.lastModified()) Clip(g, g.lastModified(), Kind.GIF)
                else Clip(v, v.lastModified(), Kind.VIDEO)
            g != null -> Clip(g, g.lastModified(), Kind.GIF)
            v != null -> Clip(v, v.lastModified(), Kind.VIDEO)
            else -> null
        }
    }

    private fun clearPending() {
        // Includes the fixed name used by earlier versions and any staged first frames.
        AvatarStore.root().listFiles { _, name -> name.startsWith("own-clip.pending.") }?.forEach { it.delete() }
    }

    fun init() {
        // a copy that was never used or cancelled (the app died in between) is of no use now
        clearPending()
        rescan()
    }

    fun rescan() {
        _current.value = resolveClip(clipFile(), gifClipFile())
        _poster.value = if (_current.value != null) AvatarStore.decodeBitmap(posterFile())?.asImageBitmap() else null
        _moods.value = AgentMood.values().mapNotNull { mood ->
            resolveClip(moodClipFile(mood), moodGifClipFile(mood))?.let { mood to it }
        }.toMap()
        _moodPosters.value = _moods.value.keys.mapNotNull { mood ->
            AvatarStore.decodeBitmap(moodPosterFile(mood))?.asImageBitmap()?.let { mood to it }
        }.toMap()
    }

    /** Stage the first frame before replacing the clip. Both files are in the avatar directory,
     * so a failed rename must leave the previous clip in place. */
    @Synchronized
    fun adopt(pending: Pending, mood: AgentMood? = null): Boolean {
        val target = if (pending.kind == Kind.GIF) {
            mood?.let(::moodGifClipFile) ?: gifClipFile()
        } else {
            mood?.let(::moodClipFile) ?: clipFile()
        }
        val alternate = if (pending.kind == Kind.GIF) {
            mood?.let(::moodClipFile) ?: clipFile()
        } else {
            mood?.let(::moodGifClipFile) ?: gifClipFile()
        }
        val still = mood?.let(::moodPosterFile) ?: posterFile()
        val staged = File(pending.file.path + ".png")
        try {
            if (!pending.file.isFile || pending.bytes !in 1L..MAX_BYTES ||
                pending.file.length() != pending.bytes
            ) {
                return false
            }
            if (pending.poster != null) {
                AvatarStore.write(staged, pending.poster)
                if (!staged.isFile || staged.length() == 0L) return false
            }
            if (!pending.file.renameTo(target)) return false
            // The new clip is in place; remove any previous clip stored under the other extension.
            if (alternate.exists()) runCatching { alternate.delete() }
            // The clip has been saved. A missing first frame must not leave the old one visible.
            runCatching<Unit> { if (pending.poster == null || !staged.renameTo(still)) still.delete() }
        } catch (_: Exception) {
            return false
        } finally {
            runCatching {
                staged.delete()
                File(staged.path + ".tmp").delete()
            }
        }
        rescan()
        return true
    }

    /** *Cancel* in the preview: the copy goes. */
    fun discard(pending: Pending) {
        runCatching { pending.file.delete() }
    }

    /** *Default face*: back to the studio face, or the built-in one. */
    fun clear(mood: AgentMood? = null) {
        if (mood == null) {
            clipFile().delete()
            gifClipFile().delete()
            posterFile().delete()
            AgentMood.values().forEach {
                moodClipFile(it).delete()
                moodGifClipFile(it).delete()
                moodPosterFile(it).delete()
            }
        } else {
            moodClipFile(mood).delete()
            moodGifClipFile(mood).delete()
            moodPosterFile(mood).delete()
        }
        clearPending()
        rescan()
    }

    /**
     * Looks at the picked file without copying it: the size from the provider, the container
     * and the length from the metadata, the codec from the first video track.
     */
    fun probe(context: Context, uri: Uri): Probe {
        val resolver = context.contentResolver
        var bytes: Long? = runCatching {
            resolver.openAssetFileDescriptor(uri, "r")?.use { it.length }
        }.getOrNull()?.takeIf { it >= 0 }
        if (bytes == null) {
            bytes = runCatching {
                resolver.query(uri, arrayOf(OpenableColumns.SIZE), null, null, null)?.use { c ->
                    if (c.moveToFirst() && !c.isNull(0)) c.getLong(0) else null
                }
            }.getOrNull()
        }
        // Check GIF magic bytes first so animated GIFs are inspected without MediaExtractor.
        val gifProbe = runCatching {
            resolver.openInputStream(uri)?.use { raw ->
                val stream = raw.buffered()
                stream.mark(16)
                val header = ByteArray(6)
                val n = GifClip.readFully(stream, header)
                if (n < 6 || !GifClip.isGifMagic(header, n)) return@use null
                stream.reset()
                if (bytes != null && bytes > MAX_BYTES) {
                    return@use if (GifClip.readScreen(stream) != null) {
                        Probe(GIF, GIF, 1_000L, bytes)
                    } else {
                        Probe(GIF, null, null, bytes)
                    }
                }
                when (val info = GifClip.inspect(stream, MAX_BYTES)) {
                    is GifClip.Inspection.Animated -> Probe(GIF, GIF, info.durationMs, bytes ?: info.bytes)
                    GifClip.Inspection.TooLarge -> Probe(GIF, GIF, 1_000L, null, overSizeLimit = true)
                    is GifClip.Inspection.Static, GifClip.Inspection.Invalid -> Probe(GIF, null, null, bytes)
                }
            }
        }.onFailure { AppLogger.info(TAG, "gif probe: ${it.message}") }.getOrNull()
        if (gifProbe != null) return gifProbe

        var container: String? = null
        var durationMs: Long? = null
        runCatching {
            val r = MediaMetadataRetriever()
            try {
                r.setDataSource(context, uri)
                container = r.extractMetadata(MediaMetadataRetriever.METADATA_KEY_MIMETYPE)
                durationMs = r.extractMetadata(MediaMetadataRetriever.METADATA_KEY_DURATION)?.toLongOrNull()
            } finally {
                r.release()
            }
        }.onFailure { AppLogger.info(TAG, "metadata: ${it.message}") }
        var codec: String? = null
        runCatching {
            val x = MediaExtractor()
            try {
                x.setDataSource(context, uri, null)
                for (i in 0 until x.trackCount) {
                    val mime = x.getTrackFormat(i).getString(MediaFormat.KEY_MIME) ?: continue
                    if (mime.startsWith("video/")) { codec = mime; break }
                }
            } finally {
                x.release()
            }
        }.onFailure { AppLogger.info(TAG, "tracks: ${it.message}") }
        return Probe(container, codec, durationMs, bytes)
    }

    /**
     * Copies [input] into [dst], but never more than [limit] bytes: the copy stops as soon as
     * the limit is passed, the partial file is deleted and null comes back, so a provider that
     * gave no size up front cannot fill the disk with a long clip. Otherwise the byte count.
     */
    internal fun copyBounded(input: InputStream, dst: File, limit: Long = MAX_BYTES): Long? {
        // A first imported clip need not have a generated studio avatar before it.
        dst.parentFile?.let { parent ->
            if (!parent.isDirectory && !parent.mkdirs() && !parent.isDirectory) {
                throw IOException("Cannot create the avatar directory")
            }
        }
        var copied = 0L
        var over = false
        val buffer = ByteArray(64 * 1024)
        FileOutputStream(dst).use { out ->
            while (true) {
                val n = input.read(buffer)
                if (n < 0) break
                if (copied + n > limit) { over = true; break }
                out.write(buffer, 0, n)
                copied += n
            }
        }
        if (over) { dst.delete(); return null }
        return copied
    }

    /**
     * Verifies the platform decoder can animate [file] and returns its first frame scaled down
     * to [AvatarStore.STORED_PX]. Returns null if the GIF is corrupted or cannot animate.
     */
    @Suppress("DEPRECATION")
    private fun decodeGifPoster(file: File): Bitmap? = runCatching {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            val source = ImageDecoder.createSource(file)
            val drawable = ImageDecoder.decodeDrawable(source) { decoder, info, _ ->
                val maxSide = maxOf(info.size.width, info.size.height)
                if (maxSide > AvatarStore.STORED_PX) {
                    val scale = AvatarStore.STORED_PX.toFloat() / maxSide
                    decoder.setTargetSize(
                        maxOf(1, (info.size.width * scale).toInt()),
                        maxOf(1, (info.size.height * scale).toInt()),
                    )
                }
            }
            if (drawable !is AnimatedImageDrawable ||
                drawable.intrinsicWidth <= 0 ||
                drawable.intrinsicHeight <= 0
            ) {
                return@runCatching null
            }
            ImageDecoder.decodeBitmap(ImageDecoder.createSource(file)) { decoder, info, _ ->
                decoder.allocator = ImageDecoder.ALLOCATOR_SOFTWARE
                val maxSide = maxOf(info.size.width, info.size.height)
                if (maxSide > AvatarStore.STORED_PX) {
                    val scale = AvatarStore.STORED_PX.toFloat() / maxSide
                    decoder.setTargetSize(
                        maxOf(1, (info.size.width * scale).toInt()),
                        maxOf(1, (info.size.height * scale).toInt()),
                    )
                }
            }
        } else {
            file.inputStream().use(GifClip::inspectForMovie) ?: return@runCatching null
            val movie = Movie.decodeFile(file.path)
            if (movie == null || movie.width() <= 0 || movie.height() <= 0) return@runCatching null
            val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeFile(file.path, bounds)
            val maxSide = maxOf(bounds.outWidth, bounds.outHeight)
            if (maxSide <= 0) return@runCatching null
            var sample = 1
            while (maxSide / (sample * 2) >= AvatarStore.STORED_PX) sample *= 2
            BitmapFactory.decodeFile(file.path, BitmapFactory.Options().apply { inSampleSize = sample })
        }
    }.onFailure { AppLogger.info(TAG, "gif decode: ${it.message}") }.getOrNull()

    /**
     * The whole import: a look first, and a clip the rule refuses never touches the disk; one it
     * takes is copied into the avatar directory as a pending file, its first frame decoded, and
     * handed back for the preview.
     */
    fun import(context: Context, uri: Uri): Outcome {
        val probe = probe(context, uri)
        check(probe)?.let { return Outcome.Refused(it, probe) }
        val kind = if (probe.videoCodec == GIF) Kind.GIF else Kind.VIDEO
        val ext = if (kind == Kind.GIF) "gif" else "mp4"
        // A late confirmation or cancellation must not act on the next preview's file.
        val dst = File(AvatarStore.root(), "own-clip.pending.${UUID.randomUUID()}.$ext")
        try {
            val input = context.contentResolver.openInputStream(uri) ?: return Outcome.Failed("cannot open")
            // The provider gave no size up front (or a wrong one) and the file turned out larger:
            // the copy stopped at the limit, so the real size is unknown and stays null.
            val copied = input.use { copyBounded(it, dst) }
                ?: return Outcome.Refused(Refusal.TOO_LARGE, probe.copy(bytes = null))
            val poster = if (kind == Kind.GIF) {
                decodeGifPoster(dst) ?: run {
                    dst.delete()
                    return Outcome.Failed("cannot decode gif")
                }
            } else {
                runCatching {
                    val r = MediaMetadataRetriever()
                    try {
                        r.setDataSource(dst.path)
                        r.getFrameAtTime(0, MediaMetadataRetriever.OPTION_CLOSEST_SYNC)
                    } finally {
                        r.release()
                    }
                }.onFailure { AppLogger.info(TAG, "first frame: ${it.message}") }.getOrNull()
            }
            return Outcome.Ready(Pending(dst, poster, probe.durationMs ?: 0L, copied, kind))
        } catch (e: Exception) {
            AppLogger.warning(TAG, "import: ${e.message}")
            dst.delete()
            return Outcome.Failed(e.message ?: "cannot read")
        }
    }
}
