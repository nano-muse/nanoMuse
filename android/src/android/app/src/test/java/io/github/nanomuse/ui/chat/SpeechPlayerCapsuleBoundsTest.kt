package io.github.nanomuse.ui.chat

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class SpeechPlayerCapsuleBoundsTest {
    @Test fun `upward drag stops below the overlay top bar plus margin`() {
        val containerH = 2000f
        val capsuleH = 120f
        val topBarH = 420f
        val bottomChromeH = 240f
        val restBottom = 300f
        val margin = 48f

        val clampedY = clampSpeechPlayerCapsuleDragY(
            proposedY = -1800f,
            containerHeightPx = containerH,
            capsuleHeightPx = capsuleH,
            restBottomPx = restBottom,
            edgeMarginPx = margin,
            topObstructionPx = topBarH,
            bottomObstructionPx = bottomChromeH,
        )

        val restTop = containerH - restBottom - capsuleH
        val resultingTop = restTop + clampedY
        assertEquals(topBarH + margin, resultingTop, 0.01f)
        assertTrue(resultingTop >= topBarH + margin)
    }

    @Test fun `downward drag stays above the bottom chrome plus margin`() {
        val containerH = 2000f
        val capsuleH = 120f
        val topBarH = 420f
        val bottomChromeH = 240f
        val restBottom = 300f
        val margin = 48f

        val clampedY = clampSpeechPlayerCapsuleDragY(
            proposedY = 600f,
            containerHeightPx = containerH,
            capsuleHeightPx = capsuleH,
            restBottomPx = restBottom,
            edgeMarginPx = margin,
            topObstructionPx = topBarH,
            bottomObstructionPx = bottomChromeH,
        )

        val restTop = containerH - restBottom - capsuleH
        val resultingBottom = restTop + clampedY + capsuleH
        assertEquals(containerH - bottomChromeH - margin, resultingBottom, 0.01f)
    }

    @Test fun `growing top obstruction pulls a previously saved offset out of the dead zone`() {
        val containerH = 2000f
        val capsuleH = 120f
        val restBottom = 300f
        val margin = 48f
        val staleSavedOffset = -1500f

        val rescuedY = clampSpeechPlayerCapsuleDragY(
            proposedY = staleSavedOffset,
            containerHeightPx = containerH,
            capsuleHeightPx = capsuleH,
            restBottomPx = restBottom,
            edgeMarginPx = margin,
            topObstructionPx = 560f,
            bottomObstructionPx = 240f,
        )

        val restTop = containerH - restBottom - capsuleH
        assertEquals(560f + margin, restTop + rescuedY, 0.01f)
    }

    @Test fun `zero obstructions preserve the original box-edge clamp`() {
        val clampedUp = clampSpeechPlayerCapsuleDragY(
            proposedY = -2000f,
            containerHeightPx = 1000f,
            capsuleHeightPx = 100f,
            restBottomPx = 30f,
            edgeMarginPx = 40f,
        )
        val restTop = 1000f - 30f - 100f
        assertEquals(40f, restTop + clampedUp, 0.01f)

        val inRange = clampSpeechPlayerCapsuleDragY(
            proposedY = -200f,
            containerHeightPx = 1000f,
            capsuleHeightPx = 100f,
            restBottomPx = 30f,
            edgeMarginPx = 40f,
        )
        assertEquals(-200f, inRange, 0.01f)
    }

    @Test fun `inverted bounds during IME shrink return zero without throwing`() {
        val clamped = clampSpeechPlayerCapsuleDragY(
            proposedY = -400f,
            containerHeightPx = 500f,
            capsuleHeightPx = 120f,
            restBottomPx = 200f,
            edgeMarginPx = 48f,
            topObstructionPx = 300f,
            bottomObstructionPx = 200f,
        )
        assertEquals(0f, clamped, 0f)
    }

    @Test fun `unmeasured capsule or container leaves proposed offset unchanged`() {
        assertEquals(
            -120f,
            clampSpeechPlayerCapsuleDragY(
                proposedY = -120f,
                containerHeightPx = 2000f,
                capsuleHeightPx = 0f,
                restBottomPx = 300f,
                edgeMarginPx = 48f,
                topObstructionPx = 420f,
            ),
            0f,
        )
        assertEquals(
            -120f,
            clampSpeechPlayerCapsuleDragY(
                proposedY = -120f,
                containerHeightPx = 0f,
                capsuleHeightPx = 120f,
                restBottomPx = 300f,
                edgeMarginPx = 48f,
                topObstructionPx = 420f,
            ),
            0f,
        )
    }
}
