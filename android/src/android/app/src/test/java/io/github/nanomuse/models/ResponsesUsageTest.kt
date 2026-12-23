package io.github.nanomuse.models

import com.openminis.app.data.model.LLMMessage
import com.openminis.app.data.model.LLMModel
import com.openminis.app.data.model.ThinkingLevel
import com.openminis.app.provider.openai.OpenAIProvider
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ResponsesUsageTest {
    private val model = LLMModel("gpt-6.3-astra", "GPT-6.3 Astra", "OpenAI", supportsReasoning = true)

    private fun body(provider: OpenAIProvider, id: String, text: String) = provider.buildResponsesAPIBody(
        messages = listOf(LLMMessage(LLMMessage.Role.USER, text)),
        systemPrompt = null,
        maxTokens = 1024,
        stream = true,
        thinkingLevel = ThinkingLevel.HIGH,
        sessionId = id,
    )

    @Test
    fun codexUsesOpaqueStableChatKeyAndSelectedEffort() {
        val provider = OpenAIProvider(oauthTokenProvider = { error("offline test") }, model = model)
        val first = body(provider, "private-chat", "Hi")
        val key = first.getString("prompt_cache_key")
        assertFalse(key.contains("private-chat"))
        assertEquals(key, body(provider, "private-chat", "summary").getString("prompt_cache_key"))
        assertNotEquals(key, body(provider, "other-chat", "Hi").getString("prompt_cache_key"))
        assertEquals("high", first.getJSONObject("reasoning").getString("effort"))
        assertFalse(first.getBoolean("store"))
    }

    @Test
    fun compatibleGatewaysDoNotReceiveTheCodexChatKey() {
        val provider = OpenAIProvider("test", model, "https://example.invalid/v1", useResponsesAPI = true)
        val key = body(provider, "first", "Hi").getString("prompt_cache_key")
        assertEquals(key, body(provider, "second", "Hi").getString("prompt_cache_key"))
        assertNotEquals(key, codexCacheKey("first"))
    }

    @Test
    fun compatibleCountsAcceptDecimalDigitsAndRejectOutOfRangeValues() {
        fun counted(count: Any) = responsesUsage(JSONObject()
            .put("input_tokens", 30)
            .put("input_tokens_details", JSONObject().put("cached_tokens", count)))
        assertEquals(8, counted("8").cacheReadInputTokens)
        assertEquals(22, counted("8").inputTokens)
        assertEquals(0, counted("0").cacheReadInputTokens)
        for (bad in listOf("31", "-1", "abc", "1.5", "4294967297", true)) {
            assertNull(counted(bad).cacheReadInputTokens)
        }
    }

    @Test
    fun measuredMissesDifferFromUnknownAndReasoningIsNotAddedTwice() {
        fun record(cache: Int?, reasoning: Int?) = responsesUsage(JSONObject().apply {
            put("input_tokens", 100)
            put("output_tokens", 20)
            cache?.let { put("input_tokens_details", JSONObject().put("cached_tokens", it)) }
            reasoning?.let { put("output_tokens_details", JSONObject().put("reasoning_tokens", it)) }
        })
        val stats = UsageBreakdown()
        stats.add(JSONObject("""{"inputTokens":100,"cacheReadTokens":0}"""))
        stats.add(JSONObject(usageRecord(record(null, null))))
        assertNull(stats.hitRate)
        assertNull(stats.reasoning)
        stats.add(JSONObject(usageRecord(record(0, 0))))
        assertEquals(0.0, stats.hitRate)
        assertEquals(0L, stats.reasoning)
        val partial = record(80, 12)
        assertEquals(20, partial.inputTokens)
        assertEquals(100, partial.latestContextTokens)
        assertEquals(20, partial.outputTokens)
        stats.add(JSONObject(usageRecord(partial)))
        assertEquals(40.0, stats.hitRate)
        assertEquals(80L, stats.cached)
        assertEquals(12L, stats.reasoning)
        assertNull(record(101, 21).cacheReadInputTokens)
        assertNull(record(-1, 21).reasoningTokens)
    }
}
