package io.github.nanomuse.models

import com.openminis.app.data.model.LLMUsage
import com.openminis.app.data.repository.ChatRepository
import com.openminis.app.sandbox.NativeOffloadRequest
import com.openminis.app.sandbox.offload.SessionsOffloadHandler
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.mockito.Mockito.*

class SessionUsageTest {
    private val repository = mock(ChatRepository::class.java)
    private fun query(vararg args: String) = SessionsOffloadHandler(repository).handle(
        NativeOffloadRequest(1, listOf("minis-sessions-cli", "usage", *args), emptyMap(), "/"),
    )

    @Test fun readsOnlyTheRequestedPageAndNoConversationContent(): Unit = runBlocking {
        val record = usageRecord(LLMUsage(17, 5, cacheReadInputTokens = 0, reasoningTokens = 3))
        `when`(repository.sessionUsagePage("session", 7, 2, null, null)).thenReturn(
            listOf(
                SessionUsageRow(1000, "family/model-v1", record),
                SessionUsageRow(2000, "later-model", null),
            )
        )
        val result = query("--id", "session", "--offset", "7", "--limit", "1", "--full", "-q")
        assertEquals(0, result.exitCode)
        val data = JSONObject(result.output)
        assertTrue(data.getBoolean("has_more"))
        assertEquals(1, data.getInt("count"))
        assertEquals(7, data.getInt("offset"))
        val messages = data.getJSONArray("assistant_messages")
        assertEquals(1, messages.length())
        val row = messages.getJSONObject(0)
        assertEquals(setOf("created_at", "model_id", "token_usage"), row.keySet())
        assertEquals("1970-01-01T00:00:01Z", row.getString("created_at"))
        assertEquals("family/model-v1", row.getString("model_id"))
        val counts = row.getJSONObject("token_usage")
        assertEquals(17, counts.getInt("inputTokens"))
        assertEquals(5, counts.getInt("outputTokens"))
        assertEquals(3, counts.getInt("reasoningTokens"))
        assertEquals(0, counts.getInt("cacheReadTokens"))
        verify(repository).sessionUsagePage("session", 7, 2, null, null)
        verifyNoMoreInteractions(repository)
    }

    @Test fun oldZeroAndMalformedCountsStayUnknown() {
        val legacy = """{"inputTokens":9,"outputTokens":3,"cacheReadTokens":0,"cacheCreationTokens":0}"""
        val usage = SessionUsageRow(0, null, legacy).report().getJSONObject("token_usage")
        assertEquals(setOf("inputTokens", "outputTokens"), usage.keySet())
        val bad = """{"inputTokens":"secret","outputTokens":-3,"reasoningTokens":9,"text":"secret"}"""
        for (raw in listOf(bad, null, "not-json")) {
            val row = SessionUsageRow(0, "https://invalid.test/secret", raw).report()
            assertEquals(setOf("created_at"), row.keySet())
        }
    }

    @Test fun codexTotalInputIncludesTheCacheHitSubset() {
        val received = JSONObject("""{"input_tokens":1000,"input_tokens_details":{"cached_tokens":800}}""")
        val stored = usageRecord(responsesUsage(received))
        val counts = SessionUsageRow(0, null, stored).report().getJSONObject("token_usage")
        assertEquals(1000, counts.getInt("latestContextTokens"))
        assertEquals(800, counts.getInt("cacheReadTokens"))
        assertEquals(200, counts.getInt("inputTokens"))
    }

    @Test fun invalidDatesNeverExpandTheScopeOfAReport() {
        for (args in listOf(
            listOf("--start"),
            listOf("--end", "2026-02-29"),
            listOf("--start", "2026-01-01x"),
            listOf("--end", "2026-01-01", "--end", "2026-01-02"),
            listOf("--start", "2026-01-02", "--end", "2026-01-01"),
        )) {
            val result = query("--id", "session", *args.toTypedArray())
            assertEquals(2, result.exitCode)
            assertEquals("INVALID_ARGS", JSONObject(result.output).getJSONObject("data").getString("error"))
        }
        verifyNoInteractions(repository)
    }

    @Test fun dateBoundsCoverOneLocalDayInclusively(): Unit = runBlocking {
        val day = java.time.LocalDate.of(2024, 2, 29)
        val zone = java.time.ZoneId.systemDefault()
        val start = day.atStartOfDay(zone).toInstant().toEpochMilli()
        val end = day.plusDays(1).atStartOfDay(zone).toInstant().toEpochMilli() - 1
        `when`(repository.sessionUsagePage("session", 0, 51, start, end)).thenReturn(emptyList())
        assertEquals(0, query("--id", "session", "--start", "$day", "--end=$day").exitCode)
        verify(repository).sessionUsagePage("session", 0, 51, start, end)
    }

    @Test fun doesNotFallBackToTranscriptWhenUsageUnavailable() {
        assertEquals(2, query().exitCode)
        val denied = query("--id", "protected", "--full")
        assertEquals(77, denied.exitCode)
        assertFalse(denied.output.contains("protected"))
        assertFalse(denied.output.contains("text"))
    }
}
