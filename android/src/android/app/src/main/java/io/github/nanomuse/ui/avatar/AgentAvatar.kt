package io.github.nanomuse.ui.avatar

import android.graphics.Canvas
import android.graphics.ImageDecoder
import android.graphics.Movie
import android.graphics.drawable.AnimatedImageDrawable
import android.os.Build
import android.os.SystemClock
import android.view.View
import android.view.ViewGroup
import android.widget.ImageView
import androidx.annotation.DrawableRes
import androidx.annotation.RawRes
import androidx.annotation.RequiresApi
import androidx.compose.animation.Crossfade
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.keyframes
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.openminis.app.R
import com.openminis.app.config.confirm.ConfigConfirmationGate
import com.openminis.app.offload.OffloadPermissionManager
import com.openminis.app.service.SessionActivityTracker
import com.openminis.app.service.ToolOutcome
import io.github.nanomuse.avatar.AvatarStore
import io.github.nanomuse.avatar.GifClip
import io.github.nanomuse.avatar.OwnClip
import io.github.nanomuse.avatar.OwnPhoto
import java.io.File
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext

/**
 * What the face is doing. The built-in character — a small pale-yellow dragon, drawn and posed
 * with qwen-image-3.0-pro and animated with MiniMax-H3 (the 0.1.21 defaults; a user's own face now
 * comes from qwen-image-3.0 and wan2.2-i2v-flash, the same way) —
 * has a still per mood and a 4-second looping clip for the four moods that last long enough
 * to move; a custom face has a picture per mood when the image model could pose it.
 */
enum class AgentMood(@DrawableRes val drawable: Int, @RawRes val motion: Int?) {
    IDLE(R.drawable.nm_avatar_idle, R.raw.nm_motion_idle),
    WORKING(R.drawable.nm_avatar_working, R.raw.nm_motion_working),
    WAITING(R.drawable.nm_avatar_waiting, R.raw.nm_motion_waiting),
    HAPPY(R.drawable.nm_avatar_happy, R.raw.nm_motion_happy),
    ERROR(R.drawable.nm_avatar_error, null),
}

private const val HAPPY_AFTERGLOW_MS = 3_000L
private const val ERROR_AFTERGLOW_MS = 4_000L

/**
 * The mood of the chat header, derived from the session's own streaming flag and the app-wide
 * "it needs you" gates. Nothing here is new state: waiting comes from the permission and config
 * confirmation queues, working from [isStreaming], and the short smile / wince after a turn ends
 * is the only thing remembered locally.
 */
