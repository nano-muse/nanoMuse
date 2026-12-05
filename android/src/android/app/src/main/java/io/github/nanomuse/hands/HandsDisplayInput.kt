package io.github.nanomuse.hands

import android.content.Context
import android.hardware.input.InputManager
import android.os.SystemClock
import android.view.InputDevice
import android.view.InputEvent
import android.view.KeyCharacterMap
import android.view.KeyEvent
import android.view.MotionEvent
import java.lang.reflect.InvocationTargetException

/** Fixed codes survive Binder's conversion to IllegalStateException. No screen data is included. */
internal class HandsDisplayInputFailure(val reason: Reason) : IllegalStateException(PREFIX + reason.name) {
    enum class Reason { REJECTED, PERMISSION, UNSUPPORTED, TARGET_CHANGED }

    companion object {
        private const val PREFIX = "nanoMuse background input: "
        fun fromRemote(failure: IllegalStateException): HandsDisplayInputFailure? =
            Reason.entries.firstOrNull { failure.message == PREFIX + it.name }?.let(::HandsDisplayInputFailure)
    }
}

/** A gesture succeeds only when every event is accepted. A failed gesture is never replayed. */
internal class HandsInputSequence(
    private val clock: () -> Long,
    private val sleep: (Long) -> Unit,
    private val ownsDisplay: () -> Boolean,
    private val ownsTarget: () -> Boolean,
    private val destroyDisplay: () -> Unit,
    private val inject: (Sample) -> Boolean,
) {
    enum class Phase { DOWN, MOVE, UP, CANCEL }
    data class Sample(val phase: Phase, val x: Float, val y: Float, val downTime: Long, val time: Long)

    fun touch(x1: Int, y1: Int, x2: Int = x1, y2: Int = y1, durationMs: Int = 0) {
        require(durationMs in 0..5_000)
        val start = clock()
        var current = Sample(Phase.DOWN, x1.toFloat(), y1.toFloat(), start, start)
        try {
            send(current)
            while (clock() - start < durationMs) {
                sleep(minOf(16L, (durationMs - (clock() - start)).coerceAtLeast(0)))
                val now = clock()
                val fraction = ((now - start).toFloat() / durationMs).coerceIn(0f, 1f)
                current = Sample(Phase.MOVE, x1 + (x2 - x1) * fraction, y1 + (y2 - y1) * fraction, start, now)
                send(current)
            }
            send(Sample(Phase.UP, x2.toFloat(), y2.toFloat(), start, clock()))
        } catch (failure: Exception) {
            // A timeout can mean that DOWN arrived but its acknowledgement did not. Cancel
            // the same stream, including after a rejected DOWN, without sending another tap.
            cancel(current)
            throw failure
        }
    }

    fun back() {
        val start = clock()
        val down = Sample(Phase.DOWN, 0f, 0f, start, start)
        try {
            send(down)
            send(down.copy(phase = Phase.UP, time = clock()))
        } catch (failure: Exception) {
            cancel(down)
            throw failure
        }
    }

    private fun send(sample: Sample) {
        if (!emit(sample)) throw HandsDisplayInputFailure(HandsDisplayInputFailure.Reason.REJECTED)
    }

    private fun cancel(sample: Sample) {
        val cancelled = runCatching { emit(sample.copy(phase = Phase.CANCEL, time = clock())) }.getOrDefault(false)
        // If even cleanup is rejected, remove our display and its input stream before asking
        // the user to take over. Keep the first error when release also fails.
        if (!cancelled) runCatching { destroyDisplay() }
    }

    private fun emit(sample: Sample): Boolean {
        // Cleanup still targets the original display and UID after the app loses ownership or
        // the phone locks. Requiring a current target would leave an accepted DOWN unreleased.
        // If our display disappeared, Android destroys its input stream; never redirect cleanup.
        if (!ownsDisplay() || (sample.phase != Phase.CANCEL && !ownsTarget())) {
            throw HandsDisplayInputFailure(HandsDisplayInputFailure.Reason.TARGET_CHANGED)
        }
        return inject(sample)
    }
}

