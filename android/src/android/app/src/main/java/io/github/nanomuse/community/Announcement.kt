package io.github.nanomuse.community

import org.json.JSONObject
import java.net.URI
import java.security.MessageDigest

/** Public relay notices, never part of a conversation or a model prompt. */
data class Announcement(
    val id: String,
    val revision: Int,
    val publishedAt: Long,
    val expiresAt: Long?,
    val title: LocalizedAnnouncementText,
    val body: LocalizedAnnouncementText,
    val action: AnnouncementAction?,
) {
    val dismissalKey: String get() = "$id:$revision"
    fun isCurrent(now: Long): Boolean = publishedAt <= now && (expiresAt == null || expiresAt > now)
}

data class LocalizedAnnouncementText(val en: String, val zh: String?) {
    fun forLanguage(language: String): String = if (language.startsWith("zh", true)) zh ?: en else en
}

data class AnnouncementAction(val url: String, val label: LocalizedAnnouncementText)

data class AnnouncementFeed(val items: List<Announcement>, val serverTime: Long)

/** Calibrate to the relay rather than assuming the phone has its clock set correctly. */
data class AnnouncementClock(val serverTime: Long, val wallMillis: Long, val monotonicMillis: Long) {
    fun now(currentWallMillis: Long, currentMonotonicMillis: Long): Long = serverTime +
        maxOf(0, currentWallMillis - wallMillis, currentMonotonicMillis - monotonicMillis) / 1000
}

data class AnnouncementScope(val relay: String, val account: String) {
    // Hash separate, length-delimited fields so preferences contain no account identifiers.
    val storageKey: String get() {
        val value = "${relay.length}:$relay${account.length}:$account"
        return MessageDigest.getInstance("SHA-256").digest(value.toByteArray(Charsets.UTF_8))
            .joinToString("") { "%02x".format(it) }
    }
}

data class AnnouncementState(
    val scope: AnnouncementScope? = null,
    val items: List<Announcement> = emptyList(),
    val dismissed: Set<String> = emptySet(),
    val loading: Boolean = false,
    val failed: Boolean = false,
    val clock: AnnouncementClock? = null,
) {
    fun current(now: Long): List<Announcement> = items.filter { it.isCurrent(now) }
    fun banner(now: Long): Announcement? = current(now).firstOrNull { it.dismissalKey !in dismissed }
    fun received(requestScope: AnnouncementScope, result: List<Announcement>?, receivedClock: AnnouncementClock? = null): AnnouncementState =
        if (scope != requestScope) this else copy(
            items = result ?: items,
            loading = false,
            failed = result == null,
            clock = if (result != null) receivedClock else clock,
        )
}

object AnnouncementParser {
    const val MAX_BYTES = 1024 * 1024
    private val idPattern = Regex("[A-Za-z0-9][A-Za-z0-9._-]{0,95}")

    /** A malformed envelope is a failed fetch; malformed individual notices cannot hide valid ones. */
    fun parse(raw: String): AnnouncementFeed {
        require(raw.toByteArray(Charsets.UTF_8).size <= MAX_BYTES)
        val root = JSONObject(raw)
        val serverTime = integer(root, "server_time")
        require(serverTime >= 0 && serverTime <= 253402300799L)
        val entries = root.getJSONArray("announcements")
        require(entries.length() <= 20)
        val items = (0 until entries.length()).mapNotNull { index ->
            runCatching { parseOne(entries.getJSONObject(index)) }.getOrNull()
        }.sortedWith(compareByDescending<Announcement> { it.revision })
            .distinctBy { it.id }
            .sortedByDescending { it.publishedAt }
        return AnnouncementFeed(items, serverTime)
    }

    private fun parseOne(entry: JSONObject): Announcement {
        val id = entry.getString("id")
        require(idPattern.matches(id))
        val revision = integer(entry, "revision")
        require(revision in 1..Int.MAX_VALUE.toLong())
        val publishedAt = integer(entry, "published_at")
        require(publishedAt >= 0)
        val expiresAt = if (entry.isNull("expires_at")) null else integer(entry, "expires_at")
        require(expiresAt == null || expiresAt > publishedAt)
        // An unsafe optional action is omitted while the plain-text notice remains readable.
        val action = entry.optJSONObject("action")?.let { value ->
            runCatching {
                val url = value.getString("url")
                require(safeLink(url))
                AnnouncementAction(url, localized(value.getJSONObject("label"), 160))
            }.getOrNull()
        }
        return Announcement(
            id, revision.toInt(), publishedAt, expiresAt,
            localized(entry.getJSONObject("title"), 160),
            localized(entry.getJSONObject("body"), 4000), action,
        )
    }

    private fun integer(value: JSONObject, key: String): Long {
        val number = value.get(key)
        require(number is Int || number is Long)
        return (number as Number).toLong()
    }

    private fun localized(value: JSONObject, max: Int): LocalizedAnnouncementText {
        fun text(language: String): String? {
            val text = value.opt(language) as? String ?: return null
            require(text.isNotBlank() && text.codePointCount(0, text.length) <= max)
            require(text.none { it < ' ' && it != '\n' && it != '\t' && it != '\r' })
            return text
        }
        return LocalizedAnnouncementText(requireNotNull(text("en")), text("zh"))
    }

    fun safeLink(value: String): Boolean = runCatching {
        val uri = URI(value)
        value.length <= 2048 && uri.scheme.equals("https", true) &&
            !uri.host.isNullOrBlank() && uri.rawUserInfo == null &&
            !value.contains('\\') && value.none { it.isISOControl() }
    }.getOrDefault(false)
}
