package io.github.nanomuse.hands

import kotlin.math.abs

/**
 * Bounds repeated input on an unchanged screen and short navigation cycles. The third
 * matching proposal is not dispatched; the model gets the visual evidence and can choose
 * another action. Persisting with the blocked proposal ends the run at the sixth attempt.
 *
 * Navigation cycles require the same screens and actions in the same order, with two full
 * traversals before a warning. Clicking, typing or opening an app breaks that sequence, so
 * ordinary visits to a menu between different tasks are not treated as a navigation loop.
 */
class HandsLoopWatch(private val noteAt: Int = NOTE_AT, private val stopAt: Int = STOP_AT) {
    enum class Verdict { FINE, NOTE, STOP }

    private data class Frame(val print: IntArray, val action: HandsAction)
    private var lastPrint: IntArray? = null
    private var lastAction: HandsAction? = null
    private val navigation = ArrayDeque<Frame>()
    private var blocked: Frame? = null
    private var blockedAttempts = 0
    var cycleLength: Int = 0
        private set

    /** Matching proposals, including those refused before dispatch. */
    var streak: Int = 0
        private set

    /** Observation of the next screenshot, independent of a gesture dispatch acknowledgement. */
    fun observation(print: IntArray): String? = when {
        lastPrint?.let { sameScreen(it, print) } == true ->
            "Visual check: the sampled screen looks unchanged from the previous step. " +
                "A gesture acknowledgement does not confirm navigation. Check the current screenshot."
        navigation.any { sameScreen(it.print, print) } ->
            "Visual check: this screen resembles one visited earlier in this navigation. " +
                "Check the current screenshot instead of assuming the page advanced."
        else -> null
    }

    /** [print] is the screen the model saw; NOTE and STOP must not dispatch [action]. */
    fun step(print: IntArray, action: HandsAction): Verdict {
        val previous = lastAction
        val repeats = previous != null && sameAction(previous, action) &&
            lastPrint?.let { sameScreen(it, print) } == true
        streak = if (repeats) streak + 1 else 1
        lastPrint = print.copyOf()
        lastAction = action
        if (!counts(action)) {
            navigation.clear()
            blocked = null
            cycleLength = 0
            streak = 0
            return Verdict.FINE
        }

        blocked?.let { held ->
            if (sameScreen(held.print, print) && sameAction(held.action, action)) {
                streak = ++blockedAttempts
                return if (streak >= stopAt) Verdict.STOP else Verdict.NOTE
            }
            // Waiting does not authorize a previously blocked input on the same screen.
            if (action is HandsAction.Wait && sameScreen(held.print, print)) {
                return when {
                    streak >= stopAt -> Verdict.STOP
                    streak >= noteAt -> Verdict.NOTE
                    else -> Verdict.FINE
                }
            }
            blocked = null
            cycleLength = 0
            navigation.clear()
        }

        if (navigationAction(action)) {
            navigation.addLast(Frame(print.copyOf(), action))
            while (navigation.size > MAX_CYCLE * 2 + 1) navigation.removeFirst()
            val frames = navigation.toList()
            cycleLength = (2..MAX_CYCLE).firstOrNull { period ->
                val start = frames.size - (period * 2 + 1)
                start >= 0 && (0..period).all { offset ->
                    val first = frames[start + offset]
                    val next = frames[start + offset + period]
                    sameAction(first.action, next.action) && sameScreen(first.print, next.print)
                }
            } ?: 0
        } else {
            navigation.clear()
        }
        if (cycleLength > 0) streak = maxOf(streak, noteAt)
        if (streak >= noteAt) {
            blocked = Frame(print.copyOf(), action)
            blockedAttempts = streak
            return if (streak >= stopAt) Verdict.STOP else Verdict.NOTE
        }
        return Verdict.FINE
    }

    fun noteReason(): String = if (cycleLength > 0) {
        "Action not sent: the same $cycleLength-step navigation cycle and sampled screens have repeated twice. " +
            "Repeating this action would revisit it again. Choose a different route or element, " +
            "ask the user, or finish with goal_status infeasible and explain what is missing."
    } else NOTE

    fun stopMessage(action: HandsAction): String = if (cycleLength > 0) {
        "the hands stopped: repeated proposals kept returning to the same $cycleLength-step " +
            "navigation cycle after input was blocked (${action.describe()})"
    } else stopReason(action)

