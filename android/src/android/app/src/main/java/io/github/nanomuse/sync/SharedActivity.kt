package io.github.nanomuse.sync

import io.github.nanomuse.feed.FeedPost
import io.github.nanomuse.goals.Goal
import io.github.nanomuse.stringOrNull
import org.json.JSONArray
import org.json.JSONObject
import java.security.MessageDigest
import java.time.Instant
import java.time.ZoneId

/** Wire records are deliberately separate from FeedPost and Goal. They cannot be scheduled,
 * mounted into the sandbox, used as model context or turned into a conversation. */
internal data class Origin(val device: String, val id: String) {
    fun deletion(): JSONObject = JSONObject().put("device", device).put("id", id).put("deleted", true)
    val key: String get() = "$device/$id"
}

internal data class SharedPost(
    val origin: Origin,
    val deviceName: String,
    val title: String,
    val text: String,
    val createdAt: Long,
    val scope: String,
    val epoch: Long,
) {
    val day: String get() = Instant.ofEpochMilli(createdAt).atZone(ZoneId.systemDefault()).toLocalDate().toString()
}

internal data class SharedStep(val title: String, val status: String)
internal data class ProposedPlan(val id: String, val reason: String, val steps: List<String>)
internal data class GoalSummary(val title: String, val status: String, val steps: List<SharedStep>)
internal data class SharedGoal(
    val origin: Origin,
    val deviceName: String,
    val plan: GoalSummary,
    val proposal: ProposedPlan?,
    val decision: String,
    val seq: Long,
    val scope: String,
    val epoch: Long,
) {
    /** An opaque navigation hint. A notification cannot approve anything, even on the same account. */
    val route: String get() = fingerprint(scope, epoch, origin.key, seq, proposal?.id)
    val pending: Boolean get() = proposal != null && decision.isEmpty()

    fun decisionBody(device: String, accept: Boolean): JSONObject {
        require(pending && device != origin.device)
        return JSONObject().put("device", device).put("owner", origin.device).put("epoch", epoch)
            .put("id", origin.id).put("seq", seq).put("proposal_id", requireNotNull(proposal).id)
            .put("decision", if (accept) "accept" else "reject")
    }
}

internal fun fingerprint(vararg fields: Any?): String {
    val hex = "0123456789abcdef"
    val digest = MessageDigest.getInstance("SHA-256").digest(JSONArray(fields.asList()).toString().toByteArray())
    return buildString(digest.size * 2) {
        for (byte in digest) {
            append(hex[(byte.toInt() and 255) ushr 4])
            append(hex[byte.toInt() and 15])
        }
    }
}

/** A filename can be reused even in the same second. Only an append with a fresh local ID
 * enters the outbox, never an old post restored from a file or a change to a like. */
internal fun FeedPost.wireId(scope: String, epoch: Long) = fingerprint(scope, epoch, id, localId, createdAt / 1000, title, body)

internal fun FeedPost.shareable(): Boolean = preparation.isEmpty() && !chatBased && sourceSessions.isEmpty() &&
    goalId.isEmpty() && type in setOf("brief", "reminder", "idea", "goal", "memory", "note") &&
    body.isNotBlank() && body.trim() != "[quiet]"

private fun String.byteLimit(max: Int): String {
    val bytes = toByteArray()
    if (bytes.size <= max) return this
    var end = max
    while (end > 0 && bytes[end].toInt() and 0xc0 == 0x80) end--
    return String(bytes, 0, end, Charsets.UTF_8)
}

internal fun FeedPost.upload(id: String): JSONObject = JSONObject().put("id", id).put("kind", "post")
    .put("title", title.byteLimit(512)).put("text", body.byteLimit(16 * 1024)).put("quiet", false)
    .put("created_at", createdAt / 1000)

/** Wait for a mapping on this account before sharing a post generated in a conversation.
 * An unattached row would survive a later deletion of the originating chat. */
internal fun FeedPost.fromChat(id: String, chat: SyncConversation?, account: String, sideChats: Boolean): JSONObject? {
    if (chat == null || !chat.pushed || chat.deleted || chat.owner != account || chat.cid.isBlank()) return null
    if (chat.kind != "main" && !(chat.kind == "side" && sideChats)) return null
    return upload(id).put("cid", chat.cid)
}

private val wireId = Regex("[a-zA-Z0-9._:-]{1,128}")
private fun JSONObject.origin(): Origin = Origin(getString("device"), getString("id")).also {
    require(wireId.matches(it.id) && wireId.matches(it.device))
}
private fun JSONObject.deviceLabel() = stringOrNull("device_name")?.takeIf { it.isNotBlank() } ?: getString("device")
private fun JSONArray.objects() = List(length()) { getJSONObject(it) }

