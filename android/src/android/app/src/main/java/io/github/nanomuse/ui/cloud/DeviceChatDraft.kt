package io.github.nanomuse.ui.cloud

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue

/**
 * The composer text of one device chat.
 *
 * The chat opens before the stored draft is read back. Typing in that window is newer
 * than the stored value, so a late load only fills a composer the user has not touched.
 * Closing the screen also flushes the last edit, because the debounced save is cancelled
 * with the screen's coroutine scope.
 */
internal class DeviceChatDraft {
    var text by mutableStateOf("")
        private set

    private var loaded = false
    private var edited = false

    /** Apply the stored draft unless the user already typed something newer in this window. */
    fun load(saved: String) {
        if (loaded) return
        loaded = true
        if (!edited) text = saved
    }

    fun edit(value: String) {
        edited = true
        text = value
    }

    /** The sent text leaves the composer at once; the sent copy is saved separately. */
    fun clearSubmitted() {
        text = ""
    }

    /** Put the prompt back after a failed send unless something newer was typed meanwhile. */
    fun restore(submitted: String) {
        if (text.isEmpty()) text = submitted
    }

    /** Whether the field holds something the store should keep, not a blank first frame. */
    val canSave: Boolean get() = loaded || edited

    /** The value to write when the chat closes, or null when nothing was loaded or typed. */
    fun flushOnClose(): String? = if (canSave) text else null
}