@Composable
fun rememberAgentMood(isStreaming: Boolean, error: String?, sessionId: String? = null): AgentMood {
    val pendingPermission by OffloadPermissionManager.pendingRequest.collectAsState()
    val pendingAndroidPermission by OffloadPermissionManager.pendingAndroidPermission.collectAsState()
    val pendingSettingsGate by OffloadPermissionManager.pendingSettingsGate.collectAsState()
    val pendingConfig by ConfigConfirmationGate.pending.collectAsState()
    val pendingRiskRaw by io.github.nanomuse.guard.RiskGate.pending.collectAsState()
    val pendingRisk = pendingRiskRaw?.takeIf { sessionId == null || it.sessionId == sessionId }
    val globalWaiting = (sessionId == null || isStreaming) && (
        pendingPermission != null || pendingAndroidPermission != null ||
            pendingSettingsGate != null || pendingConfig != null
        )
    val waiting = globalWaiting || pendingRisk != null

    // The tracker's last tool outcome is sticky across turns, so only an outcome that landed
    // during *this* run may colour the afterglow: a plain reply after an old failure is a
    // success, not a second wince.
    var runOutcome by remember(sessionId) { mutableStateOf<ToolOutcome?>(null) }
    LaunchedEffect(isStreaming, sessionId) {
        if (isStreaming) {
            runOutcome = null
            if (sessionId != null) {
                SessionActivityTracker.sessionTools.collect { map ->
                    val o = map[sessionId]?.lastOutcome ?: ToolOutcome.Unknown
                    if (o != ToolOutcome.Unknown) runOutcome = o
                }
            } else {
                SessionActivityTracker.lastToolOutcome.collect { o ->
                    if (o != ToolOutcome.Unknown) runOutcome = o
                }
            }
        }
    }

    var afterglow by remember(sessionId) { mutableStateOf<AgentMood?>(null) }
    var previousStreaming by remember(sessionId) { mutableStateOf(isStreaming) }
    LaunchedEffect(isStreaming, sessionId) {
        if (previousStreaming && !isStreaming) {
            val outcome = runOutcome
            val failed = error != null || outcome == ToolOutcome.Error || outcome == ToolOutcome.Timeout
            // A run the user stopped ends quietly: no smile, no wince.
            if (outcome != ToolOutcome.Cancelled) {
                afterglow = if (failed) AgentMood.ERROR else AgentMood.HAPPY
                delay(if (failed) ERROR_AFTERGLOW_MS else HAPPY_AFTERGLOW_MS)
                afterglow = null
            }
        }
        previousStreaming = isStreaming
    }

    // Drawing a new face is work too (the chat's "change your avatar" flow).
    val avatarStage by io.github.nanomuse.avatar.AvatarFlow.stage.collectAsState()
    val avatarSlots by io.github.nanomuse.avatar.AvatarStudio.slots.collectAsState()
    val drawing = (sessionId == null || isStreaming) && (
        avatarStage is io.github.nanomuse.avatar.AvatarFlow.Stage.Finalizing ||
            (avatarStage is io.github.nanomuse.avatar.AvatarFlow.Stage.Choosing && avatarSlots.any { it is io.github.nanomuse.avatar.AvatarStudio.Slot.Loading })
        )

    return when {
        waiting -> AgentMood.WAITING
        isStreaming || drawing -> AgentMood.WORKING
        else -> afterglow ?: AgentMood.IDLE
    }
}

/**
 * The face at [size]: the built-in dragon, or the user's own picture set from Settings →
 * Appearance. It cross-fades between moods and moves the way Muse's does — a slow breath at
 * rest, a busy bob while working, a curious tilt while waiting, a pop when it is pleased and a
 * quick shake when something failed. Tapping it opens the appearance page. A clip of the
 * person's own ([io.github.nanomuse.avatar.OwnClip]) plays over the still for every mood.
 */
