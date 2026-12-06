package io.github.nanomuse.community

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class AnnouncementTest {
    private val scope = AnnouncementScope("https://relay.example.test", "account-a")

    private fun entry(id: String = "notice", revision: Int = 1): JSONObject = JSONObject()
        .put("id", id).put("revision", revision).put("published_at", 100)
        .put("expires_at", 300)
        .put("title", JSONObject().put("en", "Service update").put("zh", "服务公告"))
        .put("body", JSONObject().put("en", "Read the update here.\nYou can return later."))
        .put("action", JSONObject().put("url", "https://example.test/community/")
            .put("label", JSONObject().put("en", "Read more")))

    private fun feed(vararg entries: JSONObject): List<Announcement> = AnnouncementParser.parse(
        JSONObject().put("server_time", 200).put("announcements", JSONArray(entries.toList())).toString(),
    ).items

    @Test fun `localization falls back to English and text stays plain`() {
        val announcement = feed(entry())[0]
        assertEquals("服务公告", announcement.title.forLanguage("zh-TW"))
        assertEquals("Service update", announcement.title.forLanguage("fr"))
        assertEquals("Read the update here.\nYou can return later.", announcement.body.forLanguage("zh"))
    }

    @Test fun `scope and revisions cannot inherit another dismissal`() {
        val original = feed(entry())[0]
        val state = AnnouncementState(scope, listOf(original), setOf(original.dismissalKey))
        assertNull(state.banner(200))
        assertEquals(listOf(original), state.current(200)) // Settings can reopen it.
        val updated = feed(entry(revision = 2))[0]
        assertEquals(updated, state.copy(items = listOf(updated)).banner(200))
        assertNotEquals(scope.storageKey, scope.copy(account = "account-b").storageKey)
        assertNotEquals(scope.storageKey, scope.copy(relay = "https://other.example.test").storageKey)
        assertNotEquals(AnnouncementScope("ab", "c").storageKey, AnnouncementScope("a", "bc").storageKey)
    }

    @Test fun `a late response cannot replace a different account or server`() {
        val current = AnnouncementState(scope.copy(account = "account-b"))
        assertEquals(current, current.received(scope, feed(entry())))
        assertEquals(current, current.received(scope, null))
    }

    @Test fun `failed fetch preserves notices and dismissal while successful removal clears them`() {
        val items = feed(entry())
        val state = AnnouncementState(scope, items, setOf(items[0].dismissalKey), loading = true)
        val failed = state.received(scope, null)
        assertEquals(items, failed.items)
        assertEquals(state.dismissed, failed.dismissed)
        assertTrue(failed.failed)
        assertFalse(failed.loading)
        assertTrue(failed.received(scope, emptyList()).items.isEmpty())
    }

    @Test fun `future and expired notices are hidden including the expiry boundary`() {
        val state = AnnouncementState(scope, feed(entry()))
        assertNull(state.banner(99))
        assertNotNull(state.banner(100))
        assertNull(state.banner(300))
        assertTrue(state.current(300).isEmpty())
    }

    @Test fun `unsafe optional links are never offered without losing the notice`() {
        for (url in listOf("javascript:alert(1)", "http://example.test", "file:///tmp/file",
            "https://user:password@example.test", "https://example.test\\@other.test", "https://example.test/\n")) {
            val item = entry()
            item.getJSONObject("action").put("url", url)
            assertNull(url, feed(item).single().action)
        }
    }

    @Test fun `malformed entries cannot hide valid peers or overrun content limits`() {
        val invalid = entry("invalid").put("revision", 1.5)
        val oversized = entry("long").put("body", JSONObject().put("en", "x".repeat(4001)))
        val valid = entry("valid").put("title", JSONObject().put("en", "😀".repeat(160)))
        assertEquals(listOf("valid"), feed(invalid, oversized, valid).map { it.id })
        assertTrue(feed(entry().put("title", JSONObject().put("en", "😀".repeat(161)))).isEmpty())
        assertTrue(feed(entry().put("id", "../unsafe")).isEmpty())
        assertTrue(feed(entry().put("expires_at", 99)).isEmpty())
    }

    @Test fun `duplicate IDs use newest revision and notices are ordered by publication`() {
        val items = feed(entry("old"), entry("new").put("published_at", 150), entry("old", 2))
        assertEquals(listOf("new", "old"), items.map { it.id })
        assertEquals(2, items.last().revision)
    }

    @Test fun `oversized feed and malformed envelope are failed requests`() {
        for (raw in listOf("{}", "[]", " ".repeat(AnnouncementParser.MAX_BYTES + 1),
            JSONObject().put("server_time", 200).put("announcements", JSONArray(List(21) { entry("n$it") })).toString())) {
            assertTrue(runCatching { AnnouncementParser.parse(raw) }.isFailure)
        }
    }

    @Test fun `relay clock handles incorrect device time and backward wall clock changes`() {
        val clock = AnnouncementClock(serverTime = 200, wallMillis = 900_000_000, monotonicMillis = 500_000)
        assertEquals(200, clock.now(900_000_000, 500_000))
        assertEquals(210, clock.now(100_000, 510_000))
        assertEquals(220, clock.now(900_020_000, 520_000))
        assertNotNull(AnnouncementState(scope, feed(entry())).banner(clock.now(900_000_000, 500_000)))
        assertNull(AnnouncementState(scope, feed(entry())).banner(clock.now(100_000, 600_000)))
    }
}
