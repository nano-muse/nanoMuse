package io.github.nanomuse.models

import com.openminis.app.data.model.LLMUsage
import org.json.JSONObject
import java.security.MessageDigest

/** Keep cache routing stable across summary replacement without exposing a chat id or user text. */
internal fun codexCacheKey(sessionId: String): String {
    val digest = MessageDigest.getInstance("SHA-256").digest("nanoMuse:codex:$sessionId".toByteArray())
    return "minis-" + digest.take(16).joinToString("") { "%02x".format(it) }
}

internal fun responsesUsage(usage: JSONObject): LLMUsage {
    val input = usage.optInt("input_tokens", 0).coerceAtLeast(0)
    val output = usage.optInt("output_tokens", 0).coerceAtLeast(0)
    fun detail(side: String, key: String, total: Int): Int? {
        val value = usage.optJSONObject("${side}_tokens_details")?.opt(key)
        // Some compatible Responses endpoints encode token counts as decimal strings.
        val count = when (value) {
            is Int -> value.toLong()
            is Long -> value
            is String -> value.toLongOrNull()
            else -> null
        }
        return count?.takeIf { it in 0L..total.toLong() }?.toInt()
    }
    val cached = detail("input", "cached_tokens", input)
    return LLMUsage(
        inputTokens = input - (cached ?: 0),
        outputTokens = output,
        cacheReadInputTokens = cached,
        latestContextTokens = input,
        reasoningTokens = detail("output", "reasoning_tokens", output),
    )
}

/** Keep the legacy numeric fields. Older rows also wrote zero when no count was supplied. */
internal fun usageRecord(usage: LLMUsage): String = JSONObject().apply {
    put("inputTokens", usage.inputTokens)
    put("outputTokens", usage.outputTokens)
    put("cacheCreationTokens", usage.cacheCreationInputTokens ?: 0)
    put("cacheReadTokens", usage.cacheReadInputTokens ?: 0)
    put("cacheReadReported", usage.cacheReadReported)
    put("latestContextTokens", usage.latestContextTokens)
    usage.reasoningTokens?.let { put("reasoningTokens", it) }
}.toString()

/** Only requests with a known cache count contribute to the rate. Reasoning is part of output. */
internal class UsageBreakdown {
    var measuredInput = 0L
        private set
    var cached = 0L
        private set
    var reasoning: Long? = null
        private set

    val hitRate: Double? get() = measuredInput.takeIf { it > 0 }?.let { cached * 100.0 / it }

    fun add(record: JSONObject) {
        val read = record.optLong("cacheReadTokens", record.optLong("cacheReadInputTokens", 0))
        if (read > 0 || (read == 0L && record.optBoolean("cacheReadReported", false))) {
            cached += read
            measuredInput += record.optLong("inputTokens", 0) + read +
                record.optLong("cacheCreationTokens", record.optLong("cacheCreationInputTokens", 0))
        }
        val count = record.optLong("reasoningTokens", -1)
        if (count in 0L..record.optLong("outputTokens", 0)) reasoning = (reasoning ?: 0) + count
    }
}
