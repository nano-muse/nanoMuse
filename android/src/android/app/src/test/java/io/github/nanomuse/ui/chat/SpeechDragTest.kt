package io.github.nanomuse.ui.chat

import org.junit.Assert.assertEquals
import org.junit.Test

class SpeechDragTest {
    @Test fun oldPositionAndUpwardDragStayBelowTheOverlay() {
        val screen = 960
        val header = 210
        val limit = speechDragLimit(screen - header, 160, 40, 16)
        for (offset in listOf(-10_000f, -744f, limit)) {
            val top = screen - 160 - 40 + clampSpeechDrag(offset, limit)
            assertEquals(header + 16f, top, 0f)
        }
        assertEquals(-64f, clampSpeechDrag(-64f, limit), 0f)
        assertEquals(0f, clampSpeechDrag(100f, limit), 0f)
    }

    @Test fun resizingAndLiftingTheFooterReclampsTheSameSavedOffset() {
        val saved = -500f
        assertEquals(saved, clampSpeechDrag(saved, speechDragLimit(800, 100, 40, 16)), 0f)
        assertEquals(-254f, clampSpeechDrag(saved, speechDragLimit(510, 200, 40, 16)), 0f)
        assertEquals(0f, clampSpeechDrag(saved, speechDragLimit(100, 72, 40, 16)), 0f)
        assertEquals(0f, clampSpeechDrag(Float.NaN, -100f), 0f)
    }
}
