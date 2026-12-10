package io.github.nanomuse.hands

import android.animation.ValueAnimator
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Outline
import android.graphics.Paint
import android.graphics.PixelFormat
import android.graphics.RectF
import android.graphics.SweepGradient
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.text.TextUtils
import android.util.TypedValue
import android.view.Gravity
import android.view.MotionEvent
import android.view.ScaleGestureDetector
import android.view.View
import android.view.ViewConfiguration
import android.view.ViewOutlineProvider
import android.view.VelocityTracker
import android.view.WindowManager
import android.view.animation.DecelerateInterpolator
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import androidx.compose.ui.graphics.asAndroidBitmap
import com.openminis.app.R
import com.openminis.app.logging.AppLogger
import io.github.nanomuse.avatar.AvatarStore
import io.github.nanomuse.ui.avatar.AgentMood
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * Foreground runs use the capsule over the operated app: the face in a slowly turning
 * three-hue ring, activity bars, the current step and **Stop**. Background runs omit that top
 * capsule and automatically open a secure, draggable, read-only screen window with Stop,
 * pause and handover controls. When the hands need the user, either presentation becomes an
 * approval or handover card. These are plain views in a `TYPE_APPLICATION_OVERLAY` window, so
 * they live outside any Activity; every call is safe from any thread.
 *
 * The capsule hides itself for the instant a screenshot is taken ([hideForCapture]), so the
 * screen model never sees it and cannot tap its own Stop button. The model still cannot see
 * what is under it, so a gesture it asks for may land where the capsule is: for the length of
 * every injected gesture the window lets touches through ([passThrough]), and when the target
 * is under the capsule it first moves to the other end of the screen ([dodge]) so the ring
 * drawn there ([stage]) can be seen.
 *
 * The [stage] — the glow along the edges and the ring at the point about to be tapped — is a
 * second, full-screen window that never takes a touch, added first so the capsule stays on top.
 */
