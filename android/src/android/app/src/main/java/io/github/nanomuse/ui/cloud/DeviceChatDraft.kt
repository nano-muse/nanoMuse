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
    private var clearedForSend = false

    /** Apply the stored draft unless the user already typed something newer in this window. */
    fun load(saved: String) {
        if (loaded) return
        loaded = true
        if (!edited) text = saved
    }

    fun edit(value: String) {
        edited = true
        clearedForSend = false
        text = value
    }

    /** The sent text leaves the composer at once; the sent copy is saved separately. */
    fun clearSubmitted() {
        clearedForSend = true
        text = ""
    }

    /** Put the prompt back after a failed send unless something newer was typed meanwhile. */
    fun restore(submitted: String) {
        if (clearedForSend) {
            clearedForSend = false
            text = submitted
        }
    }

    /** Neither a blank first frame nor the temporary blank during a send is a user edit. */
    val canSave: Boolean get() = !clearedForSend && (loaded || edited)

    /** The value to write when the chat closes, or null when nothing was loaded or typed. */
    fun flushOnClose(): String? = if (canSave) text else null
}
