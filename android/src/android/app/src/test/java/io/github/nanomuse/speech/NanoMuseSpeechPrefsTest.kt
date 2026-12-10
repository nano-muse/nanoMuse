package io.github.nanomuse.speech

import com.openminis.app.ui.chat.AssistantBlock
import com.openminis.app.ui.chat.ToolBlockStatus
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class NanoMuseSpeechPrefsTest {
    @Test
    fun `extractFinalReplyText keeps only text after the last tool block`() {
        val blocks = listOf(
            AssistantBlock(id = "1", kind = "text", content = "Let me check that file first."),
            AssistantBlock(id = "2", kind = "tool_use", toolStatus = ToolBlockStatus.SUCCESS),
            AssistantBlock(id = "3", kind = "text", content = "Now running a quick check."),
            AssistantBlock(id = "4", kind = "tool_use", toolStatus = ToolBlockStatus.SUCCESS),
            AssistantBlock(id = "5", kind = "thinking", content = "internal reasoning"),
            AssistantBlock(id = "6", kind = "text", content = "Here is the final answer."),
        )
        assertEquals(
            "Here is the final answer.",
            NanoMuseSpeechPrefs.extractFinalReplyText(blocks, "fallback"),
        )
    }

    @Test
    fun `extractFinalReplyText returns all text when no tools ran`() {
        val blocks = listOf(
            AssistantBlock(id = "1", kind = "text", content = "First paragraph."),
            AssistantBlock(id = "2", kind = "text", content = "Second paragraph."),
        )
        assertEquals(
            "First paragraph.\n\nSecond paragraph.",
            NanoMuseSpeechPrefs.extractFinalReplyText(blocks, "fallback"),
        )
    }

    @Test
    fun `extractFinalReplyText falls back to content when blocks are empty`() {
        assertEquals(
            "Plain reply",
            NanoMuseSpeechPrefs.extractFinalReplyText(emptyList(), "  Plain reply  "),
        )
    }

    @Test
    fun `extractFinalReplyText does not replay pre-tool narration when no text follows`() {
        val blocks = listOf(
            AssistantBlock(id = "1", kind = "text", content = "Running command..."),
            AssistantBlock(id = "2", kind = "tool_use", toolStatus = ToolBlockStatus.SUCCESS),
        )
        assertEquals(
            "",
            NanoMuseSpeechPrefs.extractFinalReplyText(blocks, "Running command..."),
        )
    }

    @Test
    fun `built-in voice input button defaults off but remains escapable while active`() {
        assertFalse(NanoMuseSpeechPrefs.DEFAULT_SHOW_VOICE_INPUT)
        assertFalse(NanoMuseSpeechPrefs.shouldShowComposerMic(showVoiceInputButton = false, isVoiceActive = false))
        assertTrue(NanoMuseSpeechPrefs.shouldShowComposerMic(showVoiceInputButton = false, isVoiceActive = true))
        assertTrue(NanoMuseSpeechPrefs.shouldShowComposerMic(showVoiceInputButton = true, isVoiceActive = false))
    }
}