@Composable
fun AgentAvatar(
    mood: AgentMood,
    size: Dp,
    modifier: Modifier = Modifier,
    contentDescription: String? = null,
    onClick: (() -> Unit)? = null,
) {
    val custom by AvatarStore.current.collectAsState()
    val emoji by AvatarStore.emoji.collectAsState()
    val ownPhoto by OwnPhoto.current.collectAsState()
    val clips by io.github.nanomuse.avatar.AvatarMotion.clips.collectAsState()
    val ownClip by io.github.nanomuse.avatar.OwnClip.current.collectAsState()
    val ownPoster by io.github.nanomuse.avatar.OwnClip.poster.collectAsState()
    val ownMoods by io.github.nanomuse.avatar.OwnClip.moods.collectAsState()
    val ownMoodPosters by io.github.nanomuse.avatar.OwnClip.moodPosters.collectAsState()
    val density = LocalDensity.current
    val motion = rememberInfiniteTransition(label = "avatarMotion")

    // Rest: a slow, barely visible breath. Working: a quicker one, plus a bob.
    val breath by motion.animateFloat(
        initialValue = 0f, targetValue = 1f,
        animationSpec = infiniteRepeatable(
            tween(durationMillis = if (mood == AgentMood.WORKING) 700 else 2600, easing = FastOutSlowInEasing),
            RepeatMode.Reverse,
        ),
        label = "breath",
    )
    // Waiting: a gentle side-to-side tilt, as if listening.
    val tilt by motion.animateFloat(
        initialValue = -1f, targetValue = 1f,
        animationSpec = infiniteRepeatable(tween(durationMillis = 1100, easing = FastOutSlowInEasing), RepeatMode.Reverse),
        label = "tilt",
    )
    // Happy: one springy pop on arrival. Error: one short shake.
    val pop = remember { Animatable(1f) }
    val shake = remember { Animatable(0f) }
    LaunchedEffect(mood) {
        when (mood) {
            AgentMood.HAPPY -> {
                pop.snapTo(1f)
                pop.animateTo(1.14f, spring(dampingRatio = Spring.DampingRatioMediumBouncy, stiffness = Spring.StiffnessMedium))
                pop.animateTo(1f, spring(dampingRatio = Spring.DampingRatioLowBouncy, stiffness = Spring.StiffnessLow))
            }
            AgentMood.ERROR -> {
                shake.snapTo(0f)
                shake.animateTo(
                    0f,
                    keyframes {
                        durationMillis = 420
                        -1f at 60 using LinearEasing
                        1f at 140 using LinearEasing
                        -0.6f at 220 using LinearEasing
                        0.6f at 300 using LinearEasing
                        0f at 420
                    },
                )
            }
            else -> { pop.snapTo(1f); shake.snapTo(0f) }
        }
    }

    val scale = when (mood) {
        AgentMood.WORKING -> 1f + 0.045f * breath
        AgentMood.HAPPY -> pop.value
        else -> 1f + 0.018f * breath
    }
    val bobPx = if (mood == AgentMood.WORKING) with(density) { (-2.5).dp.toPx() } * breath else 0f
    val shakePx = with(density) { 3.dp.toPx() } * shake.value
    val rotation = if (mood == AgentMood.WAITING) 4f * tilt else 0f

    val base = modifier
        .size(size)
        .graphicsLayer {
            scaleX = scale
            scaleY = scale
            translationY = bobPx
            translationX = shakePx
            rotationZ = rotation
        }
        .clip(CircleShape)
    val own = ownClip
    androidx.compose.foundation.layout.Box(if (onClick != null) base.clickable(onClick = onClick) else base) {
        Crossfade(
            targetState = mood,
            animationSpec = tween(durationMillis = 260),
            label = "avatarMood",
            modifier = Modifier.size(size),
        ) { current ->
            val photo = ownPhoto.image
            val still = photo ?: custom?.forMood(current)
            val moodOwn = ownMoods[current]
            val poster = ownMoodPosters[current] ?: ownPoster
            if (still != null) {
                Image(
                    bitmap = still,
                    contentDescription = contentDescription,
                    contentScale = ContentScale.Crop,
                    modifier = Modifier.size(size),
                )
                // The clip for this mood, when the video model has made one: it plays over the
                // still and shows only once its first frame is on screen, so nothing flickers.
                // A clip of the person's own stands in for all of them (below, outside the fade).
                val clip = if (photo == null && own == null && moodOwn == null) clips[current] else null
                if (clip != null) {
                    androidx.compose.runtime.key(clip.path) {
                        LoopingClip(key = clip.path, modifier = Modifier.size(size)) { it.setDataSource(clip.path) }
                    }
                }
            } else if ((moodOwn != null || own != null) && poster != null) {
                // No studio face: the clip's first frame is the still, for every mood.
                Image(
                    bitmap = poster,
                    contentDescription = contentDescription,
                    contentScale = ContentScale.Crop,
                    modifier = Modifier.size(size),
                )
            } else if (emoji != null) {
                Image(
                    bitmap = remember(emoji) { io.github.nanomuse.avatar.EmojiPortrait.bitmap(emoji!!).asImageBitmap() },
                    contentDescription = contentDescription,
                    contentScale = ContentScale.Crop,
                    modifier = Modifier.size(size),
                )
            } else {
                Image(
                    painter = painterResource(current.drawable),
                    contentDescription = contentDescription,
                    contentScale = ContentScale.Crop,
                    modifier = Modifier.size(size),
                )
                // The built-in character ships with its clips, so it moves without a video model.
                val res = if (own == null && moodOwn == null) current.motion else null
                if (res != null) {
                    val context = androidx.compose.ui.platform.LocalContext.current
                    androidx.compose.runtime.key(res) {
                        LoopingClip(key = "raw:$res", modifier = Modifier.size(size)) { player ->
                            context.resources.openRawResourceFd(res).use { fd -> player.setDataSource(fd.fileDescriptor, fd.startOffset, fd.length) }
                        }
                    }
                }
            }
            if (moodOwn != null) {
                androidx.compose.runtime.key(moodOwn.key) {
                    LoopingOwnClip(clip = moodOwn, modifier = Modifier.size(size))
                }
            }
        }
        // The person's own clip (#324): one clip for every mood, so it sits outside the mood
        // fade and keeps playing while the still under it changes.
        if (own != null && ownMoods[mood] == null) {
            androidx.compose.runtime.key(own.key) {
                LoopingOwnClip(clip = own, modifier = Modifier.size(size))
            }
        }
    }
}

