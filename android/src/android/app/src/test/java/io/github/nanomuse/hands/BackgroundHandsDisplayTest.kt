package io.github.nanomuse.hands

import android.text.InputType
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class BackgroundHandsDisplayTest {
    @Test fun displayStartupReportsTheUnderlyingFailure() {
        val cause = IllegalStateException("ApplicationSharedMemory is not initialized")
        val wrapped = java.lang.reflect.InvocationTargetException(ExceptionInInitializerError(cause))
        assertEquals(cause, displaySetupCause(wrapped))
        assertEquals(cause, displaySetupCause(cause))
        val empty = java.lang.reflect.InvocationTargetException(null)
        assertEquals(empty, displaySetupCause(empty))
    }

    @Test fun paymentActivityInTheSamePinnedAppStopsObservationAndInput() {
        val pkg = "com.xingin.xhs"
        assertTrue(handsActivityAllowsAutomation(pkg, "$pkg.SearchActivity"))
        assertFalse(handsActivityAllowsAutomation(pkg, "$pkg.CheckoutActivity"))
        assertFalse(handsActivityAllowsAutomation(pkg, "com.example.sdk.CashierActivity"))
        assertFalse(handsActivityAllowsAutomation(pkg, null))
        assertFalse(handsActivityAllowsAutomation(pkg, "  "))
        assertTrue(handsActivityAllowsAutomation(pkg, "$pkg.OrderHistoryActivity"))
    }

    @Test fun tallPhoneAndLandscapeTabletKeepTheirLogicalSizeAndAspect() {
        val phone = HandsViewport.fromDisplay(1080, 2400, 420)
        assertEquals(HandsViewport(720, 1600, 280), phone)
        assertEquals(288, phone.previewWidth)
        assertEquals(640, phone.previewHeight)
        val tablet = HandsViewport.fromDisplay(2560, 1600, 320)
        assertEquals(HandsViewport(1152, 720, 144), tablet)
        assertEquals(320, tablet.previewWidth)
        assertEquals(200, tablet.previewHeight)
        assertEquals(HandsViewport(600, 800, 160), HandsViewport.fromDisplay(600, 800, 160))
        assertThrows(IllegalArgumentException::class.java) { HandsViewport.fromDisplay(0, 800, 160) }
        assertThrows(IllegalArgumentException::class.java) { HandsViewport.fromDisplay(800, -1, 160) }
        assertThrows(IllegalArgumentException::class.java) { HandsViewport.fromDisplay(800, 600, 0) }
    }

    @Test fun replacedStartingWindowGetsAFreshFrameIncludingAnIndependentThrottle() {
        var window = 1
        val captures = mutableListOf<Int>()
        var waits = 0
        val frame = captureHandsWindow({ window }, { waits++ }) { id ->
            captures.add(id)
            when (captures.size) {
                1 -> { window = 2; throw HandsCaptureFailure.WindowChanged() }
                2 -> throw HandsCaptureFailure.RateLimited()
                else -> "checked frame from $id"
            }
        }
        assertEquals("checked frame from 2", frame)
        assertEquals(listOf(1, 2, 2), captures)
        assertEquals(1, waits)
    }

    @Test fun repeatedChangesAnUnidentifiedWindowAndPolicyFailuresStop() {
        var window = 1
        val captures = mutableListOf<Int>()
        assertThrows(HandsCaptureFailure.WindowChanged::class.java) {
            captureHandsWindow({ window }, {}) { id ->
                captures.add(id)
                window++
                throw HandsCaptureFailure.WindowChanged()
            }
        }
        assertEquals(listOf(1, 2), captures)
        var calls = 0
        assertThrows(HandsCaptureFailure.WindowChanged::class.java) {
            captureHandsWindow({ 1 }, {}) { calls++; throw HandsCaptureFailure.WindowChanged() }
        }
        assertEquals(1, calls)
        assertThrows(BackgroundHandsDisplay.ProtectedScreen::class.java) {
            captureHandsWindow({ 1 }, {}) { calls++; throw BackgroundHandsDisplay.ProtectedScreen() }
        }
        assertEquals(2, calls)
        var checks = 0
        assertThrows(SecurityException::class.java) {
            captureHandsWindow({ if (++checks > 1) throw SecurityException(); 1 }, {}) {
                calls++; throw HandsCaptureFailure.WindowChanged()
            }
        }
        assertEquals(3, calls)
    }

    @Test fun activityTransitionsWaitOnlyForUnidentifiedWindowsDuringObservation() {
        val pkg = "fixture"
        assertEquals(HandsWindowOwnership.Pending, handsWindowOwnership(emptyList(), pkg))
        assertEquals(HandsWindowOwnership.Pending, handsWindowOwnership(listOf(pkg, null), pkg))
        assertEquals(HandsWindowOwnership.Foreign, handsWindowOwnership(listOf(null, "other", pkg), pkg))
        assertEquals(HandsWindowOwnership.Foreign, handsWindowOwnership(listOf("other", null), pkg))
        var polls = 0
        var waits = 0
        val top = awaitHandsObservation(4, { waits++ }) {
            if (++polls <= 2) throw HandsCaptureFailure.WindowPending()
            "new activity"
        }
        assertEquals("new activity", top)
        assertEquals(2, waits)
        assertThrows(SecurityException::class.java) {
            awaitHandsObservation(8, { waits++ }) { throw SecurityException() }
        }
        assertEquals(2, waits)
        assertThrows(HandsCaptureFailure.WindowPending::class.java) {
            awaitHandsObservation(3, { waits++ }) { throw HandsCaptureFailure.WindowPending() }
        }
        assertEquals(4, waits)
    }

    @Test fun replacementMustStayStableAndAnyGapResetsItsGeometrySamples() {
        val positions = listOf(10, 12, 13, 13, null, 13, 13, 13).iterator()
        var waits = 0
        val stable = awaitHandsObservation(8, { waits++ }, stableSamples = 3) {
            positions.next() ?: throw HandsCaptureFailure.WindowPending()
        }
        assertEquals(13, stable)
        assertEquals(7, waits)
    }

    @Test fun aGapDuringCaptureDiscardsTheImageEvenWhenTheSameWindowComesBack() {
        var captures = 0
        val image = captureHandsWindow({ 7 }, {}) {
            if (++captures == 1) throw HandsCaptureFailure.WindowPending()
            "fresh"
        }
        assertEquals("fresh", image)
        assertEquals(2, captures)
    }

    @Test fun previewRecognizesAllAndroidPasswordInputVariations() {
        for (variation in listOf(InputType.TYPE_TEXT_VARIATION_PASSWORD,
            InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD, InputType.TYPE_TEXT_VARIATION_WEB_PASSWORD)) {
            assertTrue(BackgroundHandsDisplay.isPasswordInput(
                InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE or variation))
        }
        assertTrue(BackgroundHandsDisplay.isPasswordInput(InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_VARIATION_PASSWORD))
        assertFalse(BackgroundHandsDisplay.isPasswordInput(InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS))
        assertFalse(BackgroundHandsDisplay.isPasswordInput(InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL))
    }
}
