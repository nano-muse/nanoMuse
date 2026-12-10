package io.github.nanomuse.speech

import android.content.Context
import android.content.SharedPreferences
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.State
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.platform.LocalContext
import com.openminis.app.ui.chat.AssistantBlock
import com.openminis.app.ui.settings.getAppearancePrefs

/**
 * nanoMuse read-aloud preference: default ON so TTS reads only the final reply
 * after tool calls finish, skipping intermediate progress notes and tool names.
 * Users who want step-by-step narration can turn it off in Settings → Appearance.
 */
object NanoMuseSpeechPrefs {
    const val KEY_FINAL_REPLY_ONLY = "nm.tts.final_only"
    const val DEFAULT_FINAL_REPLY_ONLY = true
    const val KEY_SHOW_VOICE_INPUT = "nm.voice.show_input_button"
    const val DEFAULT_SHOW_VOICE_INPUT = false

    fun finalReplyOnly(context: Context): Boolean =
        getAppearancePrefs(context).getBoolean(KEY_FINAL_REPLY_ONLY, DEFAULT_FINAL_REPLY_ONLY)

    fun setFinalReplyOnly(context: Context, on: Boolean) {
        getAppearancePrefs(context).edit().putBoolean(KEY_FINAL_REPLY_ONLY, on).apply()
    }

    fun showVoiceInputButton(context: Context): Boolean =
        getAppearancePrefs(context).getBoolean(KEY_SHOW_VOICE_INPUT, DEFAULT_SHOW_VOICE_INPUT)

    fun setShowVoiceInputButton(context: Context, on: Boolean) {
        getAppearancePrefs(context).edit().putBoolean(KEY_SHOW_VOICE_INPUT, on).apply()
    }

    /**
     * Built-in online voice recognition is hidden by default so people use their keyboard's
     * native dictation instead. Keep the toggle reachable while already inside the voice panel
     * so toggling the setting off never traps the user out of text mode.
     */
    fun shouldShowComposerMic(showVoiceInputButton: Boolean, isVoiceActive: Boolean): Boolean =
        showVoiceInputButton || isVoiceActive

    /**
     * Extracts the spoken text for a completed assistant turn when [finalReplyOnly] is on:
     * everything after the last tool-use block. When the turn made no tool calls, returns all
     * assistant text blocks (or [fallbackContent] when blocks are absent).
     */
    fun extractFinalReplyText(blocks: List<AssistantBlock>, fallbackContent: String): String {
        if (blocks.isEmpty()) return fallbackContent.trim()
        val lastToolIdx = blocks.indexOfLast { it.kind == "tool_use" || it.toolStatus != null }
        val tail = if (lastToolIdx >= 0) blocks.drop(lastToolIdx + 1) else blocks
        val text = tail
            .filter { it.kind == "text" && it.content.isNotBlank() }
            .joinToString("\n\n") { it.content.trim() }
        if (text.isNotEmpty()) return text
        return if (lastToolIdx < 0) fallbackContent.trim() else ""
    }
}

@Composable
fun rememberFinalReplyOnly(): State<Boolean> {
    val context = LocalContext.current
    val state = remember { mutableStateOf(NanoMuseSpeechPrefs.finalReplyOnly(context)) }
    DisposableEffect(Unit) {
        val prefs = getAppearancePrefs(context)
        val listener = SharedPreferences.OnSharedPreferenceChangeListener { p, key ->
            if (key == NanoMuseSpeechPrefs.KEY_FINAL_REPLY_ONLY) {
                state.value = p.getBoolean(
                    NanoMuseSpeechPrefs.KEY_FINAL_REPLY_ONLY,
                    NanoMuseSpeechPrefs.DEFAULT_FINAL_REPLY_ONLY,
                )
            }
        }
        prefs.registerOnSharedPreferenceChangeListener(listener)
        onDispose { prefs.unregisterOnSharedPreferenceChangeListener(listener) }
    }
    return state
}

@Composable
fun rememberShowVoiceInputButton(): State<Boolean> {
    val context = LocalContext.current
    val state = remember { mutableStateOf(NanoMuseSpeechPrefs.showVoiceInputButton(context)) }
    DisposableEffect(Unit) {
        val prefs = getAppearancePrefs(context)
        val listener = SharedPreferences.OnSharedPreferenceChangeListener { p, key ->
            if (key == NanoMuseSpeechPrefs.KEY_SHOW_VOICE_INPUT) {
                state.value = p.getBoolean(
                    NanoMuseSpeechPrefs.KEY_SHOW_VOICE_INPUT,
                    NanoMuseSpeechPrefs.DEFAULT_SHOW_VOICE_INPUT,
                )
            }
        }
        prefs.registerOnSharedPreferenceChangeListener(listener)
        onDispose { prefs.unregisterOnSharedPreferenceChangeListener(listener) }
    }
    return state
}