/**
 * The face on its pale disc, the way both headers show it. Every face — the built-in dragon
 * too — brings its own white background and fills the disc.
 */
@Composable
fun AgentAvatarDisc(
    mood: AgentMood,
    discSize: Dp,
    modifier: Modifier = Modifier,
    contentDescription: String? = null,
    onClick: (() -> Unit)? = null,
) {
    androidx.compose.foundation.layout.Box(
        modifier = modifier
            .size(discSize)
            .clip(CircleShape)
            .background(io.github.nanomuse.ui.home.avatarDiscColor()),
        contentAlignment = androidx.compose.ui.Alignment.Center,
    ) {
        AgentAvatar(
            mood = mood,
            size = discSize,
            contentDescription = contentDescription,
            onClick = onClick,
        )
    }
}

/**
 * A muted, looping MP4 on a [android.view.TextureView] — the platform player, no extra
 * dependency; the clips are small H.264 files the video model made. Transparent until the first
 * frame renders, paused while the app is in the background, released with the surface.
 */
@Composable
internal fun LoopingClip(key: String, modifier: Modifier = Modifier, open: (android.media.MediaPlayer) -> Unit) {
    var ready by remember(key) { mutableStateOf(false) }
    val player = remember(key) { android.media.MediaPlayer() }
    val lifecycle = androidx.lifecycle.compose.LocalLifecycleOwner.current.lifecycle
    androidx.compose.runtime.DisposableEffect(key) {
        val observer = androidx.lifecycle.LifecycleEventObserver { _, event ->
            runCatching {
                when (event) {
                    androidx.lifecycle.Lifecycle.Event.ON_PAUSE -> if (player.isPlaying) player.pause()
                    androidx.lifecycle.Lifecycle.Event.ON_RESUME -> if (ready && !player.isPlaying) player.start()
                    else -> {}
                }
            }
        }
        lifecycle.addObserver(observer)
        onDispose {
            lifecycle.removeObserver(observer)
            runCatching { player.release() }
        }
    }
    androidx.compose.ui.viewinterop.AndroidView(
        factory = { ctx ->
            android.view.TextureView(ctx).apply {
                isOpaque = false
                surfaceTextureListener = object : android.view.TextureView.SurfaceTextureListener {
                    override fun onSurfaceTextureAvailable(surface: android.graphics.SurfaceTexture, width: Int, height: Int) {
                        runCatching {
                            player.reset()
                            open(player)
                            player.setSurface(android.view.Surface(surface))
                            player.isLooping = true
                            player.setVolume(0f, 0f)
                            player.setVideoScalingMode(android.media.MediaPlayer.VIDEO_SCALING_MODE_SCALE_TO_FIT_WITH_CROPPING)
                            player.setOnPreparedListener { it.start() }
                            player.setOnInfoListener { _, what, _ ->
                                if (what == android.media.MediaPlayer.MEDIA_INFO_VIDEO_RENDERING_START) ready = true
                                false
                            }
                            player.setOnErrorListener { _, _, _ -> true }
                            player.prepareAsync()
                        }
                    }
                    override fun onSurfaceTextureSizeChanged(surface: android.graphics.SurfaceTexture, width: Int, height: Int) {}
                    override fun onSurfaceTextureUpdated(surface: android.graphics.SurfaceTexture) {}
                    override fun onSurfaceTextureDestroyed(surface: android.graphics.SurfaceTexture): Boolean {
                        runCatching { player.setSurface(null) }
                        return true
                    }
                }
            }
        },
        modifier = modifier.graphicsLayer { alpha = if (ready) 1f else 0f },
    )
}