/** Only used inside the already authorized shell service, for its own display and selected UID. */
internal class HandsDisplayInput(context: Context, private val displayId: Int, private val targetUid: Int,
    private val ownsDisplay: () -> Boolean,
    private val destroyDisplay: () -> Unit,
    private val stillOwned: () -> Boolean) {
    private val manager = context.getSystemService(InputManager::class.java)

    init {
        require(displayId > 0 && targetUid >= 0)
    }

    fun touch(x1: Int, y1: Int, x2: Int = x1, y2: Int = y1, durationMs: Int = 0) =
        sequence(key = false).touch(x1, y1, x2, y2, durationMs)

    fun back() = sequence(key = true).back()

    private fun sequence(key: Boolean) = HandsInputSequence(SystemClock::uptimeMillis, Thread::sleep,
        ownsDisplay, stillOwned, destroyDisplay) { sample ->
        val event = if (key) keyEvent(sample) else motionEvent(sample)
        try {
            // InputShellCommand ignores injectInputEvent's Boolean and can exit zero after a
            // rejected event. Read the result directly, with no untargeted or main-screen fallback.
            val type = InputEvent::class.java
            type.getMethod("setDisplayId", Integer.TYPE).invoke(event, displayId)
            if (type.getMethod("getDisplayId").invoke(event) != displayId) {
                throw HandsDisplayInputFailure(HandsDisplayInputFailure.Reason.UNSUPPORTED)
            }
            InputManager::class.java.getMethod("injectInputEvent", type, Integer.TYPE, Integer.TYPE)
                .invoke(manager, event, WAIT_FOR_FINISH, targetUid) as Boolean
        } catch (failure: InvocationTargetException) {
            throw HandsDisplayInputFailure(when (failure.cause) {
                is SecurityException -> HandsDisplayInputFailure.Reason.PERMISSION
                // Android reports a targeted-injection UID mismatch with IllegalArgumentException.
                is IllegalArgumentException -> HandsDisplayInputFailure.Reason.TARGET_CHANGED
                else -> HandsDisplayInputFailure.Reason.UNSUPPORTED
            })
        } catch (_: ReflectiveOperationException) {
            throw HandsDisplayInputFailure(HandsDisplayInputFailure.Reason.UNSUPPORTED)
        } catch (_: SecurityException) {
            throw HandsDisplayInputFailure(HandsDisplayInputFailure.Reason.PERMISSION)
        } finally {
            if (event is MotionEvent) event.recycle()
        }
    }

    private fun motionEvent(sample: HandsInputSequence.Sample): MotionEvent {
        val action = when (sample.phase) {
            HandsInputSequence.Phase.DOWN -> MotionEvent.ACTION_DOWN
            HandsInputSequence.Phase.MOVE -> MotionEvent.ACTION_MOVE
            HandsInputSequence.Phase.UP -> MotionEvent.ACTION_UP
            HandsInputSequence.Phase.CANCEL -> MotionEvent.ACTION_CANCEL
        }
        val pointer = MotionEvent.PointerProperties().apply { id = 0; toolType = MotionEvent.TOOL_TYPE_FINGER }
        val coords = MotionEvent.PointerCoords().apply {
            x = sample.x; y = sample.y; size = 1f
            pressure = if (action == MotionEvent.ACTION_UP || action == MotionEvent.ACTION_CANCEL) 0f else 1f
        }
        return MotionEvent.obtain(sample.downTime, sample.time, action, 1, arrayOf(pointer), arrayOf(coords),
            0, 0, 1f, 1f, 0, 0, InputDevice.SOURCE_TOUCHSCREEN, 0)
    }

    private fun keyEvent(sample: HandsInputSequence.Sample) = KeyEvent(sample.downTime, sample.time,
        if (sample.phase == HandsInputSequence.Phase.DOWN) KeyEvent.ACTION_DOWN else KeyEvent.ACTION_UP,
        KeyEvent.KEYCODE_BACK, 0, 0, KeyCharacterMap.VIRTUAL_KEYBOARD, 0,
        if (sample.phase == HandsInputSequence.Phase.CANCEL) KeyEvent.FLAG_CANCELED else 0,
        InputDevice.SOURCE_KEYBOARD)

    private companion object {
        const val WAIT_FOR_FINISH = 2
    }
}
