package io.github.nanomuse.hands

import org.junit.Assert.assertEquals
import org.junit.Test

class HandsOverlayModeTest {
    @Test
    fun `fromId defaults to chat_only for null and unknown values`() {
        assertEquals(Hands.BackgroundOverlayMode.CHAT_ONLY, Hands.BackgroundOverlayMode.fromId(null))
        assertEquals(Hands.BackgroundOverlayMode.CHAT_ONLY, Hands.BackgroundOverlayMode.fromId(""))
        assertEquals(Hands.BackgroundOverlayMode.CHAT_ONLY, Hands.BackgroundOverlayMode.fromId("unknown"))
    }

    @Test
    fun `clampOverlayScale bounds user scaling between 70 and 130 percent`() {
        assertEquals(Hands.MIN_OVERLAY_SCALE, Hands.clampOverlayScale(0.2f), 0.001f)
        assertEquals(Hands.MAX_OVERLAY_SCALE, Hands.clampOverlayScale(2.5f), 0.001f)
        assertEquals(Hands.DEFAULT_OVERLAY_SCALE, Hands.clampOverlayScale(Float.NaN), 0.001f)
        assertEquals(0.85f, Hands.clampOverlayScale(0.85f), 0.001f)
    }

    @Test
    fun `fromId round-trips every background overlay mode`() {
        for (mode in Hands.BackgroundOverlayMode.values()) {
            assertEquals(mode, Hands.BackgroundOverlayMode.fromId(mode.id))
        }
    }
}