@Composable
internal fun LoopingOwnClip(clip: OwnClip.Clip, modifier: Modifier = Modifier) {
    if (clip.kind == OwnClip.Kind.GIF) {
        LoopingGif(key = clip.key, file = clip.file, modifier = modifier)
    } else {
        LoopingClip(key = clip.key, modifier = modifier) { it.setDataSource(clip.file.path) }
    }
}

/**
 * A looping animated GIF cropped to the avatar circle. Uses [ImageDecoder] and
 * [AnimatedImageDrawable] on Android 9+ (streamed natively by Skia) and falls back to
 * [Movie] on Android 8. Pauses when the lifecycle pauses and paints the avatar disc tone
 * behind the frames once loaded so transparent GIFs do not bleed the still underneath.
 */
@Composable
internal fun LoopingGif(key: String, file: File, modifier: Modifier = Modifier) {
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
        AnimatedGifView(key = key, file = file, modifier = modifier)
    } else {
        LegacyGifBox(key = key, file = file, modifier = modifier)
    }
}

@RequiresApi(Build.VERSION_CODES.P)
@Composable
private fun AnimatedGifView(key: String, file: File, modifier: Modifier) {
    val discColor = io.github.nanomuse.ui.home.avatarDiscColor()
    val drawable by produceState<AnimatedImageDrawable?>(initialValue = null, key) {
        value = withContext(Dispatchers.IO) {
            runCatching {
                val decoded = ImageDecoder.decodeDrawable(ImageDecoder.createSource(file)) { decoder, info, _ ->
                    val maxSide = maxOf(info.size.width, info.size.height)
                    if (maxSide > AvatarStore.STORED_PX) {
                        val scale = AvatarStore.STORED_PX.toFloat() / maxSide
                        decoder.setTargetSize(
                            maxOf(1, (info.size.width * scale).toInt()),
                            maxOf(1, (info.size.height * scale).toInt()),
                        )
                    }
                }
                (decoded as? AnimatedImageDrawable)?.apply {
                    repeatCount = AnimatedImageDrawable.REPEAT_INFINITE
                }
            }.getOrNull()
        }
    }
    val lifecycle = androidx.lifecycle.compose.LocalLifecycleOwner.current.lifecycle
    var resumed by remember(key) {
        mutableStateOf(lifecycle.currentState.isAtLeast(androidx.lifecycle.Lifecycle.State.RESUMED))
    }
    DisposableEffect(key, drawable) {
        val current = drawable
        val observer = androidx.lifecycle.LifecycleEventObserver { _, event ->
            when (event) {
                androidx.lifecycle.Lifecycle.Event.ON_PAUSE -> {
                    resumed = false
                    current?.stop()
                }
                androidx.lifecycle.Lifecycle.Event.ON_RESUME -> {
                    resumed = true
                    current?.start()
                }
                else -> {}
            }
        }
        lifecycle.addObserver(observer)
        onDispose {
            lifecycle.removeObserver(observer)
            current?.stop()
        }
    }
    if (drawable != null) {
        androidx.compose.ui.viewinterop.AndroidView(
            factory = { ctx ->
                ImageView(ctx).apply {
                    layoutParams = ViewGroup.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT,
                        ViewGroup.LayoutParams.MATCH_PARENT,
                    )
                    scaleType = ImageView.ScaleType.CENTER_CROP
                    addOnAttachStateChangeListener(object : View.OnAttachStateChangeListener {
                        override fun onViewAttachedToWindow(v: View) {
                            val anim = (v as? ImageView)?.drawable as? AnimatedImageDrawable
                            if (lifecycle.currentState.isAtLeast(androidx.lifecycle.Lifecycle.State.RESUMED)) {
                                anim?.start()
                            }
                        }

                        override fun onViewDetachedFromWindow(v: View) {
                            ((v as? ImageView)?.drawable as? AnimatedImageDrawable)?.stop()
                        }
                    })
                }
            },
            update = { view ->
                val anim = drawable
                if (view.drawable !== anim) {
                    (view.drawable as? AnimatedImageDrawable)?.stop()
                    view.setImageDrawable(anim)
                }
                if (resumed && view.isAttachedToWindow) anim?.start() else anim?.stop()
            },
            modifier = modifier.background(discColor),
        )
    }
}

