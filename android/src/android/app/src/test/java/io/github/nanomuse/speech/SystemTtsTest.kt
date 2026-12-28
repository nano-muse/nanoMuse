package io.github.nanomuse.speech

import com.openminis.app.R
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test

class SystemTtsTest {
    private fun status(ready: Boolean, engines: List<String>?) =
        SystemTts.status(ready, engines) { if (it == R.string.nm_tts_missing) "install" else "check" }

    @Test fun `recommend installation only when no engine is visible`() {
        val missing = status(false, emptyList())
        assertEquals("no_engine", missing.getString("reason"))
        assertEquals("install", missing.getString("message"))
        val starting = status(false, listOf("system.voice"))
        assertEquals("engine_not_ready", starting.getString("reason"))
        assertEquals("system.voice", starting.getJSONArray("available_engines").getString(0))
        assertEquals("check", starting.getString("message"))
        val unavailable = status(false, null)
        assertEquals("probe_failed", unavailable.getString("reason"))
        assertEquals("check", unavailable.getString("message"))
    }

    @Test fun `successful initialization takes precedence over a restricted package query`() {
        val ready = status(true, emptyList())
        assertFalse(ready.has("reason"))
        assertFalse(ready.has("message"))
        assertEquals(0, ready.getJSONArray("available_engines").length())
    }
}