    companion object {
        const val NOTE_AT = 3
        const val STOP_AT = 6
        private const val MAX_CYCLE = 4
        const val SAME_TAP = 30
        const val CELL_DELTA = 24
        const val CHANGED_SHARE = 0.03

        const val NOTE =
            "Action not sent: two matching attempts left the sampled screen unchanged. " +
                "Do not repeat this input. Try another element or route, ask the user, or finish " +
                "with goal_status infeasible and say what you found."

        fun stopReason(action: HandsAction): String =
            "the hands stopped: repeated proposals on an unchanged screen reached the limit " +
                "($STOP_AT attempts, ${action.describe()}); repeated input was not sent"

        fun counts(action: HandsAction): Boolean = when (action) {
            is HandsAction.TakeOver, is HandsAction.AskUser, is HandsAction.Status -> false
            else -> true
        }

        private fun navigationAction(action: HandsAction): Boolean = when (action) {
            is HandsAction.Swipe, is HandsAction.Scroll, HandsAction.Back, HandsAction.Home -> true
            else -> false
        }

        fun sameAction(a: HandsAction, b: HandsAction): Boolean = when (a) {
            is HandsAction.Click -> b is HandsAction.Click && near(a.at, b.at)
            is HandsAction.DoubleTap -> b is HandsAction.DoubleTap && near(a.at, b.at)
            is HandsAction.LongPress -> b is HandsAction.LongPress && near(a.at, b.at)
            is HandsAction.Swipe -> b is HandsAction.Swipe &&
                ((near(a.from, b.from) && near(a.to, b.to)) || sameSweep(a, b))
            is HandsAction.Scroll -> b is HandsAction.Scroll && a.direction == b.direction
            is HandsAction.InputText -> b is HandsAction.InputText && a.text == b.text
            is HandsAction.OpenApp -> b is HandsAction.OpenApp && a.appName.equals(b.appName, ignoreCase = true)
            is HandsAction.Wait -> b is HandsAction.Wait
            HandsAction.KeyboardEnter, HandsAction.Back, HandsAction.Home -> a === b
            is HandsAction.TakeOver, is HandsAction.AskUser, is HandsAction.Status -> false
        }

        /** Long, axis-aligned sweeps in the same lane remain the same navigation intent. */
        private fun sameSweep(a: HandsAction.Swipe, b: HandsAction.Swipe): Boolean {
            val ax = a.to.gx - a.from.gx
            val ay = a.to.gy - a.from.gy
            val bx = b.to.gx - b.from.gx
            val by = b.to.gy - b.from.gy
            val horizontal = abs(ax) >= 200 && abs(bx) >= 200 &&
                abs(ay) <= SAME_TAP && abs(by) <= SAME_TAP && ax.toLong() * bx > 0 &&
                abs(a.from.gy - b.from.gy) <= SAME_TAP &&
                maxOf(minOf(a.from.gx, a.to.gx), minOf(b.from.gx, b.to.gx)) <
                minOf(maxOf(a.from.gx, a.to.gx), maxOf(b.from.gx, b.to.gx))
            val vertical = abs(ay) >= 200 && abs(by) >= 200 &&
                abs(ax) <= SAME_TAP && abs(bx) <= SAME_TAP && ay.toLong() * by > 0 &&
                abs(a.from.gx - b.from.gx) <= SAME_TAP &&
                maxOf(minOf(a.from.gy, a.to.gy), minOf(b.from.gy, b.to.gy)) <
                minOf(maxOf(a.from.gy, a.to.gy), maxOf(b.from.gy, b.to.gy))
            return horizontal || vertical
        }

        private fun near(a: HandsAction.Point, b: HandsAction.Point): Boolean =
            abs(a.gx - b.gx) <= SAME_TAP && abs(a.gy - b.gy) <= SAME_TAP

        fun sameScreen(a: IntArray, b: IntArray): Boolean {
            if (a.size != b.size || a.isEmpty()) return false
            var changed = 0
            for (i in a.indices) if (abs(a[i] - b[i]) > CELL_DELTA) changed++
            return changed <= a.size * CHANGED_SHARE
        }
    }
}
