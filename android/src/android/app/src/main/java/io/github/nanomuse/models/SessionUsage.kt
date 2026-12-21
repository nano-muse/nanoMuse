package io.github.nanomuse.models

import android.content.Context
import com.openminis.app.data.db.ChatDao
import io.github.nanomuse.account.AccountData
import io.github.nanomuse.feed.FeedFlow
import io.github.nanomuse.guard.AppAccess
import io.github.nanomuse.guard.SessionAccess
import io.github.nanomuse.sync.ConversationSync
import io.github.nanomuse.sync.SyncDatabase
import org.json.JSONObject
import java.time.Instant

/** An assistant message, not necessarily a provider request. Never select the transcript. */
data class SessionUsageRow(val createdAt: Long, val modelId: String?, val tokenUsage: String?) {
    internal fun report(): JSONObject = JSONObject().apply {
        put("created_at", Instant.ofEpochMilli(createdAt).toString())
        modelId?.takeIf { modelName.matches(it) && "://" !in it }?.let { put("model_id", it) }
        val record = tokenUsage?.let { runCatching { JSONObject(it) }.getOrNull() } ?: return@apply
        // Backups may contain arbitrary JSON. Only emit known, nonnegative integer counts.
        fun count(name: String): Int? = (record.opt(name) as? Int)?.takeIf { it >= 0 }
        val usage = JSONObject()
        count("inputTokens")?.let { usage.put("inputTokens", it) }
        // Codex records inputTokens net of cache hits. The context count includes those hits.
        count("latestContextTokens")?.takeIf { it > 0 }?.let { usage.put("latestContextTokens", it) }
        count("outputTokens")?.let { output ->
            usage.put("outputTokens", output)
            count("reasoningTokens")?.takeIf { it <= output }?.let { usage.put("reasoningTokens", it) }
        }
        // Legacy records wrote zero for missing cache metrics. Do not invent a cache miss.
        val read = count("cacheReadTokens") ?: count("cacheReadInputTokens")
        if (read != null && (read > 0 || record.opt("cacheReadReported") == true)) {
            usage.put("cacheReadTokens", read)
        }
        val written = count("cacheCreationTokens") ?: count("cacheCreationInputTokens")
        if (written != null && written > 0) usage.put("cacheCreationTokens", written)
        if (usage.length() > 0) put("token_usage", usage)
    }

    private companion object {
        val modelName = Regex("""[a-zA-Z0-9][a-zA-Z0-9._:/+-]{0,191}""")
    }
}

internal suspend fun readSessionUsage(
    ctx: Context,
    dao: ChatDao,
    id: String,
    offset: Int,
    limit: Int,
    startMs: Long?,
    endMs: Long?,
): List<SessionUsageRow>? {
    val owner = AccountData.key(ctx)
    suspend fun visible() = !AppAccess.locked.value && !SessionAccess.isProtected(id) &&
        id !in ConversationSync.hidden.value && id !in FeedFlow.hidden.value &&
        SyncDatabase.get(ctx).dao().ownedCandidates(owner, listOf(id)).isNotEmpty() &&
        owner == AccountData.key(ctx)
    if (!visible()) return null
    return dao.assistantUsagePage(id, offset, limit, startMs, endMs).takeIf { visible() }
}