class HandsCapsule(
    private val context: Context,
    showStage: Boolean = true,
    private val overlayMode: Hands.BackgroundOverlayMode = Hands.BackgroundOverlayMode.CHAT_ONLY,
) {
    private val main = Handler(Looper.getMainLooper())
    private val wm = context.getSystemService(Context.WINDOW_SERVICE) as WindowManager
    private val backgroundPreview = !showStage
    private var previewExpanded = overlayMode == Hands.BackgroundOverlayMode.PREVIEW
    private var root: LinearLayout? = null
    private var headerPill: LinearLayout? = null
    private var textsBox: LinearLayout? = null
    private var decisionsRow: LinearLayout? = null
    private var params: WindowManager.LayoutParams? = null
    private var titleView: TextView? = null
    private var detailView: TextView? = null
    private var continueBtn: TextView? = null
    private var openBtn: TextView? = null
    private var allowBtn: TextView? = null
    private var denyBtn: TextView? = null
    private var offerPhoneBtn: TextView? = null
    private var ring: RingView? = null
    private var bars: BarsView? = null
    private var pane: HandsPreviewPanel? = null
    private var previewHost: FrameLayout? = null
    private var previewMenuBtn: IconGlyphView? = null
    private var previewActionBar: LinearLayout? = null
    private var compactExpandBtn: IconGlyphView? = null
    private var compactStopBtn: IconGlyphView? = null
    private var cardStopBtn: TextView? = null
    private var pauseBtn: IconGlyphView? = null
    private var phoneBtn: IconGlyphView? = null
    private var overlayMenuVisible = false
    private val hideOverlayMenu = Runnable { setOverlayMenuVisible(false) }
    var canHandOff: () -> Boolean = { false }
    var onPhone: (() -> Unit)? = null
    private var paused = false
    private var workingTitle = ""
    private var overlayScale = Hands.overlayScale(context)
    private var windowAnimator: ValueAnimator? = null
    var previewAllowed: () -> Boolean = { false }
    internal var capturePreview: () -> PreviewCapture<Bitmap> = { PreviewCapture.Pending }
    var togglePause: () -> Boolean = { false }

    private fun setOverlayMenuVisible(visible: Boolean) {
        main.removeCallbacks(hideOverlayMenu)
        overlayMenuVisible = visible
        previewActionBar?.visibility = if (visible) View.VISIBLE else View.GONE
        previewMenuBtn?.alpha = if (visible) 0.96f else 0.72f
        if (visible) {
            phoneBtn?.visibility = if (canHandOff()) View.VISIBLE else View.GONE
            phoneBtn?.isEnabled = canHandOff()
            main.postDelayed(hideOverlayMenu, OVERLAY_MENU_TIMEOUT_MS)
        }
    }

    private fun collapsePreview() {
        setOverlayMenuVisible(false)
        pane?.expanded(false)
        previewHost?.visibility = View.GONE
    }

    private fun backgroundCardWidth(): Int {
        val maxW = context.resources.displayMetrics.widthPixels - dp(24)
        return (dp(236) * overlayScale).toInt().coerceIn(dp(196), minOf(maxW, dp(300)))
    }

    private fun backgroundPreviewSize(): Pair<Int, Int> {
        val dm = context.resources.displayMetrics
        val maxW = minOf(dm.widthPixels - dp(24), dp(240))
        val w = (dp(148) * overlayScale).toInt().coerceIn(dp(112), maxW)
        val ratio = if (dm.widthPixels > 0 && dm.heightPixels > 0) {
            (dm.heightPixels.toFloat() / dm.widthPixels.toFloat()).coerceIn(1.35f, 2.25f)
        } else {
            1.9f
        }
        val maxH = (dm.heightPixels * 0.46f).toInt().coerceAtLeast(dp(180))
        val h = (w * ratio).toInt().coerceIn(dp(168), maxH)
        return w to h
    }

    private fun applyOverlayScale(nextScale: Float) {
        overlayScale = Hands.setOverlayScale(context, nextScale)
        val (_, previewH) = backgroundPreviewSize()
        previewHost?.layoutParams = (previewHost?.layoutParams as? LinearLayout.LayoutParams
            ?: LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, previewH)).apply {
            height = previewH
        }
        previewHost?.requestLayout()
        applyBackgroundLayout(cardMode = decisionsRow?.visibility == View.VISIBLE)
    }

    /**
     * Switches the background overlay between:
     * - Frameless live screen preview (`!cardMode && previewExpanded`): edge-to-edge rounded screen
     *   with zero step/goal text and only a single compact corner icon that reveals an icon-only
     *   control strip inside the preview.
     * - Slim compact pill (`!cardMode && !previewExpanded`): breathing ring + concise icon controls.
     * - Decision / handover card (`cardMode`): full approval or takeover prompt with clear buttons.
     */
    private fun applyBackgroundLayout(cardMode: Boolean) {
        if (!backgroundPreview) return
        val showPreview = !cardMode && previewExpanded
        val compact = !cardMode && !previewExpanded
        val (previewW, previewH) = backgroundPreviewSize()
        previewHost?.layoutParams = (previewHost?.layoutParams as? LinearLayout.LayoutParams
            ?: LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, previewH)).apply {
            width = LinearLayout.LayoutParams.MATCH_PARENT
            height = previewH
        }
        previewHost?.visibility = if (showPreview) View.VISIBLE else View.GONE
        pane?.expanded(showPreview)
        if (!showPreview) setOverlayMenuVisible(false)

        headerPill?.visibility = if (showPreview) View.GONE else View.VISIBLE
        decisionsRow?.visibility = if (cardMode) View.VISIBLE else View.GONE
        ring?.visibility = if (compact) View.VISIBLE else View.GONE
        compactExpandBtn?.visibility = if (compact) View.VISIBLE else View.GONE
        compactStopBtn?.visibility = if (compact) View.VISIBLE else View.GONE
        cardStopBtn?.visibility = if (cardMode) View.VISIBLE else View.GONE

        if (compact) {
            val detail = detailView?.text?.toString().orEmpty()
            titleView?.visibility = if (detail.isBlank()) View.VISIBLE else View.GONE
            detailView?.visibility = if (detail.isBlank()) View.GONE else View.VISIBLE
            detailView?.maxLines = 1
            detailView?.maxWidth = dp(148)
            titleView?.maxWidth = dp(148)
        } else if (cardMode) {
            titleView?.visibility = View.VISIBLE
            detailView?.visibility = if (detailView?.text.isNullOrBlank()) View.GONE else View.VISIBLE
            detailView?.maxLines = 3
            detailView?.maxWidth = Int.MAX_VALUE
            titleView?.maxWidth = Int.MAX_VALUE
        }

        headerPill?.setPadding(
            dp(if (compact) 8 else 10),
            dp(if (compact) 6 else 8),
            dp(if (compact) 6 else 10),
            dp(if (compact) 6 else 8),
        )
        textsBox?.layoutParams = if (compact) {
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply {
                marginStart = dp(6)
                marginEnd = dp(4)
            }
        } else {
            LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                marginStart = dp(2)
                marginEnd = dp(6)
            }
        }
        (root?.background as? GradientDrawable)?.apply {
            cornerRadius = dp(if (compact) 22 else if (showPreview) 18 else 16).toFloat()
            setColor(if (showPreview) Color.BLACK else INK)
            setStroke(dp(1), if (showPreview) PREVIEW_EDGE else EDGE)
        }
        val p = params ?: return
        val v = root ?: return
        val desiredWidth = when {
            compact -> WindowManager.LayoutParams.WRAP_CONTENT
            showPreview -> previewW
            else -> backgroundCardWidth()
        }
        if (p.width != desiredWidth) {
            p.width = desiredWidth
            runCatching { wm.updateViewLayout(v, p) }
        }
    }

    /** Removes the floating window without marking the run ended (used by CHAT_ONLY mode while working). */
    private fun detachWindowOnly() {
        main.removeCallbacks(hideOverlayMenu)
        windowAnimator?.cancel()
        windowAnimator = null
        collapsePreview()
        pane = null; previewHost = null; previewMenuBtn = null; previewActionBar = null
        compactExpandBtn = null; compactStopBtn = null; cardStopBtn = null
        pauseBtn = null; phoneBtn = null; offerPhoneBtn = null
        headerPill = null; textsBox = null; decisionsRow = null
        val v = root
        root = null; params = null; titleView = null; detailView = null; continueBtn = null; openBtn = null; allowBtn = null; denyBtn = null
        ring?.turning(false); ring = null
        bars?.stop(); bars = null
        if (v != null) {
            runCatching { wm.removeView(v) }
        }
    }

    /** What the hands draw on the screen while they work. */
    val stage = if (showStage) HandsStage(context) else null

    var onStop: (() -> Unit)? = null
    var onContinue: (() -> Unit)? = null
    var onOpenApp: (() -> Unit)? = null
    /** The approval answered on the capsule itself, where the person already is (0.1.33). */
    var onAllow: (() -> Unit)? = null
    var onDeny: (() -> Unit)? = null

    private fun dp(v: Int): Int = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v.toFloat(), context.resources.displayMetrics).toInt()

    /** A background task must expose Stop before it launches its app (or verify overlay permission for chat-only mode). */
    fun showBeforeBackgroundRun(): Boolean {
        if (backgroundPreview && overlayMode == Hands.BackgroundOverlayMode.CHAT_ONLY) {
            return Settings.canDrawOverlays(context)
        }
        val shown = java.util.concurrent.FutureTask {
            working(0, context.getString(R.string.nm_hands_status_working))
            root?.parent != null
        }
        if (Looper.myLooper() == Looper.getMainLooper()) shown.run() else main.post(shown)
        return runCatching { shown.get(3, TimeUnit.SECONDS) }.getOrDefault(false)
    }

    /** Shows (or updates) the working state. */
    fun working(step: Int, detail: String) = onMain {
        workingTitle = if (step > 0) context.getString(R.string.nm_hands_step, step)
        else context.getString(R.string.nm_hands_background_screen)
        if (backgroundPreview && overlayMode == Hands.BackgroundOverlayMode.CHAT_ONLY) {
            detachWindowOnly()
            return@onMain
        }
        ensure()
        stage?.mood(HandsStage.Mood.WORKING)
        pauseBtn?.isEnabled = true
        pauseBtn?.visibility = View.VISIBLE
        pauseBtn?.glyph = if (paused) Glyph.RESUME else Glyph.PAUSE
        phoneBtn?.isEnabled = canHandOff()
        phoneBtn?.visibility = if (canHandOff()) View.VISIBLE else View.GONE
        ring?.turning(!paused)
        bars?.visibility = if (paused) View.GONE else View.VISIBLE
        titleView?.text = if (paused) context.getString(R.string.nm_goal_status_paused) else workingTitle
        detailView?.text = detail
        continueBtn?.visibility = View.GONE
        openBtn?.visibility = View.GONE
        allowBtn?.visibility = View.GONE
        denyBtn?.visibility = View.GONE
        offerPhoneBtn?.visibility = View.GONE
        if (backgroundPreview) {
            applyBackgroundLayout(cardMode = false)
        }
    }

    /** The hands wait for the user to do something on the phone. */
    fun takeOver(reason: String) = onMain {
        ensure()
        if (backgroundPreview) applyBackgroundLayout(cardMode = true)
        stage?.mood(HandsStage.Mood.WAITING)
        stage?.clear()
        ring?.turning(false)
        bars?.visibility = View.GONE
        titleView?.text = context.getString(R.string.nm_hands_your_turn)
        detailView?.text = reason.ifBlank { context.getString(R.string.nm_hands_your_turn_detail) }
        continueBtn?.visibility = View.VISIBLE
        openBtn?.visibility = View.GONE
        allowBtn?.visibility = View.GONE
        denyBtn?.visibility = View.GONE
        offerPhoneBtn?.visibility = View.GONE
    }

    /** An explicit choice before the selected app can replace what the user is doing. */
    fun offerPhone(reason: String) = onMain {
        if (ended) return@onMain
        collapsePreview()
        takeOver(reason)
        continueBtn?.visibility = View.GONE
        offerPhoneBtn?.visibility = View.VISIBLE
        offerPhoneBtn?.isEnabled = canHandOff()
    }

    /**
     * A tap waits for approval. [decidable]: Allow once / Deny right here on the capsule — the
     * person is in the operated app, not in nanoMuse. Money is confirmed with the screen lock,
     * which only the card in the chat can do: then the capsule offers Open instead.
     */
    fun approval(what: String, decidable: Boolean = false) = onMain {
        ensure()
        collapsePreview()
        if (backgroundPreview) applyBackgroundLayout(cardMode = true)
        pauseBtn?.isEnabled = false
        stage?.mood(HandsStage.Mood.WAITING)
        ring?.turning(false)
        bars?.visibility = View.GONE
        titleView?.text = context.getString(R.string.nm_hands_approval_title)
        detailView?.text = what
        continueBtn?.visibility = View.GONE
        openBtn?.visibility = if (decidable) View.GONE else View.VISIBLE
        allowBtn?.visibility = if (decidable) View.VISIBLE else View.GONE
        denyBtn?.visibility = if (decidable) View.VISIBLE else View.GONE
        offerPhoneBtn?.visibility = View.GONE
    }

    fun hide() = onMain {
        ended = true
        main.removeCallbacks(hideOverlayMenu)
        windowAnimator?.cancel()
        windowAnimator = null
        collapsePreview()
        pane = null; previewHost = null; previewMenuBtn = null; previewActionBar = null
        compactExpandBtn = null; compactStopBtn = null; cardStopBtn = null
        pauseBtn = null; phoneBtn = null; offerPhoneBtn = null
        headerPill = null; textsBox = null; decisionsRow = null
        val v = root
        root = null; params = null; titleView = null; detailView = null; continueBtn = null; openBtn = null; allowBtn = null; denyBtn = null
        ring?.turning(false); ring = null
        bars?.stop(); bars = null
        if (v != null) {
            val exitY = if (backgroundPreview) 0f else -dp(20).toFloat()
            v.animate().alpha(0f).translationY(exitY).scaleX(0.96f).scaleY(0.96f)
                .setDuration(200L).setInterpolator(DecelerateInterpolator())
                .withEndAction { runCatching { wm.removeView(v) } }.start()
        }
        stage?.hide()
    }

    /** Hides the capsule and the stage for a screenshot and waits until the frame is gone; [restore] brings them back. */
    fun hideForCapture() {
        val latch = CountDownLatch(1)
        main.post {
            root?.visibility = View.INVISIBLE
            stage?.setVisible(false)
            latch.countDown()
        }
        latch.await(300, TimeUnit.MILLISECONDS)
        // One more frame so the compositor has dropped it.
        Thread.sleep(80)
    }

    fun restore() = onMain {
        root?.visibility = View.VISIBLE
        stage?.setVisible(true)
    }

    /**
     * Runs [gesture] with the capsule letting touches through, so an injected tap or swipe that
     * crosses it reaches the app underneath instead of Stop. Waits for the window manager to
     * apply the flag before the gesture and puts it back after.
     */
    fun <T> passThrough(gesture: () -> T): T {
        setPassThrough(true)
        try {
            return gesture()
        } finally {
            setPassThrough(false)
        }
    }

    private fun setPassThrough(on: Boolean) {
        val latch = CountDownLatch(1)
        main.post {
            try {
                val v = root ?: return@post
                val p = params ?: return@post
                val flags = if (on) p.flags or WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE
                else p.flags and WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE.inv()
                if (flags != p.flags) {
                    p.flags = flags
                    wm.updateViewLayout(v, p)
                }
            } catch (t: Throwable) {
                AppLogger.warning(TAG, "pass-through: ${t.message}")
            } finally {
                latch.countDown()
            }
        }
        latch.await(300, TimeUnit.MILLISECONDS)
        // The touchable region follows the next relayout.
        if (on) Thread.sleep(60)
    }

    /**
     * When ([x], [y]) is under the capsule, moves it to the other end of the screen and waits
     * for the move, so the ring drawn at the target is not hidden behind it. The touch itself
     * would pass through anyway ([passThrough]).
     */
    fun dodge(x: Int, y: Int) {
        val latch = CountDownLatch(1)
        var moved = false
        main.post {
            try {
                val v = root ?: return@post
                val p = params ?: return@post
                val loc = IntArray(2)
                v.getLocationOnScreen(loc)
                val margin = dp(8)
                val inside = x >= loc[0] - margin && x <= loc[0] + v.width + margin &&
                    y >= loc[1] - margin && y <= loc[1] + v.height + margin
                if (!inside) return@post
                val atTop = p.gravity and Gravity.BOTTOM != Gravity.BOTTOM
                p.gravity = (if (atTop) Gravity.BOTTOM else Gravity.TOP) or Gravity.CENTER_HORIZONTAL
                p.y = (if (atTop) navigationBarHeight() else statusBarHeight()) + dp(6)
                wm.updateViewLayout(v, p)
                moved = true
            } catch (t: Throwable) {
                AppLogger.warning(TAG, "dodge: ${t.message}")
            } finally {
                latch.countDown()
            }
        }
        latch.await(300, TimeUnit.MILLISECONDS)
        if (moved) Thread.sleep(120)
    }

    // ── building ───────────────────────────────────────────────────────────

    private fun onMain(block: () -> Unit) {
        if (Looper.myLooper() == Looper.getMainLooper()) runCatching(block).onFailure { AppLogger.warning(TAG, "capsule: ${it.message}") }
        else main.post { runCatching(block).onFailure { AppLogger.warning(TAG, "capsule: ${it.message}") } }
    }

    @Volatile private var ended = false

    private fun ensure() {
        if (root != null || ended) return
        stage?.show() // first, so the capsule's window sits above it
        val radius = dp(26).toFloat()
        val pill = LinearLayout(context).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(dp(8), dp(7), dp(10), dp(7))
            // the desktop pill's ink: dark, a little translucent, a hairline of light round it
            background = GradientDrawable().apply {
                shape = GradientDrawable.RECTANGLE
                cornerRadius = radius
                setColor(INK)
                setStroke(dp(1), EDGE)
            }
            elevation = dp(8).toFloat()
            clipToOutline = true
            outlineProvider = object : ViewOutlineProvider() {
                override fun getOutline(v: View, outline: Outline) {
                    outline.setRoundRect(0, 0, v.width, v.height, radius)
                }
            }
            if (!backgroundPreview) {
                // slides in from the top the way the desktop pill does
                alpha = 0f
                translationY = -dp(28).toFloat()
                scaleX = 0.96f
                scaleY = 0.96f
            }
        }
        val faceBox = FrameLayout(context).apply {
            val s = dp(36)
            layoutParams = LinearLayout.LayoutParams(s, s)
        }
        val ringView = RingView(context).apply {
            layoutParams = FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT)
        }
        val face = ImageView(context).apply {
            val s = dp(26)
            layoutParams = FrameLayout.LayoutParams(s, s, Gravity.CENTER)
            scaleType = ImageView.ScaleType.CENTER_CROP
            clipToOutline = true
            outlineProvider = object : ViewOutlineProvider() {
                override fun getOutline(v: View, outline: Outline) { outline.setOval(0, 0, v.width, v.height) }
            }
            faceBitmap()?.let { setImageBitmap(it) } ?: setImageResource(R.drawable.nm_avatar_working)
        }
        faceBox.addView(ringView); faceBox.addView(face)
        val barsView = BarsView(context).apply {
            layoutParams = LinearLayout.LayoutParams(dp(20), dp(14)).apply { marginStart = dp(8) }
        }
        val texts = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = if (backgroundPreview) {
                LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply {
                    marginStart = dp(6)
                    marginEnd = dp(4)
                }
            } else {
                LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply { marginStart = dp(10); marginEnd = dp(8) }
            }
        }
        val title = TextView(context).apply {
            setTextColor(Color.WHITE)
            setTextSize(TypedValue.COMPLEX_UNIT_SP, if (backgroundPreview) 12.5f else 13.5f)
            typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
            maxLines = 1
            ellipsize = TextUtils.TruncateAt.END
        }
        val detail = TextView(context).apply {
            setTextColor(0xD9FFFFFF.toInt())
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f)
            maxLines = 2
            ellipsize = TextUtils.TruncateAt.END
        }
        texts.addView(title); texts.addView(detail)
        val cont = button(context.getString(R.string.nm_hands_continue), ACCENT) { onContinue?.invoke() }.apply { visibility = View.GONE }
        val open = button(context.getString(R.string.nm_hands_open), ACCENT) { onOpenApp?.invoke() }.apply { visibility = View.GONE }
        val allow = button(context.getString(R.string.nm_hands_allow_once), ACCENT) { onAllow?.invoke() }.apply { visibility = View.GONE }
        val deny = button(context.getString(R.string.nm_hands_deny), STOP_RED) { onDeny?.invoke() }.apply { visibility = View.GONE }
        val stop = if (backgroundPreview) {
            compactButton(context.getString(R.string.nm_hands_stop), STOP_RED) { onStop?.invoke() }
        } else {
            button(context.getString(R.string.nm_hands_stop), STOP_RED) { onStop?.invoke() }
        }
        val compactRing = if (backgroundPreview) {
            RingView(context).apply {
                val s = dp(16)
                layoutParams = LinearLayout.LayoutParams(s, s)
            }
        } else null
        if (!backgroundPreview) {
            pill.addView(faceBox)
            pill.addView(barsView)
        } else if (compactRing != null) {
            pill.background = null
            pill.elevation = 0f
            pill.addView(compactRing)
        }
        pill.addView(texts)
        val panelRoot = if (backgroundPreview) {
            val (_, previewH) = backgroundPreviewSize()
            val container = LinearLayout(context).apply {
                orientation = LinearLayout.VERTICAL
                background = GradientDrawable().apply {
                    cornerRadius = dp(if (previewExpanded) 18 else 22).toFloat()
                    setColor(if (previewExpanded) Color.BLACK else INK)
                    setStroke(dp(1), if (previewExpanded) PREVIEW_EDGE else EDGE)
                }
                clipToOutline = true
                elevation = dp(10).toFloat()
            }
            val preview = HandsPreviewPanel(context, java.util.concurrent.ForkJoinPool.commonPool(),
                { previewAllowed() }, { capturePreview() })
            val host = FrameLayout(context).apply {
                setBackgroundColor(Color.BLACK)
                visibility = View.GONE
                addView(preview, FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT))
            }
            val menuBtn = iconButton(
                glyph = Glyph.MENU,
                sizeDp = 26,
                bgColor = OVERLAY_CHIP_BG,
                description = context.getString(R.string.nm_hands_background_screen),
            ) {
                setOverlayMenuVisible(!overlayMenuVisible)
            }.apply {
                alpha = 0.72f
            }
            host.addView(
                menuBtn,
                FrameLayout.LayoutParams(dp(26), dp(26), Gravity.TOP or Gravity.END).apply {
                    topMargin = dp(6)
                    marginEnd = dp(6)
                },
            )
            val actionBar = LinearLayout(context).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                setPadding(dp(5), dp(4), dp(5), dp(4))
                background = GradientDrawable().apply {
                    cornerRadius = dp(18).toFloat()
                    setColor(OVERLAY_BAR_BG)
                    setStroke(dp(1), EDGE)
                }
                visibility = View.GONE
            }
            val collapseBtn = iconButton(
                glyph = Glyph.COLLAPSE,
                sizeDp = 28,
                bgColor = SUBTLE_BTN,
                description = context.getString(R.string.nm_hands_capsule_collapse),
            ) {
                setOverlayMenuVisible(false)
                previewExpanded = false
                applyBackgroundLayout(cardMode = false)
            }
            val pauseIcon = iconButton(
                glyph = if (paused) Glyph.RESUME else Glyph.PAUSE,
                sizeDp = 28,
                bgColor = SUBTLE_BTN,
                description = context.getString(if (paused) R.string.nm_hands_preview_resume else R.string.nm_hands_preview_pause),
            ) {
                if (previewAllowed()) {
                    paused = togglePause()
                    pauseBtn?.glyph = if (paused) Glyph.RESUME else Glyph.PAUSE
                    pauseBtn?.contentDescription = context.getString(if (paused) R.string.nm_hands_preview_resume else R.string.nm_hands_preview_pause)
                    ring?.turning(!paused)
                    bars?.visibility = if (paused) View.GONE else View.VISIBLE
                    titleView?.text = if (paused) context.getString(R.string.nm_goal_status_paused) else workingTitle
                    setOverlayMenuVisible(true)
                }
            }.apply {
                (layoutParams as? LinearLayout.LayoutParams)?.marginStart = dp(4)
            }
            val phoneIcon = iconButton(
                glyph = Glyph.PHONE,
                sizeDp = 28,
                bgColor = SUBTLE_BTN,
                description = context.getString(R.string.nm_hands_handoff_phone),
            ) {
                setOverlayMenuVisible(false)
                if (canHandOff()) onPhone?.invoke()
            }.apply {
                filterTouchesWhenObscured = true
                (layoutParams as? LinearLayout.LayoutParams)?.marginStart = dp(4)
            }
            val previewStopIcon = iconButton(
                glyph = Glyph.STOP,
                sizeDp = 28,
                bgColor = STOP_RED,
                description = context.getString(R.string.nm_hands_stop),
            ) {
                setOverlayMenuVisible(false)
                onStop?.invoke()
            }.apply {
                (layoutParams as? LinearLayout.LayoutParams)?.marginStart = dp(4)
            }
            actionBar.addView(collapseBtn)
            actionBar.addView(pauseIcon)
            actionBar.addView(phoneIcon)
            actionBar.addView(previewStopIcon)
            host.addView(
                actionBar,
                FrameLayout.LayoutParams(FrameLayout.LayoutParams.WRAP_CONTENT, FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL).apply {
                    bottomMargin = dp(8)
                },
            )

            val decisions = LinearLayout(context).apply {
                gravity = Gravity.CENTER
                setPadding(dp(6), 0, dp(6), dp(6))
                visibility = View.GONE
            }
            val offerPhoneAction = compactButton(context.getString(R.string.nm_hands_handoff_phone), ACCENT) {
                if (canHandOff()) onPhone?.invoke()
            }.apply {
                filterTouchesWhenObscured = true
                visibility = View.GONE
            }
            val expandIcon = iconButton(
                glyph = Glyph.EXPAND,
                sizeDp = 26,
                bgColor = SUBTLE_BTN,
                description = context.getString(R.string.nm_hands_capsule_expand),
            ) {
                previewExpanded = true
                applyBackgroundLayout(cardMode = false)
            }.apply {
                (layoutParams as? LinearLayout.LayoutParams)?.marginStart = dp(4)
            }
            val stopIcon = iconButton(
                glyph = Glyph.STOP,
                sizeDp = 26,
                bgColor = STOP_RED,
                description = context.getString(R.string.nm_hands_stop),
            ) {
                onStop?.invoke()
            }.apply {
                (layoutParams as? LinearLayout.LayoutParams)?.marginStart = dp(4)
            }

            pane = preview
            previewHost = host
            previewMenuBtn = menuBtn
            previewActionBar = actionBar
            compactExpandBtn = expandIcon
            compactStopBtn = stopIcon
            cardStopBtn = stop
            pauseBtn = pauseIcon
            phoneBtn = phoneIcon
            offerPhoneBtn = offerPhoneAction
            headerPill = pill
            textsBox = texts
            decisionsRow = decisions
            pill.addView(expandIcon)
            pill.addView(stopIcon)
            pill.addView(stop)
            decisions.addView(cont)
            decisions.addView(open)
            decisions.addView(allow)
            decisions.addView(deny)
            decisions.addView(offerPhoneAction)
            container.addView(pill)
            container.addView(decisions)
            container.addView(host, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, previewH))
            container
        } else pill
        if (!backgroundPreview) {
            pill.addView(cont)
            pill.addView(open)
            pill.addView(allow)
            pill.addView(deny)
            pill.addView(stop)
        }

        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
        else @Suppress("DEPRECATION") WindowManager.LayoutParams.TYPE_PHONE
        val dm = context.resources.displayMetrics
        val (previewWidth, _) = backgroundPreviewSize()
        val initialWidth = when {
            !backgroundPreview -> minOf((dm.widthPixels * 0.94f).toInt(), dp(420))
            previewExpanded -> previewWidth
            else -> WindowManager.LayoutParams.WRAP_CONTENT
        }
        val params = WindowManager.LayoutParams(
            initialWidth,
            WindowManager.LayoutParams.WRAP_CONTENT,
            type,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL or
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
            PixelFormat.TRANSLUCENT,
        ).apply {
            if (backgroundPreview) {
                gravity = Gravity.TOP or Gravity.START
                x = dm.widthPixels - previewWidth - dp(12)
                y = statusBarHeight() + dp(12)
            } else {
                gravity = Gravity.TOP or Gravity.CENTER_HORIZONTAL
                y = statusBarHeight() + dp(6)
            }
        }
        if (backgroundPreview) {
            panelRoot.alpha = 0f
            panelRoot.scaleX = 0.96f
            panelRoot.scaleY = 0.96f
        }
        try {
            if (backgroundPreview) params.flags = params.flags or WindowManager.LayoutParams.FLAG_SECURE
            wm.addView(panelRoot, params)
        } catch (t: Throwable) {
            AppLogger.warning(TAG, "addView failed: ${t.message}")
            return
        }
        val animated = if (backgroundPreview) panelRoot else pill
        animated.animate().alpha(1f).translationY(0f).scaleX(1f).scaleY(1f)
            .setDuration(320L).setInterpolator(DecelerateInterpolator(1.6f)).start()
        root = panelRoot; this.params = params; titleView = title; detailView = detail; continueBtn = cont; openBtn = open; allowBtn = allow; denyBtn = deny
        if (backgroundPreview) {
            compactRing?.turning(!paused)
            ring = compactRing
            bars = null
            installBackgroundDrag(
                handles = listOfNotNull(pane, pill, texts, compactRing),
                window = panelRoot,
                params = params,
                onTapPreview = { setOverlayMenuVisible(!overlayMenuVisible) },
            )
            applyBackgroundLayout(cardMode = false)
        } else {
            ringView.turning(true)
            barsView.start()
            ring = ringView
            bars = barsView
        }
    }

    /**
     * Dragging either the compact pill header or the live preview moves the whole secure window;
     * release projects the gesture and snaps to Mika's nearest safe corner. Tapping the frameless
     * preview without dragging toggles its compact icon-only overlay strip.
     */
    private fun installBackgroundDrag(
        handles: List<View>,
        window: View,
        params: WindowManager.LayoutParams,
        onTapPreview: () -> Unit,
    ) {
        var corner = HandsPipPhysics.Corner.BOTTOM_END
        var downX = 0f
        var downY = 0f
        var startX = 0
        var startY = 0
        var dragging = false
        var velocity: VelocityTracker? = null
        var lastWidth = 0
        var lastHeight = 0
        val slop = ViewConfiguration.get(context).scaledTouchSlop

        fun bounds(): HandsPipPhysics.Bounds {
            val dm = context.resources.displayMetrics
            return HandsPipPhysics.Bounds(
                width = dm.widthPixels.toFloat(),
                height = dm.heightPixels.toFloat(),
                pipWidth = window.width.toFloat(),
                pipHeight = window.height.toFloat(),
                margin = dp(12).toFloat(),
                top = statusBarHeight().toFloat(),
                bottom = navigationBarHeight().toFloat(),
            )
        }

        fun place(targetX: Float, targetY: Float, animate: Boolean) {
            val (safeX, safeY) = bounds().clamp(targetX, targetY)
            windowAnimator?.cancel()
            if (!animate || stillMotion(context)) {
                params.x = safeX.toInt()
                params.y = safeY.toInt()
                runCatching { wm.updateViewLayout(window, params) }
                return
            }
            val fromX = params.x
            val fromY = params.y
            windowAnimator = ValueAnimator.ofFloat(0f, 1f).apply {
                duration = 220L
                interpolator = DecelerateInterpolator(1.4f)
                addUpdateListener {
                    val t = it.animatedValue as Float
                    params.x = (fromX + (safeX - fromX) * t).toInt()
                    params.y = (fromY + (safeY - fromY) * t).toInt()
                    runCatching { wm.updateViewLayout(window, params) }
                }
                start()
            }
        }

        window.addOnLayoutChangeListener { _, left, top, right, bottom, oldLeft, oldTop, oldRight, oldBottom ->
            val width = right - left
            val height = bottom - top
            if (width <= 0 || height <= 0 ||
                (width == lastWidth && height == lastHeight &&
                    right - left == oldRight - oldLeft && bottom - top == oldBottom - oldTop)
            ) {
                return@addOnLayoutChangeListener
            }
            lastWidth = width
            lastHeight = height
            val (x, y) = bounds().position(corner)
            place(x, y, animate = false)
        }
        var scaledThisGesture = false
        val scaleDetector = ScaleGestureDetector(
            context,
            object : ScaleGestureDetector.SimpleOnScaleGestureListener() {
                override fun onScaleBegin(detector: ScaleGestureDetector): Boolean {
                    scaledThisGesture = true
                    return previewExpanded
                }

                override fun onScale(detector: ScaleGestureDetector): Boolean {
                    if (!previewExpanded) return false
                    applyOverlayScale(overlayScale * detector.scaleFactor)
                    return true
                }
            },
        )
        val listener = View.OnTouchListener { target, event ->
            scaleDetector.onTouchEvent(event)
            if (scaleDetector.isInProgress) {
                dragging = false
                return@OnTouchListener true
            }
            val tracked = MotionEvent.obtain(event).apply { setLocation(event.rawX, event.rawY) }
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    windowAnimator?.cancel()
                    velocity?.recycle()
                    velocity = VelocityTracker.obtain().also { it.addMovement(tracked) }
                    downX = event.rawX
                    downY = event.rawY
                    startX = params.x
                    startY = params.y
                    dragging = false
                    scaledThisGesture = false
                }
                MotionEvent.ACTION_MOVE -> {
                    velocity?.addMovement(tracked)
                    val dx = event.rawX - downX
                    val dy = event.rawY - downY
                    if (!dragging && (kotlin.math.abs(dx) > slop || kotlin.math.abs(dy) > slop)) {
                        dragging = true
                    }
                    if (dragging) place(startX + dx, startY + dy, animate = false)
                }
                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    velocity?.addMovement(tracked)
                    velocity?.computeCurrentVelocity(1000)
                    val vx = velocity?.xVelocity ?: 0f
                    val vy = velocity?.yVelocity ?: 0f
                    velocity?.recycle()
                    velocity = null
                    if (dragging) {
                        val safe = bounds()
                        corner = HandsPipPhysics.snapCorner(
                            params.x.toFloat(),
                            params.y.toFloat(),
                            vx,
                            vy,
                            safe,
                        )
                        val (x, y) = safe.position(corner)
                        place(x, y, animate = true)
                    } else if (event.actionMasked == MotionEvent.ACTION_UP && !scaledThisGesture && target === pane && previewExpanded) {
                        onTapPreview()
                    }
                }
            }
            tracked.recycle()
            true
        }
        handles.forEach { it.setOnTouchListener(listener) }
    }

    private fun navigationBarHeight(): Int {
        val id = context.resources.getIdentifier("navigation_bar_height", "dimen", "android")
        return if (id > 0) context.resources.getDimensionPixelSize(id) else dp(48)
    }

    private fun button(text: String, color: Int, onClick: () -> Unit): TextView = TextView(context).apply {
        this.text = text
        setTextColor(Color.WHITE)
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f)
        typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
        setPadding(dp(12), dp(7), dp(12), dp(7))
        background = GradientDrawable().apply { cornerRadius = dp(16).toFloat(); setColor(color) }
        layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply { marginStart = dp(6) }
        setOnClickListener { onClick() }
    }

    private fun compactButton(text: String, color: Int, onClick: () -> Unit): TextView = TextView(context).apply {
        this.text = text
        setTextColor(Color.WHITE)
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f)
        typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
        setPadding(dp(9), dp(4), dp(9), dp(4))
        background = GradientDrawable().apply { cornerRadius = dp(14).toFloat(); setColor(color) }
        layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply { marginStart = dp(4) }
        setOnClickListener { onClick() }
    }

    private fun iconButton(
        glyph: Glyph,
        sizeDp: Int,
        bgColor: Int,
        description: String,
        onClick: () -> Unit,
    ): IconGlyphView = IconGlyphView(context, glyph).apply {
        val px = dp(sizeDp)
        layoutParams = LinearLayout.LayoutParams(px, px)
        contentDescription = description
        background = GradientDrawable().apply {
            shape = GradientDrawable.OVAL
            setColor(bgColor)
        }
        setOnClickListener { onClick() }
    }

    private enum class Glyph { MENU, COLLAPSE, EXPAND, PAUSE, RESUME, PHONE, STOP }

    private class IconGlyphView(context: Context, initial: Glyph) : View(context) {
        var glyph: Glyph = initial
            set(value) {
                if (field != value) {
                    field = value
                    invalidate()
                }
            }

        private val fillPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.WHITE
            style = Paint.Style.FILL
        }
        private val strokePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.WHITE
            style = Paint.Style.STROKE
            strokeCap = Paint.Cap.ROUND
            strokeJoin = Paint.Join.ROUND
        }
        private val path = android.graphics.Path()
        private val rect = RectF()

        override fun onDraw(canvas: Canvas) {
            val w = width.toFloat()
            val h = height.toFloat()
            val cx = w / 2f
            val cy = h / 2f
            val u = minOf(w, h)
            val d = resources.displayMetrics.density
            strokePaint.strokeWidth = maxOf(1.5f * d, u * 0.068f)
            val alphaInt = if (isEnabled) 255 else 110
            fillPaint.alpha = alphaInt
            strokePaint.alpha = alphaInt

            when (glyph) {
                Glyph.MENU -> {
                    val r = u * 0.07f
                    val step = u * 0.22f
                    canvas.drawCircle(cx - step, cy, r, fillPaint)
                    canvas.drawCircle(cx, cy, r, fillPaint)
                    canvas.drawCircle(cx + step, cy, r, fillPaint)
                }
                Glyph.STOP -> {
                    val half = u * 0.17f
                    val rad = u * 0.06f
                    rect.set(cx - half, cy - half, cx + half, cy + half)
                    canvas.drawRoundRect(rect, rad, rad, fillPaint)
                }
                Glyph.PAUSE -> {
                    val barW = u * 0.105f
                    val barH = u * 0.36f
                    val gap = u * 0.09f
                    val rad = barW / 2f
                    rect.set(cx - gap / 2f - barW, cy - barH / 2f, cx - gap / 2f, cy + barH / 2f)
                    canvas.drawRoundRect(rect, rad, rad, fillPaint)
                    rect.set(cx + gap / 2f, cy - barH / 2f, cx + gap / 2f + barW, cy + barH / 2f)
                    canvas.drawRoundRect(rect, rad, rad, fillPaint)
                }
                Glyph.RESUME -> {
                    val halfH = u * 0.20f
                    val left = cx - u * 0.13f
                    val right = cx + u * 0.20f
                    path.reset()
                    path.moveTo(left, cy - halfH)
                    path.lineTo(right, cy)
                    path.lineTo(left, cy + halfH)
                    path.close()
                    canvas.drawPath(path, fillPaint)
                }
                Glyph.COLLAPSE -> {
                    val span = u * 0.20f
                    val arm = u * 0.11f
                    // Downward chevron indicating minimize to compact capsule
                    path.reset()
                    path.moveTo(cx - span, cy - arm * 0.55f)
                    path.lineTo(cx, cy + arm * 0.95f)
                    path.lineTo(cx + span, cy - arm * 0.55f)
                    canvas.drawPath(path, strokePaint)
                }
                Glyph.EXPAND -> {
                    val half = u * 0.21f
                    val corner = u * 0.08f
                    rect.set(cx - half, cy - half * 0.78f, cx + half, cy + half * 0.78f)
                    canvas.drawRoundRect(rect, corner, corner, strokePaint)
                }
                Glyph.PHONE -> {
                    val halfW = u * 0.14f
                    val halfH = u * 0.22f
                    val corner = u * 0.06f
                    rect.set(cx - halfW, cy - halfH, cx + halfW, cy + halfH)
                    canvas.drawRoundRect(rect, corner, corner, strokePaint)
                    canvas.drawCircle(cx, cy + halfH * 0.58f, u * 0.032f, fillPaint)
                }
            }
        }
    }

    /**
     * The ring round the face: the stage's three hues, breathing while the hands work — one
     * breath in 4.8 s, 1 → 1.06 in size and a shade brighter at the top, the desktop capsule's
     * `.ring` (#236.4.6: every working light breathes, none runs) — a still pale ring while
     * they wait. One small view, one sweep gradient — nothing full-screen animates, and
     * nothing at all under the system's reduce-motion setting.
     */
    private class RingView(context: Context) : View(context) {
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE }
        private val rect = RectF()
        private var shader: SweepGradient? = null
        private var breath = 0f
        private var working = false
        private var animator: ValueAnimator? = null

        fun turning(on: Boolean) {
            if (working == on && (animator != null) == (on && !stillMotion(context))) return
            working = on
            animator?.cancel(); animator = null
            breath = if (stillMotion(context)) 0.5f else 0f
            if (on && !stillMotion(context)) {
                animator = ValueAnimator.ofFloat(0f, 1f).apply {
                    duration = BREATH_MS
                    repeatCount = ValueAnimator.INFINITE
                    interpolator = null
                    addUpdateListener { breath = breathe(it.animatedValue as Float); invalidate() }
                    start()
                }
            }
            invalidate()
        }

        override fun onDetachedFromWindow() {
            animator?.cancel(); animator = null
            super.onDetachedFromWindow()
        }

        override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
            val stroke = resources.displayMetrics.density * 1.5f
            paint.strokeWidth = stroke
            rect.set(stroke, stroke, w - stroke, h - stroke)
            shader = SweepGradient(w / 2f, h / 2f, intArrayOf(ACCENT, VIOLET, CYAN, ACCENT), floatArrayOf(0f, 0.38f, 0.72f, 1f))
        }

        override fun onDraw(canvas: Canvas) {
            if (working) {
                paint.shader = shader
                // brightness 0.9 → 1.1 on the desktop; on a canvas, the alpha 0.86 → 1
                paint.alpha = (255 * (0.86f + 0.14f * breath)).toInt()
                val scale = 1f + 0.06f * breath
                canvas.save()
                canvas.scale(scale, scale, width / 2f, height / 2f)
                canvas.drawOval(rect, paint)
                canvas.restore()
            } else {
                paint.shader = null
                paint.color = 0x59FFFFFF
                canvas.drawOval(rect, paint)
            }
        }
    }

    /**
     * Four thin bars breathing in turn — the desktop pill's sign that something is happening:
     * each 35 % → 100 % tall and 0.6 → 1 opaque over the same 4.8 s breath, each 0.6 s behind
     * the last. Still, full height, under reduce-motion.
     */
    private class BarsView(context: Context) : View(context) {
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
        private var t = 0f
        private var animator: ValueAnimator? = null

        fun start() {
            if (animator != null || stillMotion(context)) { invalidate(); return }
            animator = ValueAnimator.ofFloat(0f, 1f).apply {
                duration = BREATH_MS
                repeatCount = ValueAnimator.INFINITE
                interpolator = null
                addUpdateListener { t = it.animatedValue as Float; invalidate() }
                start()
            }
        }

        fun stop() {
            animator?.cancel(); animator = null
        }

        override fun onDetachedFromWindow() {
            stop()
            super.onDetachedFromWindow()
        }

        override fun onDraw(canvas: Canvas) {
            val d = resources.displayMetrics.density
            val barW = 3f * d
            val gap = 2.5f * d
            val total = 4 * barW + 3 * gap
            var x = (width - total) / 2f
            val still = stillMotion(context)
            for (i in 0 until 4) {
                // each bar 0.6 s behind the last (desktop: animation-delay 0.6 s · i)
                val phase = ((t - i * BAR_LAG) % 1f + 1f) % 1f
                val eased = if (still) 1f else breathe(phase)
                val h = height * (0.35f + 0.65f * eased)
                paint.shader = null
                paint.color = if (i % 2 == 0) CYAN else ACCENT
                paint.alpha = (255 * (0.6f + 0.4f * eased)).toInt()
                canvas.drawRoundRect(x, height - h, x + barW, height.toFloat(), barW / 2f, barW / 2f, paint)
                x += barW + gap
            }
        }
    }

    private fun faceBitmap(): Bitmap? = runCatching { AvatarStore.bitmap(AgentMood.WORKING) }.getOrNull()

    private fun statusBarHeight(): Int {
        val id = context.resources.getIdentifier("status_bar_height", "dimen", "android")
        return if (id > 0) context.resources.getDimensionPixelSize(id) else dp(24)
    }

    /** Brings nanoMuse's chat back to the front. */
    fun bringAppToFront(sessionId: String?) {
        try {
            val intent = Intent(context, Class.forName("com.openminis.app.MainActivity")).apply {
                if (!sessionId.isNullOrBlank()) data = android.net.Uri.parse("minis://session/$sessionId")
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            }
            context.startActivity(intent)
        } catch (t: Throwable) {
            AppLogger.warning(TAG, "bring to front failed: ${t.message}")
        }
    }

    companion object {
        private const val TAG = "HandsCapsule"
        /** The stage's three hues (HandsStage, the desktop stage's --accent / --violet / --cyan). */
        private const val ACCENT = 0xFF0A66E4.toInt()
        private const val VIOLET = 0xFF7C5CFF.toInt()
        private const val CYAN = 0xFF06B6D4.toInt()
        /** The pill's ink and its hairline edge, as on the desktop: rgba(17,18,24,.82) and white at 10 %. */
        private const val INK = 0xD1111218.toInt()
        private const val EDGE = 0x1AFFFFFF
        private const val PREVIEW_EDGE = 0x38FFFFFF
        private const val OVERLAY_CHIP_BG = 0x80111218.toInt()
        private const val OVERLAY_BAR_BG = 0xCC111218.toInt()
        private const val OVERLAY_MENU_TIMEOUT_MS = 3500L
        /** Stop: a low-saturation red, not an alarm. */
        private const val STOP_RED = 0xFF9B3B3B.toInt()
        /** Subtle translucent action button inside the compact background pill. */
        private const val SUBTLE_BTN = 0x33FFFFFF
        /** One breath: 2.4 s in, 2.4 s out — the rhythm of every working light on every client. */
        private const val BREATH_MS = 4800L
        /** Each bar 0.6 s behind the last, as a share of the breath. */
        private const val BAR_LAG = 600f / BREATH_MS

        /** 0 → 1 → 0 over one cycle, eased at both ends (CSS ease-in-out, near enough). */
        private fun breathe(phase: Float): Float = 0.5f - 0.5f * kotlin.math.cos(phase * 2f * Math.PI.toFloat())

        /** The system's reduce-motion setting: animator scale 0 → every light holds still. */
        private fun stillMotion(context: Context): Boolean =
            android.provider.Settings.Global.getFloat(context.contentResolver, android.provider.Settings.Global.ANIMATOR_DURATION_SCALE, 1f) == 0f
    }
}
