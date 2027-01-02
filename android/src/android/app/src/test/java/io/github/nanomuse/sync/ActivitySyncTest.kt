package io.github.nanomuse.sync

import io.github.nanomuse.feed.FeedPost
import io.github.nanomuse.goals.Goal
import io.github.nanomuse.goals.GoalStep
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class ActivitySyncTest {
    private val device = "phone-a"
    private val scope = fingerprint("relay", "account", device)
    private val feed = SharedFeed(7, 15, true, emptyList(), emptySet())
    private val post = FeedPost("2026-01-01", 1, "A post", "note", "", "First post", listOf("local evidence"),
        1_766_245_600_123L, false, File("01.md"))
    private val goals = """{"account_id":"account","enabled":true,"epoch":5,"cursor":22,"goals":[{
        "device":"server-a","device_name":"Server","id":"plan1","title":"Read a book","status":"active","seq":13,
        "steps":[{"title":"Chapter 1","status":"done"}],"decision":"",
        "proposal":{"id":"p1","reason":"Time","steps":["Read two chapters", "Take notes"]}}]}"""

    @Test fun `new items only after opt-in and scoped to this account and epoch`() {
        val local = ActivityJournal().append(scope, listOf(post), null)
        val active = local.observe(feed)
        assertTrue(active.outgoing.isEmpty())
        val excluded = listOf(post.copy(preparation = "prepared"), post.copy(chatBased = true),
            post.copy(sourceSessions = listOf("session")), post.copy(body = "[quiet]"), post.copy(type = "approval"))
        assertTrue(active.append(scope, excluded, null).outgoing.isEmpty())
        val next = active.append(scope, listOf(post), "chat")
        val id = next.outgoing.keys.single()
        assertEquals(post.copy(liked = true, createdAt = post.createdAt - 123).wireId(scope, 7), id)
        assertNotEquals(post.wireId("other", 7), id)
        assertNotEquals(post.copy(localId = "next").wireId(scope, 7), id)
        assertNotEquals(post.copy(body = "New text").wireId(scope, 7), id)
        assertTrue(next.observe(feed.copy(epoch = 8)).outgoing.isEmpty())
        assertTrue(next.observe(feed.copy(enabled = false)).outgoing.isEmpty())
        assertFalse(next.serialize().contains(post.body))
    }

    @Test fun `a post from a chat must not become an orphan or leave a different account`() {
        val chat = SyncConversation("local", "shared", "side", device, "Phone", null, pushed = true, owner = "account")
        val id = post.wireId(scope, 7)
        for (unavailable in listOf(null, chat.copy(pushed = false), chat.copy(owner = "other"), chat.copy(deleted = true))) {
            assertNull(post.fromChat(id, unavailable, "account", sideChats = true))
        }
        assertNull(post.fromChat(id, chat, "account", sideChats = false))
        assertEquals("shared", post.fromChat(id, chat, "account", sideChats = true)?.getString("cid"))
        assertEquals("shared", post.fromChat(id, chat.copy(kind = "main"), "account", sideChats = false)?.getString("cid"))
    }

    @Test fun `a deletion survives offline restart and a late acknowledgment of the add`() {
        val initial = ActivityJournal().observe(feed).append(scope, listOf(post), null)
        val own = Origin(device, initial.outgoing.keys.single())
        val other = Origin("server", own.id)
        val hidden = initial.remove(other, device)
        assertTrue(own.id in hidden.outgoing)
        val removed = hidden.remove(own, device)
        val restarted = ActivityJournal.read(removed.serialize()).acknowledged(7, setOf(own.id), emptySet())
        assertTrue(restarted.outgoing.isEmpty())
        assertEquals(setOf(own, other), restarted.removals)
        assertEquals(setOf(own), restarted.acknowledged(7, emptySet(), setOf(other)).removals)
        assertEquals(restarted, restarted.acknowledged(6, emptySet(), setOf(other)))
        assertTrue(restarted.observe(feed.copy(epoch = 8)).removals.isEmpty())
    }

    @Test fun `a temporary relay rollback preserves offline deletes only for the original generation`() {
        val remote = Origin("server-a", "post1")
        val pending = ActivityJournal().observe(feed).remove(remote, device)
        val missing = ActivityJournal.read(pending.unavailable(feed = true).serialize())
        assertFalse(missing.view(scope, device).feedAvailable)
        assertTrue(missing.append(scope, listOf(post), null).outgoing.isEmpty())
        val restored = missing.observe(feed.copy(cursor = 30))
        assertTrue(restored.view(scope, device).feedEnabled)
        assertEquals(setOf(remote), restored.removals)
        assertTrue(missing.observe(feed.copy(epoch = 8)).removals.isEmpty())
        assertTrue(missing.observe(feed.copy(enabled = false)).removals.isEmpty())
    }

    @Test fun `a temporary relay rollback does not acknowledge pending withdrawals`() {
        val before = ActivityJournal(shareEpoch = 5, clearing = true).observe(feed).stopFeed(feed.epoch)
        val missing = before.unavailable(feed = true).unavailable(feed = false)
        val restored = ActivityJournal.read(missing.serialize())
        val plans = SharedGoals.read(scope, JSONObject(goals), null)
        assertEquals(before, restored.observe(feed).observe(plans))
        val changed = restored.observe(feed.copy(epoch = 9)).observe(plans.copy(epoch = 6))
        assertNull(changed.stoppingFeedEpoch)
        assertFalse(changed.clearing)
        assertNull(changed.shareEpoch)
    }

    @Test fun `turning off offline survives restart and a late upload receipt without replaying old posts`() {
        val active = ActivityJournal().observe(feed).append(scope, listOf(post), null)
        val oldFormat = JSONObject(active.serialize()).apply { remove("stopping_feed"); remove("feed_unavailable") }
        assertEquals(active, ActivityJournal.read(oldFormat.toString()))
        val cold = active.view(scope, device)
        assertTrue(cold.feedAvailable && cold.feedEnabled)
        assertFalse(ActivityJournal().view(scope, device).feedAvailable)
        val stopped = active.stopFeed(7)
        val restored = ActivityJournal.read(stopped.serialize()).observe(feed.copy(cursor = 18))
            .acknowledged(7, active.outgoing.keys, emptySet()).append(scope, listOf(post), null)
        assertNull(restored.feedEpoch)
        assertEquals(7L, restored.stoppingFeedEpoch)
        val waiting = restored.view(scope, device)
        assertTrue(waiting.feedAvailable && waiting.stoppingFeed)
        assertFalse(waiting.feedEnabled)
        assertTrue(restored.outgoing.isEmpty())
        assertTrue(restored.published.isEmpty())
        assertEquals(ActivityJournal(), restored.observe(feed.copy(enabled = false, epoch = 8)))
        val restartedElsewhere = restored.observe(feed.copy(epoch = 9))
        assertNull(restartedElsewhere.stoppingFeedEpoch)
        assertTrue(restartedElsewhere.outgoing.isEmpty())
        assertThrows(IllegalStateException::class.java) { restartedElsewhere.stopFeed(7) }
        assertEquals(1, restartedElsewhere.append(scope, listOf(post), null).outgoing.size)
    }

    @Test fun `a delayed stop cannot turn off a new generation of Feed sharing`() {
        MockWebServer().use { server ->
            server.start()
            val api = ActivityApi(RelaySyncApi(server.url("/").toString().trimEnd('/'), "test", "test"), device, scope, "account")
            server.enqueue(MockResponse().setResponseCode(409).setBody("""{"error":"sync_reset"}"""))
            server.enqueue(MockResponse().setBody("""{"account_id":"account","enabled":true,"epoch":9,"cursor":30,"entries":[]}"""))
            val pending = ActivityJournal().observe(feed).stopFeed(feed.epoch)
            assertEquals(409, assertThrows(SyncException::class.java) { api.switchFeed(false, pending.stoppingFeedEpoch!!) }.status)
            val request = server.takeRequest()
            assertEquals("PUT", request.method)
            assertEquals("/v1/sync/feed", request.path)
            val sent = JSONObject(request.body.readUtf8())
            assertFalse(sent.getBoolean("enabled"))
            assertEquals(7, sent.getInt("epoch"))
            assertEquals(device, sent.getString("device"))
            val next = pending.observe(api.feed(null))
            assertEquals(9L, next.feedEpoch)
            assertNull(next.stoppingFeedEpoch)
            assertEquals(2, server.requestCount)
        }
    }

    @Test fun `wire text is bounded on Unicode boundaries and metadata never leaves the device`() {
        val huge = post.copy(body = "試".repeat(7000), title = "🌎".repeat(160))
        val row = huge.upload(huge.wireId(scope, 7))
        assertEquals("試".repeat(5461), row.getString("text"))
        assertEquals("🌎".repeat(128), row.getString("title"))
        assertEquals(post.createdAt / 1000, row.getLong("created_at"))
        assertFalse(row.toString().contains("local evidence"))
        assertFalse(row.has("source"))
    }

    @Test fun `a full snapshot replaces, unchanged preserves, and tombstones are origin-specific`() {
        val payload = JSONObject("""{"enabled":true,"epoch":7,"cursor":16,"entries":[
            {"id":"same","device":"server-a","kind":"background","quiet":true,"text":"Quiet work","created_at":500},
            {"id":"same","device":"server-b","deleted":true}]}""")
        val first = SharedFeed.read(scope, payload, feed)
        assertEquals("Quiet work", first.posts.single().text)
        assertEquals(500000L, first.posts.single().createdAt)
        assertEquals(setOf(Origin("server-b", "same")), first.deleted)
        val unchanged = JSONObject("""{"enabled":true,"epoch":7,"cursor":16,"unchanged":true,"entries":[]}""")
        assertSame(first, SharedFeed.read(scope, unchanged, first))
        assertThrows(IllegalArgumentException::class.java) { SharedFeed.read(scope, unchanged, null) }
        assertTrue(SharedFeed.read(scope, unchanged.put("unchanged", false), first).posts.isEmpty())
    }

    @Test fun `local goals do not send private fields, duplicate ids or a partial snapshot`() {
        val local = Goal(id = "g1", title = "Title", why = "Local rationale", steps = listOf(GoalStep("First", true)))
        val hidden = local.copy(id = "g2", sessionId = "locked")
        val visible = goalSnapshot(listOf(local, hidden), setOf("locked"))
        assertEquals(setOf("g1"), visible.keys)
        assertEquals("done", visible.getValue("g1").steps.single().status)
        assertThrows(IllegalArgumentException::class.java) { goalSnapshot(listOf(local, local), emptySet()) }
        assertThrows(IllegalArgumentException::class.java) {
            goalSnapshot(listOf(local, hidden.copy(title = "x".repeat(1025))), emptySet())
        }
        val ledger = ActivityJournal(shareEpoch = 5, clearing = true)
        val fresh = SharedGoals.read(scope, JSONObject(goals), null)
        assertEquals(ledger, ledger.observe(fresh))
        assertEquals(ActivityJournal(), ledger.observe(fresh.copy(epoch = 6)))
    }

    @Test fun `a cold notification opens only a matching pending proposal after the first goals snapshot`() {
        val snapshot = SharedGoals.read(scope, JSONObject(goals), null)
        val goal = snapshot.goals.single()
        val cold = ActivityJournal().view(scope, device)
        assertFalse(cold.goalsAvailable)
        assertNull(cold.pendingProposal(goal.route))
        val ready = ActivityJournal().view(scope, device, goals = snapshot)
        assertTrue(ready.goalsAvailable)
        assertEquals(goal, ready.pendingProposal(goal.route))
        assertNull(ready.copy(scope = "another").pendingProposal(goal.route))
        assertNull(ready.copy(goalsEpoch = goal.epoch + 1).pendingProposal(goal.route))
        assertNull(ready.copy(goals = listOf(goal.copy(seq = goal.seq + 1))).pendingProposal(goal.route))
        assertNull(ready.copy(goals = listOf(goal.copy(decision = "reject"))).pendingProposal(goal.route))
    }

    @Test fun `notification route and decision are for the exact reviewed proposal`() {
        val reviewed = SharedGoals.read(scope, JSONObject(goals), null).goals.single()
        assertNotEquals(reviewed.route, reviewed.copy(scope = "another").route)
        assertNotEquals(reviewed.route, reviewed.copy(epoch = 6).route)
        assertNotEquals(reviewed.route, reviewed.copy(seq = 14).route)
        assertNotEquals(reviewed.route, reviewed.copy(proposal = reviewed.proposal!!.copy(id = "p2")).route)
        assertEquals("reject", reviewed.decisionBody(device, false).getString("decision"))
        assertThrows(IllegalArgumentException::class.java) { reviewed.copy(decision = "reject").decisionBody(device, true) }
        assertThrows(IllegalArgumentException::class.java) { reviewed.decisionBody("server-a", true) }
    }

    @Test fun `goal updates and empty withdrawals use the observed channel cursor not a plan sequence`() {
        MockWebServer().use { server ->
            server.start()
            val api = ActivityApi(RelaySyncApi(server.url("/").toString().trimEnd('/'), "test", "test"), device, scope, "account")
            val initial = SharedGoals.read(scope, JSONObject(goals), null)
            val local = mapOf("my-goal" to GoalSummary("Read", "active", emptyList()))
            server.enqueue(MockResponse().setResponseCode(409).setBody("""{"error":"sync_reset"}"""))
            assertEquals(409, assertThrows(SyncException::class.java) { api.publishGoals(initial, local) }.status)
            val update = server.takeRequest()
            assertEquals("PUT", update.method)
            assertEquals("/v1/sync/goals", update.path)
            val previous = JSONObject(update.body.readUtf8())
            assertEquals(22, previous.getInt("cursor"))
            assertEquals(1, previous.getJSONArray("goals").length())
            server.enqueue(MockResponse().setBody(JSONObject(goals).put("cursor", 30).toString()))
            val newer = api.goals(initial)
            assertEquals("/v1/sync/goals?since=22", server.takeRequest().path)
            server.enqueue(MockResponse().setBody("""{"cursor":31,"changed":true}"""))
            api.publishGoals(newer, emptyMap())
            val withdrawal = JSONObject(server.takeRequest().body.readUtf8())
            assertEquals(30, withdrawal.getInt("cursor"))
            assertEquals(5, withdrawal.getInt("epoch"))
            assertEquals(0, withdrawal.getJSONArray("goals").length())
            assertEquals(3, server.requestCount)
        }
    }

    @Test fun `never apply an account mismatch even for an unchanged response or a toggle`() {
        MockWebServer().use { server ->
            server.start()
            val api = ActivityApi(RelaySyncApi(server.url("/").toString().trimEnd('/'), "test", "test"), device, scope, "account")
            val stale = """{"account_id":"other","enabled":true,"epoch":7,"cursor":15,"unchanged":true,"entries":[]}"""
            server.enqueue(MockResponse().setBody(stale))
            server.enqueue(MockResponse().setBody(stale.replace("true", "false")))
            server.enqueue(MockResponse().setBody(JSONObject(goals).put("account_id", "other").toString()))
            assertThrows(IllegalArgumentException::class.java) { api.feed(feed) }
            assertThrows(IllegalArgumentException::class.java) { api.switchFeed(false, feed.epoch) }
            assertThrows(IllegalArgumentException::class.java) { api.goals(null) }
            assertEquals("/v1/sync/feed?since=15", server.takeRequest().path)
            assertEquals("PUT", server.takeRequest().method)
        }
    }

    @Test fun `old relay stays local and stale decisions are not retried`() {
        MockWebServer().use { server ->
            server.start()
            val api = ActivityApi(RelaySyncApi(server.url("/").toString().trimEnd('/'), "test", "test"), device, scope, "account")
            server.enqueue(MockResponse().setResponseCode(404))
            assertEquals(404, assertThrows(SyncException::class.java) { api.feed(null) }.status)
            assertEquals("/v1/sync/feed", server.takeRequest().path)
            server.enqueue(MockResponse().setBody(goals))
            val snapshot = api.goals(null)
            assertEquals("/v1/sync/goals", server.takeRequest().path)
            val goal = snapshot.goals.single()
            server.enqueue(MockResponse().setResponseCode(409).setBody("""{"error":"stale_proposal"}"""))
            assertEquals(409, assertThrows(SyncException::class.java) { api.decide(goal, true) }.status)
            val action = server.takeRequest()
            assertEquals("/v1/sync/goals/decision", action.path)
            assertEquals("POST", action.method)
            assertEquals(device, action.getHeader("X-NanoMuse-Device"))
            val row = JSONObject(action.body.readUtf8())
            assertEquals("server-a", row.getString("owner"))
            assertEquals("p1", row.getString("proposal_id"))
            assertEquals("accept", row.getString("decision"))
            assertEquals(5, row.getInt("epoch"))
            assertEquals(13, row.getInt("seq"))
            assertThrows(IllegalArgumentException::class.java) { api.decide(goal.copy(scope = "other"), true) }
            assertEquals(3, server.requestCount)
        }
    }
}