@Suppress("DEPRECATION")
@Composable
private fun LegacyGifBox(key: String, file: File, modifier: Modifier) {
    val discColor = io.github.nanomuse.ui.home.avatarDiscColor()
    val loaded by produceState<Pair<Movie, Int>?>(initialValue = null, key) {
        value = withContext(Dispatchers.IO) {
            runCatching {
                val movie = Movie.decodeFile(file.path) ?: return@runCatching null
                if (movie.width() <= 0 || movie.height() <= 0) return@runCatching null
                val fallback = file.inputStream().use {
                    (GifClip.inspect(it, OwnClip.MAX_BYTES) as? GifClip.Inspection.Animated)?.durationMs?.toInt()
                }
                val duration = movie.duration().takeIf { it > 0 } ?: fallback?.takeIf { it > 0 } ?: 1_000
                movie to duration
            }.getOrNull()
        }
    }
    val lifecycle = androidx.lifecycle.compose.LocalLifecycleOwner.current.lifecycle
    var resumed by remember(key) {
        mutableStateOf(lifecycle.currentState.isAtLeast(androidx.lifecycle.Lifecycle.State.RESUMED))
    }
    DisposableEffect(key) {
        val observer = androidx.lifecycle.LifecycleEventObserver { _, event ->
            when (event) {
                androidx.lifecycle.Lifecycle.Event.ON_PAUSE -> resumed = false
                androidx.lifecycle.Lifecycle.Event.ON_RESUME -> resumed = true
                else -> {}
            }
        }
        lifecycle.addObserver(observer)
        onDispose { lifecycle.removeObserver(observer) }
    }
    val pair = loaded
    if (pair != null) {
        androidx.compose.ui.viewinterop.AndroidView(
            factory = { ctx ->
                LegacyGifView(ctx).apply {
                    layoutParams = ViewGroup.LayoutParams(
                        ViewGroup.LayoutParams.MATCH_PARENT,
                        ViewGroup.LayoutParams.MATCH_PARENT,
                    )
                }
            },
            update = { view ->
                view.setMovie(pair.first, pair.second)
                view.setPlaying(resumed)
            },
            modifier = modifier.background(discColor),
        )
    }
}

@Suppress("DEPRECATION")
private class LegacyGifView(context: android.content.Context) : View(context) {
    private var movie: Movie? = null
    private var durationMs = 1_000
    private var playing = false
    private var startUptimeMs = 0L

    init {
        setLayerType(LAYER_TYPE_SOFTWARE, null)
    }

    fun setMovie(next: Movie, duration: Int) {
        if (movie === next && durationMs == duration) return
        movie = next
        durationMs = maxOf(1, duration)
        startUptimeMs = SystemClock.uptimeMillis()
        invalidate()
    }

    fun setPlaying(active: Boolean) {
        if (playing == active) return
        playing = active
        if (active) {
            startUptimeMs = SystemClock.uptimeMillis()
            postInvalidateOnAnimation()
        }
    }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        if (playing) postInvalidateOnAnimation()
    }

    override fun onDraw(canvas: Canvas) {
        val m = movie ?: return
        val mw = m.width().toFloat()
        val mh = m.height().toFloat()
        if (mw <= 0f || mh <= 0f || width <= 0 || height <= 0) return
        val now = SystemClock.uptimeMillis()
        if (startUptimeMs == 0L) startUptimeMs = now
        val rel = ((now - startUptimeMs) % durationMs).toInt()
        m.setTime(rel)
        val scale = maxOf(width / mw, height / mh)
        val dx = (width - mw * scale) / 2f
        val dy = (height - mh * scale) / 2f
        canvas.save()
        canvas.translate(dx, dy)
        canvas.scale(scale, scale)
        m.draw(canvas, 0f, 0f)
        canvas.restore()
        if (playing && isAttachedToWindow) postInvalidateOnAnimation()
    }
}
