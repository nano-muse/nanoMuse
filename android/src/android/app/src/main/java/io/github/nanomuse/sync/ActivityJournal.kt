package io.github.nanomuse.sync

import io.github.nanomuse.feed.FeedPost
import org.json.JSONArray
import org.json.JSONObject

/** The outbox stores IDs, never post text. Only FeedStore.append adds IDs, so observing a
 * new opt-in (including a different account or a wipe) never sweeps old files into sync. */
internal data class ActivityJournal(
    val feedEpoch: Long? = null,
    val stoppingFeedEpoch: Long? = null,
    val feedUnavailable: Boolean = false,
    val outgoing: Map<String, String> = emptyMap(), // wire ID to the originating local session, if any
    val published: Set<String> = emptySet(),
    val removals: Set<Origin> = emptySet(),
    val shareEpoch: Long? = null,
    val clearing: Boolean = false,
    val notified: Set<String> = emptySet(),
) {
    /** Stop accepting posts immediately, even if the previous upload has not finished yet. */
    fun stopFeed(epoch: Long): ActivityJournal {
        check(epoch == feedEpoch)
        return copy(feedEpoch = null, stoppingFeedEpoch = epoch, outgoing = emptyMap(), published = emptySet(), removals = emptySet())
    }

    /** An older relay has not acknowledged a deletion or withdrawal. Keep the original
     * epoch but stop collecting new text until a complete snapshot confirms sharing. */
    fun unavailable(feed: Boolean): ActivityJournal = if (feed) {
        copy(feedUnavailable = feedEpoch != null || stoppingFeedEpoch != null)
    } else copy(notified = emptySet())

    fun observe(feed: SharedFeed): ActivityJournal {
        val epoch = feed.epoch.takeIf { feed.enabled }
        if (epoch == (stoppingFeedEpoch ?: feedEpoch)) return if (feedUnavailable) copy(feedUnavailable = false) else this
        return copy(feedEpoch = epoch, stoppingFeedEpoch = null, feedUnavailable = false,
            outgoing = emptyMap(), published = emptySet(), removals = emptySet())
    }

    fun observe(goals: SharedGoals): ActivityJournal =
        if (goals.enabled && goals.epoch == shareEpoch) this else copy(shareEpoch = null, clearing = false)

    fun append(scope: String, posts: List<FeedPost>, session: String?): ActivityJournal {
        if (feedUnavailable) return this
        val epoch = feedEpoch ?: return this
        val fresh = posts.filter { it.shareable() }.associate { it.wireId(scope, epoch) to session.orEmpty() }
        return copy(outgoing = outgoing + fresh)
    }

    fun remove(origin: Origin, device: String): ActivityJournal = copy(
        outgoing = if (origin.device == device) outgoing - origin.id else outgoing,
        removals = removals + origin,
    )

    /** Remove just the acknowledged batch. A new write or deletion may have arrived in flight. */
    fun acknowledged(epoch: Long, ids: Set<String>, deleted: Set<Origin>): ActivityJournal =
        if (epoch != feedEpoch) this else copy(outgoing = outgoing - ids, published = published + ids, removals = removals - deleted)

    fun serialize(): String = JSONObject()
        .put("feed", feedEpoch).put("stopping_feed", stoppingFeedEpoch).put("feed_unavailable", feedUnavailable)
        .put("outgoing", JSONObject(outgoing)).put("published", JSONArray(published))
        .put("removals", JSONArray(removals.map { it.deletion() }))
        .put("goals", shareEpoch).put("clearing", clearing).put("notified", JSONArray(notified)).toString()

    companion object {
        fun read(text: String): ActivityJournal {
            val o = JSONObject(text)
            val out = o.getJSONObject("outgoing")
            val deletions = o.getJSONArray("removals")
            val alerts = o.getJSONArray("notified")
            val published = o.getJSONArray("published")
            return ActivityJournal(
                feedEpoch = if (o.isNull("feed")) null else o.getLong("feed"),
                stoppingFeedEpoch = if (o.isNull("stopping_feed")) null else o.getLong("stopping_feed"),
                feedUnavailable = o.optBoolean("feed_unavailable"),
                outgoing = out.keys().asSequence().associateWith { out.getString(it) },
                published = List(published.length()) { published.getString(it) }.toSet(),
                removals = List(deletions.length()) { i ->
                    val row = deletions.getJSONObject(i)
                    Origin(row.getString("device"), row.getString("id"))
                }.toSet(),
                shareEpoch = if (o.isNull("goals")) null else o.getLong("goals"),
                clearing = o.getBoolean("clearing"),
                notified = List(alerts.length()) { alerts.getString(it) }.toSet(),
            )
        }
    }
}
