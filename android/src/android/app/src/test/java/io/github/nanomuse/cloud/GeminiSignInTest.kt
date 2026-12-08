package io.github.nanomuse.cloud

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class GeminiSignInTest {
    @Test
    fun rejectsEmptyAndPlaceholderCredentials() {
        assertFalse(GeminiSignIn.isConfigured("", ""))
        assertFalse(GeminiSignIn.isConfigured("cid.apps.googleusercontent.com", ""))
        assertFalse(GeminiSignIn.isConfigured("cid.apps.googleusercontent.com", "placeholder-xxxx-secret"))
        assertTrue(GeminiSignIn.isConfigured("cid.apps.googleusercontent.com", "real-byo-client-secret"))
    }

    @Test
    fun extractsProjectIdAcrossGoogleResponseShapes() {
        assertEquals("proj-a", GeminiSignIn.extractProjectId(JSONObject("""{"cloudaicompanionProject":"proj-a"}""")))
        assertEquals("proj-b", GeminiSignIn.extractProjectId(JSONObject("""{"project":"projects/proj-b"}""")))
        assertEquals("proj-c", GeminiSignIn.extractProjectId(JSONObject("""{"gcpProjectId":"proj-c"}""")))
        assertEquals("proj-d", GeminiSignIn.extractProjectId(JSONObject("""{"projectId":"proj-d"}""")))
    }
}