internal data class SharedFeed(
    val epoch: Long,
    val cursor: Long,
    val enabled: Boolean,
    val posts: List<SharedPost>,
    val deleted: Set<Origin>,
) {
    companion object {
        fun read(scope: String, response: JSONObject, last: SharedFeed?): SharedFeed {
            val epoch = response.getLong("epoch")
            val cursor = response.getLong("cursor")
            val enabled = response.getBoolean("enabled")
            if (!enabled) return SharedFeed(epoch, cursor, false, emptyList(), emptySet())
            if (response.optBoolean("unchanged")) return requireNotNull(last).also {
                require(it.enabled && epoch == it.epoch && cursor == it.cursor)
            }
            val deleted = mutableSetOf<Origin>()
            val entries = response.getJSONArray("entries").objects().mapNotNull { row ->
                val origin = row.origin()
                if (row.optBoolean("deleted")) {
                    deleted += origin
                    null
                } else {
                    SharedPost(origin, row.deviceLabel(), row.optString("title"), row.getString("text"),
                        Math.multiplyExact(row.getLong("created_at"), 1000L), scope, epoch)
                }
            }
            return SharedFeed(epoch, cursor, true, entries.distinctBy { it.origin }.filterNot { it.origin in deleted }, deleted)
        }
    }
}

internal data class SharedGoals(val epoch: Long, val cursor: Long, val enabled: Boolean, val goals: List<SharedGoal>) {
    companion object {
        fun read(scope: String, response: JSONObject, last: SharedGoals?): SharedGoals {
            val epoch = response.getLong("epoch")
            val cursor = response.getLong("cursor")
            val enabled = response.getBoolean("enabled")
            if (!enabled) return SharedGoals(epoch, cursor, false, emptyList())
            if (response.optBoolean("unchanged")) return requireNotNull(last).also {
                require(it.enabled && epoch == it.epoch && cursor == it.cursor)
            }
            val goals = response.getJSONArray("goals").objects().map { row ->
                val steps = row.getJSONArray("steps").objects().map { SharedStep(it.getString("title"), it.getString("status")) }
                val proposal = row.optJSONObject("proposal")?.let { p ->
                    val proposed = p.getJSONArray("steps")
                    val id = p.getString("id")
                    require(wireId.matches(id))
                    ProposedPlan(id, p.optString("reason"), List(proposed.length()) { proposed.getString(it) })
                }
                SharedGoal(row.origin(), row.deviceLabel(), GoalSummary(row.getString("title"), row.getString("status"), steps),
                    proposal, row.stringOrNull("decision").orEmpty(), row.getLong("seq"), scope, epoch)
            }
            require(goals.map { it.origin }.distinct().size == goals.size)
            return SharedGoals(epoch, cursor, true, goals)
        }
    }
}

/** Owner snapshots replace all this device's goals. Reject incomplete/oversize sets instead of
 * publishing the portion that fit. Android has no local proposal type. */
internal fun goalSnapshot(goals: List<Goal>, protected: Set<String>): Map<String, GoalSummary> {
    val visible = goals.filterNot { it.isProtectedBy(protected) }
    require(visible.size <= 200 && visible.distinctBy { it.id }.size == visible.size)
    return visible.associate { goal ->
        require(wireId.matches(goal.id) && goal.title.isNotBlank() && goal.title.length <= 1024 && goal.steps.size <= 100)
        val steps = goal.steps.map { step ->
            require(step.text.isNotBlank() && step.text.length <= 1024)
            SharedStep(step.text, if (step.done) "done" else "pending")
        }
        goal.id to GoalSummary(goal.title, goal.status.name.lowercase(), steps)
    }
}

internal class ActivityApi(
    private val api: RelaySyncApi,
    private val device: String,
    private val scope: String,
    private val account: String,
) {
    private fun snapshot(method: String, path: String, body: JSONObject? = null): JSONObject =
        api.activityRequest(method, path, device, body).also { require(it.getString("account_id") == account) }

    private fun get(channel: String, since: Long?) = snapshot("GET", channel + (since?.let { "?since=$it" } ?: ""))
    private fun request() = JSONObject().put("device", device)

    fun feed(last: SharedFeed?): SharedFeed = SharedFeed.read(scope, get("feed", last?.cursor), last)
    fun goals(last: SharedGoals?): SharedGoals = SharedGoals.read(scope, get("goals", last?.cursor), last)
    fun switchFeed(on: Boolean, epoch: Long) = SharedFeed.read(
        scope, snapshot("PUT", "feed", request().put("enabled", on).put("epoch", epoch)), null,
    )

    fun sendFeed(epoch: Long, entries: List<JSONObject>) {
        require(entries.size in 1..100)
        api.activityRequest("POST", "feed", device, request().put("epoch", epoch).put("entries", JSONArray(entries))).getLong("cursor")
    }

    fun publishGoals(observed: SharedGoals, goals: Map<String, GoalSummary>) {
        val rows = JSONArray()
        for ((id, goal) in goals) {
            val steps = JSONArray()
            goal.steps.forEach { steps.put(JSONObject().put("title", it.title).put("status", it.status)) }
            rows.put(JSONObject().put("id", id).put("title", goal.title).put("status", goal.status).put("steps", steps))
        }
        val body = request().put("epoch", observed.epoch).put("cursor", observed.cursor).put("goals", rows)
        api.activityRequest("PUT", "goals", device, body).getLong("cursor")
    }

    fun decide(goal: SharedGoal, accept: Boolean) {
        require(goal.scope == scope)
        check(api.activityRequest("POST", "goals/decision", device, goal.decisionBody(device, accept)).optBoolean("queued"))
    }
}
