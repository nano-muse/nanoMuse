package io.github.nanomuse.hands

import org.junit.Assert.assertEquals
import org.junit.Test

class HandsOverlayModeTest {
    @Test
    fun `fromId defaults to compact for null and unknown values`() {
        assertEquals(Hands.BackgroundOverlayMode.COMPACT, Hands.BackgroundOverlayMode.fromId(null))
        assertEquals(Hands.BackgroundOverlayMode.COMPACT, Hands.BackgroundOverlayMode.fromId(""))
        assertEquals(Hands.BackgroundOverlayMode.COMPACT, Hands.BackgroundOverlayMode.fromId("unknown"))
    }

    @Test
    fun `fromId round-trips every background overlay mode`() {
        for (mode in Hands.BackgroundOverlayMode.values()) {
            assertEquals(mode, Hands.BackgroundOverlayMode.fromId(mode.id))
        }
    }
}
