package io.github.nanomuse.hands

import android.content.Context
import android.provider.Settings
import com.openminis.app.offload.OffloadPermissionManager
import com.openminis.app.sandbox.NativeOffloadRequest
import com.openminis.app.sandbox.offload.AccessibilityOffloadHandler
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.mockito.Mockito

class ScreenPermissionStatusTest {
    @Test fun `status and service status diagnose without asking or opening the screen`() {
        val context = Mockito.mock(Context::class.java)
        val handler = AccessibilityOffloadHandler(context)
        fun run(vararg words: String) = handler.handle(
            NativeOffloadRequest(1, listOf("android-a11y-cli") + words, emptyMap(), "/")
        )
        Mockito.mockStatic(Settings::class.java).use { settings ->
            settings.`when`<Boolean> { Settings.canDrawOverlays(context) }.thenReturn(true)
            val alias = run("--compact", "status")
            val canonical = run("service", "status", "--compact")
            assertEquals(0, alias.exitCode)
            assertEquals(canonical, alias)
            val data = JSONObject(alias.output).getJSONObject("data")
            assertEquals(run("service", "ping").exitCode == 0, data.getBoolean("running"))
            assertTrue(data.getBoolean("draw_over_apps"))
            assertEquals("minis://settings/hands", data.getString("settings"))
            assertEquals(2, run("status", "tap", "xy").exitCode)
            assertNull(OffloadPermissionManager.pendingRequest.value)
            assertNull(OffloadPermissionManager.pendingAndroidPermission.value)
        }
    }

    @Test fun `running service and missing overlay only point to the overlay switch`() {
        val reason = Hands.missingScreenPermissions(serviceOn = true, overlayOk = false).single()
        assertTrue(reason.contains("Settings → Hands → Display over other apps"))
        assertFalse(reason.contains("Accessibility"))
    }
}
