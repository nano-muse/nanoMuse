package io.github.nanomuse.hands

import android.view.accessibility.AccessibilityNodeInfo
import io.github.nanomuse.guard.TapWords

/** The framework may accept ACTION_SET_TEXT while a WebView leaves the placeholder visible. */
internal enum class FieldConfirmation { MATCH, UNCONFIRMED, PROTECTED }

internal fun confirmFieldValue(node: AccessibilityNodeInfo, expected: String): FieldConfirmation {
    fun protectedField() = node.isPassword || BackgroundHandsDisplay.isPasswordInput(node.inputType) ||
        TapWords.looksSecret(listOfNotNull(node.hintText, node.contentDescription).joinToString(" "))

    if (protectedField()) return FieldConfirmation.PROTECTED
    return awaitFieldConfirmation(expected, { Thread.sleep(80) }) {
        // A stale virtual node must never redirect a retry to the new focus.
        if (!node.refresh() || protectedField()) null
        else if (node.isShowingHintText) "" else node.text?.toString()
    }
}

/** Read the original field only. Never repeat the edit or include its contents in diagnostics. */
internal fun awaitFieldConfirmation(
    expected: String,
    wait: () -> Unit,
    read: () -> String?,
): FieldConfirmation {
    repeat(3) { attempt ->
        if (attempt > 0) wait()
        if (read() == expected) return FieldConfirmation.MATCH
    }
    return FieldConfirmation.UNCONFIRMED
}
