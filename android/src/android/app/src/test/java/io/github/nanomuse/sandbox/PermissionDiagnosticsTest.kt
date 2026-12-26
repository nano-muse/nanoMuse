package io.github.nanomuse.sandbox

import android.Manifest
import android.app.NotificationManager
import android.content.Context
import android.content.SharedPreferences
import android.content.pm.PackageManager.PERMISSION_DENIED
import android.content.pm.PackageManager.PERMISSION_GRANTED
import androidx.core.app.NotificationManagerCompat
import com.openminis.app.offload.OffloadPermissionManager
import com.openminis.app.sandbox.NativeOffloadHandler
import com.openminis.app.sandbox.NativeOffloadRequest
import com.openminis.app.sandbox.offload.CalendarOffloadHandler
import com.openminis.app.sandbox.offload.ContactsOffloadHandler
import com.openminis.app.sandbox.offload.LocationOffloadHandler
import com.openminis.app.sandbox.offload.NotificationOffloadHandler
import com.openminis.app.sandbox.offload.OffloadArgs
import com.openminis.app.sandbox.offload.PhotosOffloadHandler
import com.openminis.app.sandbox.offload.SpeechOffloadHandler
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import org.mockito.Mockito.*

class PermissionDiagnosticsTest {
    private val context = mock(Context::class.java)
    private val asked = mock(SharedPreferences::class.java)

    @Before fun setUp() {
        `when`(context.getSharedPreferences("offload_permissions_asked", Context.MODE_PRIVATE)).thenReturn(asked)
        `when`(context.checkPermission(anyString(), anyInt(), anyInt())).thenReturn(PERMISSION_DENIED)
    }

    private fun status(tool: NativeOffloadHandler, name: String): JSONObject {
        val request = NativeOffloadRequest(1, listOf("android-$name", "--compact", "status"), emptyMap(), "/")
        val result = tool.handle(request)
        assertEquals(result.output, 0, result.exitCode)
        return JSONObject(result.output)
    }

    @Test fun `preflight neither opens protected data nor requests a grant`() {
        val tools = mapOf(
            "calendar" to CalendarOffloadHandler(context),
            "contacts" to ContactsOffloadHandler(context),
            "location" to LocationOffloadHandler(context),
            "photos" to PhotosOffloadHandler(context),
            "speech" to SpeechOffloadHandler(context),
        )
        for ((name, tool) in tools) {
            val body = status(tool, name)
            assertFalse(body.getBoolean("granted"))
            assertEquals("android", body.getString("scope"))
            assertTrue(body.getString("fix").endsWith("Permissions"))
            assertTrue(body.getJSONObject("permissions").length() > 0)
            if (name == "speech") assertFalse(body.getBoolean("has_record_audio_permission"))
        }
        verify(context, never()).contentResolver
        verify(asked, never()).edit()
        assertNull(OffloadPermissionManager.pendingRequest.value)
        assertNull(OffloadPermissionManager.pendingAndroidPermission.value)
        assertNull(OffloadPermissionManager.pendingSettingsGate.value)
    }

    @Test fun `coarse location suffices even if precise access was not requested`() {
        `when`(context.checkPermission(eq(Manifest.permission.ACCESS_COARSE_LOCATION), anyInt(), anyInt()))
            .thenReturn(PERMISSION_GRANTED)
        val body = status(LocationOffloadHandler(context), "location")
        assertTrue(body.getBoolean("granted"))
        val states = body.getJSONObject("permissions")
        assertEquals("granted", states.getString("ACCESS_COARSE_LOCATION"))
        assertEquals("not_requested", states.getString("ACCESS_FINE_LOCATION"))
    }

    @Test fun `notification status preserves the listener flag without sending a notification`() {
        val manager = mock(NotificationManager::class.java)
        `when`(context.getSystemService(Context.NOTIFICATION_SERVICE)).thenReturn(manager)
        val compat = mock(NotificationManagerCompat::class.java)
        `when`(compat.areNotificationsEnabled()).thenReturn(false)
        mockStatic(NotificationManagerCompat::class.java).use { managers ->
            managers.`when`<NotificationManagerCompat> { NotificationManagerCompat.from(context) }.thenReturn(compat)
            val body = status(NotificationOffloadHandler(context), "notification")
            assertFalse(body.getBoolean("can_post"))
            assertFalse(body.getBoolean("granted"))
            assertTrue(body.has("listener_access"))
            assertTrue(body.getString("fix").endsWith("Notifications"))
            verifyNoInteractions(manager)
        }
    }

    @Test fun `calendar read access does not imply write access or a permanent refusal`() {
        `when`(context.checkPermission(eq(Manifest.permission.READ_CALENDAR), anyInt(), anyInt()))
            .thenReturn(PERMISSION_GRANTED)
        `when`(asked.getBoolean(Manifest.permission.WRITE_CALENDAR, false)).thenReturn(true)
        val status = status(CalendarOffloadHandler(context), "calendar")
        assertTrue(status.getBoolean("granted"))
        val result = PermissionDiagnostics.denied(
            context, OffloadArgs(listOf("create")),
            listOf(Manifest.permission.READ_CALENDAR, Manifest.permission.WRITE_CALENDAR),
        )
        val denial = JSONObject(result.output)
        assertEquals(77, result.exitCode)
        assertEquals("permission_denied", denial.getString("error"))
        assertEquals("not_granted", denial.getJSONObject("permissions").getString("WRITE_CALENDAR"))
        assertTrue("WRITE_CALENDAR" in denial.getString("message"))
        assertFalse("READ_CALENDAR" in denial.getString("message"))
        assertFalse("declined" in denial.getString("message"))
    }
}
