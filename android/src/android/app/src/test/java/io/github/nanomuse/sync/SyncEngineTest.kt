package io.github.nanomuse.sync

import android.content.SharedPreferences
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.mockito.Mockito

/** Contract C7's client rules, against the fake relay: ids, adoption, merge, tombstones, cursor, the switch. */
class SyncEngineTest {
    private val uuid = Regex("^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")

    /** A phone; the C7/C8 tests below were written with side chats on, C9's own tests set it per case. */
    private class Phone(val relay: FakeRelay, val device: String, account: String = "acct-1", sideChats: Boolean = true) {
        val store = MemorySyncStore()
        val chats = MemoryChats()
        var clock = 1_700_000_000_000L
        var sideChats = sideChats
        val engine = SyncEngine(store, chats, relay, device, account, now = { clock }, sideChats = { this.sideChats })
    }

    private fun phone(relay: FakeRelay, device: String, account: String = "acct-1", sideChats: Boolean = true) = Phone(relay, device, account, sideChats)

    @Test fun `media sync corrects stale image labels in both directions without renaming the file`() = runTest {
        val data = java.io.File("src/main/res/drawable-nodpi/nm_avatar_idle.webp").readBytes()
        val relay = FakeRelay()
        val api = object : SyncApi by relay {
            override fun uploadBlob(sha256: String, mime: String, bytes: ByteArray): Boolean {
                assertEquals("image/webp", mime)
                assertTrue(data.contentEquals(bytes))
                return true
            }
            override fun downloadBlob(sha256: String) = data to "image/png"
        }
        val source = MemoryChats().apply {
            addSession("chat")
            main = "chat"
            userWithPicture("chat", "picture", "photo.png")
        }
        val sender = object : LocalChats by source {
            override suspend fun readMedia(sessionId: String?, localPath: String) = data to "image/png"
        }
        SyncEngine(MemorySyncStore(), sender, api, "phone", "acct").push()
        val message = relay.msgs.values.single()
        val sent = message.attachments.single()
        assertEquals("photo.png", sent.name)
        assertEquals("image/webp", sent.mime)
        assertNotNull(sent.sha256)

        // Simulate a sender that didn't yet correct the declared type.
        relay.seedMessage("phone", message.cid, message.mid, "user", "picture", 2, listOf(sent.copy(mime = "image/png")))
        var savedMime: String? = null
        val receiver = object : LocalChats by MemoryChats() {
            override suspend fun saveMedia(sessionId: String, name: String, mime: String, bytes: ByteArray): SyncedMedia? {
                savedMime = mime
                return null
            }
        }
        SyncEngine(MemorySyncStore(), receiver, api, "second", "acct").pull()
        assertEquals("image/webp", savedMime)
    }

    @Test fun `first push mints a cid per chat and a mid per message, main as main`() = runTest {
        val relay = FakeRelay()
        val p = phone(relay, "phone-a")
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.addSession("side", "Trip")
        p.chats.user("main", "hi"); p.chats.assistant("main", "hello")
        p.chats.user("side", "plan a trip"); p.chats.assistant("side", "where to?")

        val accepted = p.engine.push()

        assertEquals(6, accepted)
        val mainMap = p.store.convs.getValue("main")
        val sideMap = p.store.convs.getValue("side")
        assertEquals("main", mainMap.kind)
        assertEquals("side", sideMap.kind)
        assertTrue(uuid.matches(mainMap.cid))
        assertTrue(uuid.matches(sideMap.cid))
        assertTrue(mainMap.pushed && sideMap.pushed)
        assertEquals("Trip", sideMap.pushedTitle)
        assertEquals(4, p.store.msgs.size)
        assertTrue(p.store.msgs.values.all { it.pushed && uuid.matches(it.mid) })
        assertEquals(setOf("main", "side"), relay.convs.values.map { it.kind }.toSet())
        assertEquals(4, relay.msgs.size)
        // the cursor advanced through the pull that comes before a first push
        assertNotNull(p.engine.cursor())
        // nothing new: nothing sent
        val before = relay.pushes
        assertEquals(0, p.engine.push())
        assertEquals(before, relay.pushes)
    }

    @Test fun `the same mids go out again only when they were never accepted`() = runTest {
        val relay = FakeRelay()
        val p = phone(relay, "phone-a")
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.user("main", "one")
        p.engine.pull() // the first pull is behind us; the POST itself is what fails
        relay.failWith = SyncException(0, "unreachable", "offline")
        val failed = runCatching { p.engine.push() }.exceptionOrNull()
        assertTrue(failed is SyncException)
        relay.failWith = null
        val minted = p.store.msgs.values.single().mid
        assertEquals(2, p.engine.push())
        assertEquals(minted, relay.msgs.keys.single())
    }

    @Test fun `main chat adoption on the first pull`() = runTest {
        val relay = FakeRelay(mapOf("desk-1" to "Mac"))
        relay.seed("desk-1", "cid-main", "main", null, 1_700_000_000)
        relay.seedMessage("desk-1", "cid-main", "mid-1", "user", "from the mac", 1_700_000_001)
        relay.seedMessage("desk-1", "cid-main", "mid-2", "assistant", "the mac answers", 1_700_000_002)
        val p = phone(relay, "phone-a")
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.user("main", "from the phone", at = 1_700_000_010_000)

        p.engine.push() // pulls first

        val map = p.store.convs.getValue("main")
        assertEquals("cid-main", map.cid)
        assertEquals("main", map.kind)
        // the mac's two lines are in the phone's main chat, in time order, before the phone's own
        val texts = p.chats.messages("main").map { Transcript.items(listOf(it)).firstOrNull()?.text }
        assertEquals(listOf("from the mac", "the mac answers", "from the phone"), texts)
        // and the phone's line went up under the adopted cid
        assertEquals(setOf("cid-main"), relay.msgs.values.map { it.cid }.toSet())
        assertEquals(3, relay.msgs.size)
        // the mac's two rows carry its name; the phone's own row carries nothing
        val rows = p.chats.messages("main")
        assertEquals(mapOf(rows[0].id to "Mac", rows[1].id to "Mac"), p.engine.captions())
    }

    @Test fun `no main chat yet - the remote one becomes it`() = runTest {
        val relay = FakeRelay(mapOf("desk-1" to "Mac"))
        relay.seed("desk-1", "cid-main", "main", "Main", 1_700_000_000)
        relay.seedMessage("desk-1", "cid-main", "mid-1", "user", "hello", 1_700_000_001)
        val p = phone(relay, "phone-a")

        p.engine.pull()

        val main = p.chats.mainSessionId()
        assertNotNull(main)
        assertEquals("cid-main", p.store.convs.getValue(main!!).cid)
        assertEquals(1, p.chats.messages(main).size)
    }

    @Test fun `two devices race for main - the loser re-posts under cid_main`() = runTest {
        val relay = FakeRelay()
        val a = phone(relay, "phone-a")
        a.chats.addSession("main", "Shared"); a.chats.main = "main"
        a.chats.user("main", "a says")
        a.engine.push()
        val cidA = a.store.convs.getValue("main").cid

        // b pulled while the relay was still empty, then a pushed; b now pushes its own main
        val b = phone(relay, "phone-b")
        b.chats.addSession("main", "Local"); b.chats.main = "main"
        b.store.meta[SyncStore.ACCOUNT] = "acct-1"
        b.store.meta[SyncStore.CURSOR] = "0"
        b.store.meta[SyncStore.CURSOR_SCOPE] = SyncApi.SCOPE_ALL
        b.chats.user("main", "b says")
        val posts = relay.pushes
        b.engine.push()

        assertEquals(posts + 2, relay.pushes)
        assertEquals("Shared", relay.convs.getValue(cidA).title)
        assertEquals(cidA, b.store.convs.getValue("main").cid)
        assertEquals(1, relay.convs.values.count { it.kind == "main" })
        assertEquals(setOf("a says", "b says"), relay.msgs.values.filter { it.cid == cidA }.map { it.text }.toSet())
        assertTrue(b.store.msgs.values.all { it.pushed })
    }

    @Test fun `a side chat from another device appears as a normal chat, its rows captioned, and can be continued`() = runTest {
        val relay = FakeRelay(mapOf("pixel" to "Pixel 8"))
        relay.seed("pixel", "cid-s", "side", "Groceries", 1_700_000_000)
        relay.seedMessage("pixel", "cid-s", "mid-1", "user", "milk, eggs", 1_700_000_001, listOf(Attachment("list.pdf", "application/pdf", 12)))
        relay.seedMessage("pixel", "cid-s", "mid-2", "assistant", "noted", 1_700_000_002)
        val p = phone(relay, "phone-a")

        val r = p.engine.pull()

        assertEquals(3, r.applied)
        val local = p.chats.sessions.values.single()
        assertEquals("Groceries", local.title)
        val rows = p.chats.messages(local.id)
        assertEquals(2, rows.size)
        assertTrue(rows[0].partsJson.contains("[Attachment list.pdf]"))
        // per message, not per chat: each pulled row says where it was written
        assertEquals(rows.associate { it.id to "Pixel 8" }, p.engine.captions())
        // the person goes on here: the new turn syncs back under the same cid
        p.chats.user(local.id, "and bread"); p.chats.assistant(local.id, "added")
        p.engine.push()
        assertEquals(4, relay.msgs.values.count { it.cid == "cid-s" })
        assertEquals(2, p.engine.captions().size) // this phone's own two rows carry no caption
        // the second pull brings nothing new: known mids are left alone
        assertEquals(0, p.engine.pull().applied)
        assertEquals(4, p.chats.messages(local.id).size)
    }

    @Test fun `tombstones - a deleted message and a deleted chat go away locally`() = runTest {
        val relay = FakeRelay(mapOf("pixel" to "Pixel 8"))
        relay.seed("pixel", "cid-s", "side", "Groceries", 1_700_000_000)
        relay.seedMessage("pixel", "cid-s", "mid-1", "user", "milk", 1_700_000_001)
        relay.seedMessage("pixel", "cid-s", "mid-2", "assistant", "noted", 1_700_000_002)
        val p = phone(relay, "phone-a")
        p.engine.pull()
        val local = p.chats.sessions.keys.single()

        relay.msgs.getValue("mid-2").apply { deleted = true; seq = ++relay.seq }
        p.engine.pull()
        assertEquals(1, p.chats.messages(local).size)

        relay.deleteConversation("cid-s")
        p.engine.pull()
        assertTrue(p.chats.sessions.isEmpty())
        assertTrue(p.store.convs.isEmpty())
        assertTrue(p.store.msgs.isEmpty())
    }

    @Test fun `an edit here is a new mid plus a tombstone, a deleted chat a tombstone plus DELETE`() = runTest {
        val relay = FakeRelay()
        val p = phone(relay, "phone-a")
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.addSession("side", "Old")
        val q = p.chats.user("side", "qustion")
        p.chats.assistant("side", "answer")
        p.engine.push()
        val oldMid = p.store.msgs.getValue(q).mid

        // edited: the row is cut and written again
        p.chats.removeRow(q)
        p.chats.user("side", "question", at = 1_700_000_000_500)
        p.engine.push()
        assertTrue(relay.msgs.getValue(oldMid).deleted)
        assertEquals(1, relay.msgs.values.count { !it.deleted && it.role == "user" && it.text == "question" })
        assertNull(p.store.msgs[q])

        // renamed
        p.chats.sessions.getValue("side").title = "New"
        p.engine.push()
        assertEquals("New", relay.convs.values.first { it.kind == "side" }.title)

        // deleted
        val cid = p.store.convs.getValue("side").cid
        p.chats.deleteSession("side")
        p.engine.push()
        assertTrue(relay.convs.getValue(cid).deleted)
        assertEquals(listOf(cid), relay.deletes)
        assertNull(p.store.convs["side"])
        assertTrue(p.store.msgs.values.none { it.sessionId == "side" })
    }

    @Test fun `a rename on another device lands here`() = runTest {
        val relay = FakeRelay()
        val p = phone(relay, "phone-a")
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.addSession("side", "Old")
        p.chats.user("side", "x")
        p.engine.push()
        val cid = p.store.convs.getValue("side").cid
        relay.convs.getValue(cid).apply { title = "Renamed elsewhere"; seq = ++relay.seq }

        val r = p.engine.pull()

        assertEquals("Renamed elsewhere", p.chats.sessions.getValue("side").title)
        assertTrue("side" in r.touchedSessions)
        // and it is not pushed back as a change of ours
        assertEquals(0, p.engine.push())
    }

    @Test fun `cursor is kept and pages are followed`() = runTest {
        val relay = FakeRelay(mapOf("pixel" to "Pixel 8"))
        relay.seed("pixel", "cid-s", "side", "Long", 1_700_000_000)
        repeat(1200) { relay.seedMessage("pixel", "cid-s", "mid-$it", if (it % 2 == 0) "user" else "assistant", "line $it", 1_700_000_001L + it) }
        val p = phone(relay, "phone-a")

        // the first pull after sign-in is the tail (C9): the chat and its newest 300 rows, in one page
        val r = p.engine.pull()

        assertEquals(1 + SyncEngine.TAIL, r.applied)
        assertEquals(1200 - SyncEngine.TAIL, r.skipped)
        assertEquals(relay.seq, r.cursor)
        assertEquals(relay.seq.toString(), p.store.meta[SyncStore.CURSOR])
        // later changes only, in pages of 500 followed to the end
        repeat(1200) { relay.seedMessage("pixel", "cid-s", "mid-new-$it", "user", "more $it", 1_700_002_000L + it) }
        val r2 = p.engine.pull()
        assertEquals(1200, r2.applied)
        assertEquals(0, r2.skipped)
        assertEquals(relay.seq, r2.cursor)
        assertEquals(1500, p.chats.messages(p.store.conversationByCid("cid-s")!!.sessionId).size)
    }

    @Test fun `a push of many messages goes in batches of 200`() = runTest {
        val relay = FakeRelay()
        val p = phone(relay, "phone-a")
        p.chats.addSession("main"); p.chats.main = "main"
        repeat(250) { p.chats.user("main", "q$it"); p.chats.assistant("main", "a$it") }
        p.engine.push()
        assertEquals(listOf(200, 200, 100), relay.pushedBatches)
        assertEquals(500, relay.msgs.size)
    }

    @Test fun `side chat backfill batches parents before sending their messages`() = runTest {
        val relay = FakeRelay()
        val p = phone(relay, "phone-a", sideChats = false)
        p.chats.addSession("main"); p.chats.main = "main"
        repeat(401) {
            p.chats.addSession("side-$it")
            p.chats.user("side-$it", "question-$it")
        }
        p.engine.push()
        assertEquals(1, relay.convs.size)
        assertTrue(relay.msgs.isEmpty())

        p.sideChats = true
        p.engine.sideChatsTurnedOn()
        p.engine.push()
        assertEquals(402, relay.convs.size)
        assertEquals(401, relay.msgs.size)
        assertEquals((0..400).map { "question-$it" }, relay.msgs.values.map { it.text })
        assertEquals(0, p.engine.push())
    }

    @Test fun `side chats default on only for a device without a saved choice`() {
        var saved: Boolean? = null
        val prefs = Mockito.mock(SharedPreferences::class.java) { call ->
            if (call.method.name == "getBoolean") {
                assertEquals("side_chats", call.getArgument<String>(0))
                saved ?: call.getArgument<Boolean>(1)
            } else Mockito.RETURNS_DEFAULTS.answer(call)
        }
        assertTrue(ConversationSync.readSideChats(prefs))
        saved = false
        assertFalse(ConversationSync.readSideChats(prefs))
        saved = true
        assertTrue(ConversationSync.readSideChats(prefs))
    }

    @Test fun `default side sync adopts old unscoped cursor before a local push just once`() = runTest {
        val relay = FakeRelay()
        relay.seed("desktop", "side", "side", "Trip", 100)
        relay.seedMessage("desktop", "side", "mid", "user", "tickets", 101)
        val p = phone(relay, "phone-a", sideChats = false)
        p.engine.pull()
        p.store.putMeta(SyncStore.CURSOR_SCOPE, null)
        p.chats.addSession("local")
        p.chats.user("local", "plan")
        val upgraded = SyncEngine(p.store, p.chats, relay, "phone-a", "acct-1")
        upgraded.push()
        assertEquals(Triple(0L, SyncApi.SCOPE_ALL, SyncEngine.TAIL), relay.changeCalls.last())
        assertEquals(1, p.chats.messages(p.store.conversationByCid("side")!!.sessionId).size)
        assertEquals(setOf("tickets", "plan"), relay.msgs.values.map { it.text }.toSet())
        assertEquals(0, upgraded.push())
        assertEquals(1, relay.changeCalls.count { it.second == SyncApi.SCOPE_ALL && it.third > 0 })
    }

    @Test fun `a side chat opt-in survives a restart before the first all-scope pull`() = runTest {
        val relay = FakeRelay()
        relay.seed("desktop", "side", "side", "Trip", 100)
        relay.seedMessage("desktop", "side", "mid", "user", "tickets", 101)
        val p = phone(relay, "phone-a", sideChats = false)
        p.engine.pull()
        assertEquals(relay.seq, p.engine.cursor())
        assertTrue(p.chats.sessions.isEmpty())

        val restarted = SyncEngine(p.store, p.chats, relay, "phone-a", "acct-1", sideChats = { true })
        restarted.pull()
        assertEquals(Triple(0L, SyncApi.SCOPE_ALL, SyncEngine.TAIL), relay.changeCalls.last())
        assertEquals(1, p.chats.messages(p.store.conversationByCid("side")!!.sessionId).size)
        assertEquals(0, restarted.pull().applied)
        assertEquals(Triple(relay.seq, SyncApi.SCOPE_ALL, 0), relay.changeCalls.last())
    }

    @Test fun `fresh all-scope tail fills an empty home without skipping concurrent side changes`() = runTest {
        val relay = FakeRelay()
        relay.seed("desktop", "home", "main", null, 100)
        relay.seedMessage("desktop", "home", "question", "user", "home question", 101)
        relay.seed("desktop", "side", "side", "Busy", 102)
        repeat(SyncEngine.TAIL) { relay.seedMessage("desktop", "side", "m-$it", "user", "row-$it", 103L + it) }
        val original = relay.seq
        val api = object : SyncApi by relay {
            override fun changes(since: Long, limit: Int, scope: String, tail: Int): Changes {
                if (scope == SyncApi.SCOPE_MAIN) relay.seedMessage("desktop", "side", "late", "user", "late", 500)
                return relay.changes(since, limit, scope, tail)
            }
        }
        val p = phone(relay, "phone-a")
        val sync = SyncEngine(p.store, p.chats, api, "phone-a", "acct-1", sideChats = { true })
        val first = sync.pull()
        assertEquals(original, first.cursor)
        assertEquals(listOf("home question"), Transcript.items(p.chats.messages(p.chats.main!!)).map { it.text })
        assertEquals(1, sync.pull().applied)
        assertEquals(SyncEngine.TAIL + 1, p.chats.messages(p.store.conversationByCid("side")!!.sessionId).size)
        assertEquals(1, relay.changeCalls.count { it.second == SyncApi.SCOPE_MAIN })
    }

    @Test fun `a busy side chat cannot hide an outstanding main turn or deletion on opt-in`() = runTest {
        val relay = FakeRelay()
        relay.seed("desktop", "home", "main", null, 100)
        relay.seedMessage("desktop", "home", "old", "user", "delete", 101)
        relay.seed("desktop", "side", "side", "Trip", 102)
        val p = phone(relay, "phone-a", sideChats = false)
        p.engine.pull()
        val before = relay.seq
        relay.seedMessage("desktop", "home", "old", "user", "", 103).deleted = true
        relay.seedMessage("desktop", "home", "new", "user", "keep", 104)
        repeat(SyncEngine.TAIL + 1) { relay.seedMessage("desktop", "side", "m-$it", "user", "row-$it", 105L + it) }
        p.sideChats = true
        p.engine.sideChatsTurnedOn()
        p.engine.pull()
        assertEquals(Triple(before, SyncApi.SCOPE_ALL, 0), relay.changeCalls.last())
        assertEquals(listOf("keep"), Transcript.items(p.chats.messages(p.chats.main!!)).map { it.text })
        assertEquals(SyncEngine.TAIL + 1, p.chats.messages(p.store.conversationByCid("side")!!.sessionId).size)
        assertEquals(0, p.engine.pull().applied)
    }

    @Test fun `a tombstone cannot delete another account's row with the same mid`() = runTest {
        val relay = FakeRelay()
        relay.seed("desktop", "home", "main", null, 100)
        relay.seedMessage("desktop", "home", "mid", "user", "first", 101)
        val p = phone(relay, "phone-a")
        p.engine.pull()
        val home = p.chats.main!!
        val other = FakeRelay()
        other.seed("desktop", "home", "main", null, 200)
        other.seedMessage("desktop", "home", "mid", "user", "", 201).deleted = true
        SyncEngine(p.store, p.chats, other, "phone-a", "acct-2").pull()
        assertEquals(1, p.chats.messages(home).size)
        assertEquals(home, p.store.messageByMid("mid")?.sessionId)
    }

    @Test fun `another account starts with its own cursor and none of the first account's chats`() = runTest {
        val relay = FakeRelay()
        val p = phone(relay, "phone-a", account = "acct-1")
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.user("main", "hi")
        p.engine.push()
        val relay2 = FakeRelay()
        val q = SyncEngine(p.store, p.chats, relay2, "phone-a", "acct-2", sideChats = { true })
        q.push()
        assertEquals("acct-2", p.store.meta[SyncStore.ACCOUNT])
        // C10: the first account's chat is not pushed into the second; its mapping is kept for its return
        assertEquals(0, relay2.msgs.size)
        assertEquals("acct-1", p.store.convs.getValue("main").owner)
        assertNull(p.chats.main) // the home belongs to acct-1; acct-2 starts on a draft
    }

    @Test fun `sync_off is a 409 the caller sees, the switch on re-pushes everything`() = runTest {
        val relay = FakeRelay()
        val p = phone(relay, "phone-a")
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.user("main", "hi")
        p.engine.push()
        p.engine.setEnabled(false)
        assertTrue(relay.convs.isEmpty() && relay.msgs.isEmpty())
        val e = runCatching { p.engine.pull() }.exceptionOrNull() as? SyncException
        assertEquals(409, e?.status)
        assertEquals("sync_off", e?.code)

        p.engine.setEnabled(true)
        assertNull(p.engine.cursor())
        assertEquals(2, p.engine.push())
        assertEquals(1, relay.msgs.size)
        assertEquals(1, relay.convs.size)
    }

    @Test fun `delete synced conversations wipes the relay and keeps the chats here`() = runTest {
        val relay = FakeRelay()
        val p = phone(relay, "phone-a")
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.user("main", "hi")
        p.engine.push()
        p.engine.wipe()
        assertEquals(1, relay.wipes)
        assertTrue(relay.msgs.isEmpty())
        assertEquals(1, p.chats.messages("main").size)
        assertFalse(p.store.convs.isEmpty())
    }

    private suspend fun offlinePhoneWithReplacedMain(relay: FakeRelay): Phone {
        val a = phone(relay, "phone-a")
        a.chats.addSession("home", "Old title"); a.chats.main = "home"
        a.chats.userWithPicture("home", "old question", "old.png")
        a.chats.assistant("home", "old reply")
        a.chats.addSession("side")
        a.chats.user("side", "old side message")
        a.engine.push()
        a.engine.pull()

        val b = phone(relay, "phone-b")
        b.engine.pull()
        b.engine.wipe()
        assertTrue(relay.msgs.isEmpty())
        val c = phone(relay, "phone-c")
        c.chats.addSession("new", "Current title"); c.chats.main = "new"
        c.chats.user("new", "new question", at = c.clock + 20_000)
        c.chats.assistant("new", "new reply", at = c.clock + 21_000)
        c.engine.push()
        assertFalse(a.store.convs.getValue("home").cid == relay.convs.keys.single())
        return a
    }

    @Test fun `reconnecting to a replacement main keeps acknowledged history local without posting`() = runTest {
        val relay = FakeRelay()
        val a = offlinePhoneWithReplacedMain(relay)
        val oldRows = a.store.msgs.toMap()
        val posts = relay.pushes
        a.engine.pull()
        a.engine.push()
        assertEquals(posts, relay.pushes)
        assertEquals(relay.convs.keys.single(), a.store.convs.getValue("home").cid)
        assertEquals(listOf("new question", "new reply"), relay.msgs.values.map { it.text })
        assertEquals(4, a.chats.messages("home").size)
        assertEquals(1, a.chats.messages("side").size)
        for ((id, row) in oldRows) assertEquals(row, a.store.msgs[id])
    }

    @Test fun `only unacknowledged messages follow a new main on pull or unknown_cid`() = runTest {
        for (pullFirst in listOf(true, false)) {
            val relay = FakeRelay()
            val a = offlinePhoneWithReplacedMain(relay)
            val local = a.chats.user("home", "offline", at = a.clock + 30_000)
            relay.failWith = SyncException(0, "unreachable", "offline")
            assertTrue(runCatching { a.engine.push() }.exceptionOrNull() is SyncException)
            relay.failWith = null
            val pending = a.store.msgs.getValue(local)
            assertFalse(pending.pushed)
            val posts = relay.pushes
            if (pullFirst) a.engine.pull()
            a.engine.push()
            a.engine.pull()
            a.engine.push()
            assertEquals(posts + (if (pullFirst) 1 else 2), relay.pushes)
            assertEquals(listOf("new question", "new reply", "offline"), relay.msgs.values.map { it.text })
            assertEquals("Current title", relay.convs.values.single().title)
            assertTrue(relay.msgs.values.all { it.attachments.isEmpty() })
            assertEquals(relay.convs.keys.single(), relay.msgs.getValue(pending.mid).cid)
            assertEquals(pending.copy(pushed = true), a.store.msgs[local])
        }
    }

    @Test fun `after a wipe only pending main and side rows restore their missing parents`() = runTest {
        val relay = FakeRelay()
        val a = phone(relay, "phone-a")
        a.chats.main = "home"
        for (id in listOf("home", "side")) {
            a.chats.addSession(id, "Old $id title")
            a.chats.userWithPicture(id, "old $id", "$id.png")
        }
        a.engine.push()
        a.engine.pull()
        assertTrue(relay.msgs.values.all { it.attachments.isNotEmpty() })
        phone(relay, "phone-b").engine.wipe()
        val posts = relay.pushes
        a.chats.user("home", "new main")
        a.chats.user("side", "new side")
        a.engine.push()
        a.engine.pull()
        a.engine.push()
        assertEquals(posts + 2, relay.pushes)
        assertEquals(setOf("new main", "new side"), relay.msgs.values.map { it.text }.toSet())
        assertEquals(setOf("main", "side"), relay.convs.values.map { it.kind }.toSet())
        assertTrue(relay.msgs.values.all { it.attachments.isEmpty() })
        assertTrue(relay.convs.values.all { it.title == null })
        for (id in listOf("home", "side")) {
            assertEquals("Old $id title", a.chats.sessions.getValue(id).title)
            assertEquals("Old $id title", a.store.convs.getValue(id).pushedTitle)
        }
        a.chats.renameSession("side", "New name", a.chats.next())
        a.engine.push()
        assertEquals("New name", relay.convs.values.single { it.kind == "side" }.title)
        assertNull(relay.convs.values.single { it.kind == "main" }.title)
    }

    @Test fun `a deleted main waits for a local message then uses a fresh id without the old name or opening`() = runTest {
        val relay = FakeRelay()
        val a = phone(relay, "phone-a")
        a.chats.main = "home"
        a.chats.addSession("home", "Old name")
        a.chats.preludes["home"] = listOf(TranscriptItem("intro", "assistant", "Welcome", emptyList(), a.clock))
        a.chats.user("home", "hello")
        a.engine.push()
        a.engine.pull()
        val old = a.store.convs.getValue("home").cid
        relay.deleteConversation(old)
        a.engine.pull()
        val posts = relay.pushes
        a.engine.push()
        assertEquals(posts, relay.pushes)
        assertTrue(a.chats.messages("home").isEmpty())
        assertTrue(relay.convs.values.all { it.deleted })
        assertTrue(relay.msgs.values.all { it.deleted })
        val restarted = SyncEngine(a.store, a.chats, relay, a.device, "acct-1")
        restarted.push()
        assertEquals(posts, relay.pushes)
        a.chats.user("home", "after deletion")
        restarted.push()
        restarted.pull()
        restarted.push()
        assertEquals(posts + 1, relay.pushes)
        val home = relay.convs.values.single { !it.deleted }
        assertFalse(old == home.cid)
        assertNull(home.title)
        assertEquals(home.cid, a.store.convs.getValue("home").cid)
        val new = relay.msgs.values.single { !it.deleted }
        assertEquals("after deletion", new.text)
        assertEquals(home.cid, new.cid)
    }

    @Test fun `a second unknown_cid stays pending with the same id instead of looping or losing it`() = runTest {
        val relay = FakeRelay()
        val a = phone(relay, "phone-a")
        a.chats.addSession("home"); a.chats.main = "home"
        a.chats.user("home", "old")
        a.engine.push()
        relay.wipe()
        val row = a.chats.user("home", "pending")
        val attempts = mutableListOf<String>()
        val blocked = object : SyncApi by relay {
            override fun push(device: String, conversations: List<OutConversation>, messages: List<OutMessage>): PushResult {
                val message = messages.single()
                attempts += message.mid
                return PushResult(relay.seq, 0, listOf(Rejection(message.mid, null, "unknown_cid", null)))
            }
        }
        SyncEngine(a.store, a.chats, blocked, a.device, "acct-1").push()
        val unsent = a.store.msgs.getValue(row)
        assertFalse(unsent.pushed)
        assertEquals(listOf(unsent.mid, unsent.mid), attempts)
        a.engine.push()
        assertEquals(unsent.mid, relay.msgs.keys.single())
        assertTrue(a.store.msgs.getValue(row).pushed)
    }

    // ── contract C8 ───────────────────────────────────────────────────────

    @Test fun `C8 backfill - the whole history goes out oldest first, the first conversation's opening and naming fence included`() = runTest {
        val relay = FakeRelay()
        val p = phone(relay, "phone-a")
        // the first conversation, weeks ago: the scripted opening is virtual, the rows are real
        p.chats.addSession("first", createdAt = 1_690_000_000_000L); p.chats.main = "first"
        p.chats.preludes["first"] = listOf(TranscriptItem("nm-intro:first", "assistant", "Hello. What should I call you?", emptyList(), 1_689_999_999_000L))
        p.chats.user("first", "Call me Bob", at = 1_690_000_001_000L)
        val fence = "Bob it is. What would you like to call me?\n\n```nanomuse-naming\n{\"user_address\": \"Bob\", \"suggest\": [\"Pip\", \"Wren\"]}\n```"
        p.chats.assistant("first", fence, at = 1_690_000_002_000L)
        p.chats.user("first", "Pip", at = 1_690_000_003_000L)
        p.chats.assistant("first", "Pip, then.\n\n```nanomuse-naming\n{\"agent_name\": \"Pip\"}\n```", at = 1_690_000_004_000L)
        // a side chat in between, and more in the main chat later
        p.chats.addSession("trip", "Trip", createdAt = 1_690_000_100_000L)
        p.chats.user("trip", "plan a trip", at = 1_690_000_100_000L); p.chats.assistant("trip", "where to?", at = 1_690_000_101_000L)
        p.chats.user("first", "later question", at = 1_690_000_200_000L); p.chats.assistant("first", "later answer", at = 1_690_000_201_000L)

        // sign-in: the pull first (nothing), then everything
        p.engine.push()

        val sent = relay.msgs.values.sortedBy { it.seq }
        assertEquals(
            listOf("Hello. What should I call you?", "Call me Bob", fence, "Pip", "Pip, then.\n\n```nanomuse-naming\n{\"agent_name\": \"Pip\"}\n```",
                "plan a trip", "where to?", "later question", "later answer"),
            sent.map { it.text },
        )
        assertEquals(sent.map { it.createdAt }, sent.map { it.createdAt }.sorted())
        assertEquals("main", relay.convs.getValue(p.store.convs.getValue("first").cid).kind)
        // the opening is mapped like a row and is not sent twice
        assertEquals(0, p.engine.push())
        assertEquals(9, relay.msgs.size)
    }

    @Test fun `C8 push at send - the person's line goes out while the turn runs, the reply when it ends, nothing twice`() = runTest {
        val relay = FakeRelay()
        val p = phone(relay, "phone-a")
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.user("main", "do the thing")

        p.engine.push() // ConversationSync.sent(): right after the row is written
        assertEquals(listOf("user" to "do the thing"), relay.msgs.values.map { it.role to it.text })

        // the turn runs: tool steps are not the conversation; the lone user row is not sent again
        p.chats.assistantTool("main", "On it."); p.chats.toolResult("main")
        assertEquals(0, p.engine.push())
        assertEquals(1, relay.msgs.size)

        // the turn ends: the final text goes, under a mid of its own
        p.chats.assistant("main", "Done.")
        p.engine.push()
        assertEquals(listOf("user" to "do the thing", "assistant" to "Done."), relay.msgs.values.sortedBy { it.seq }.map { it.role to it.text })
        assertEquals(2, relay.msgs.keys.toSet().size)
    }

    @Test fun `C8 main merge - the local main shows the union with the relay's rows in time order, by mid once`() = runTest {
        val relay = FakeRelay(mapOf("desk-1" to "Mac"))
        relay.seed("desk-1", "cid-main", "main", null, 1_700_000_000)
        relay.seedMessage("desk-1", "cid-main", "mid-0", "user", "mac 0", 1_700_000_000)
        relay.seedMessage("desk-1", "cid-main", "mid-2", "assistant", "mac 2", 1_700_000_002)
        relay.seedMessage("desk-1", "cid-main", "mid-4", "user", "mac 4", 1_700_000_004)
        val p = phone(relay, "phone-a")
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.user("main", "phone 1", at = 1_700_000_001_000)
        p.chats.assistant("main", "phone 3", at = 1_700_000_003_000)

        p.engine.push() // pull, adopt, merge, then ours go up

        val texts = p.chats.messages("main").map { Transcript.items(listOf(it)).first().text }
        assertEquals(listOf("mac 0", "phone 1", "mac 2", "phone 3", "mac 4"), texts)
        // one row per mid, here and there
        assertEquals(5, p.store.msgs.values.map { it.mid }.toSet().size)
        assertEquals(5, relay.msgs.size)
        assertEquals(1, relay.convs.size)
        // the mac's rows between ours are not "steps" of our turns: no tombstone goes out for them
        assertTrue(relay.msgs.values.none { it.deleted })
        // nothing more to say in either direction
        assertEquals(0, p.engine.pull().applied)
        assertEquals(0, p.engine.push())
        assertEquals(5, p.chats.messages("main").size)
    }

    @Test fun `C8 echo - a message this phone pushed comes back and makes no second row`() = runTest {
        val relay = FakeRelay(mapOf("phone-a" to "Pixel 8"))
        val p = phone(relay, "phone-a")
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.user("main", "hi"); p.chats.assistant("main", "hello")
        p.engine.push()
        val cid = p.store.convs.getValue("main").cid

        // the relay lists our rows as changes after the cursor we pushed at (as a real relay does)
        relay.msgs.values.forEach { it.seq = ++relay.seq }
        assertEquals(0, p.engine.pull().applied)
        assertEquals(2, p.chats.messages("main").size)
        assertTrue(p.engine.captions().isEmpty())

        // a row of ours under a mid this phone no longer maps (the mapping was lost): still ours, still skipped
        relay.seedMessage("phone-a", cid, "mid-lost", "user", "hi", 1_700_000_000)
        assertEquals(0, p.engine.pull().applied)
        assertEquals(2, p.chats.messages("main").size)

        // another device's row under the same cid is new, and captioned
        relay.seedMessage("desk-1", cid, "mid-desk", "user", "from the desk", 1_700_000_100)
        assertEquals(1, p.engine.pull().applied)
        assertEquals(3, p.chats.messages("main").size)
    }

    @Test fun `a long text is cut at what the relay keeps`() = runTest {
        val relay = FakeRelay()
        val p = phone(relay, "phone-a")
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.user("main", "x".repeat(40_000))
        p.engine.push()
        assertEquals(SyncEngine.TEXT_MAX, relay.msgs.values.single().text.length)
    }

    // ── contract C9: main first ───────────────────────────────────────────

    @Test fun `C9 scope - with side chats off only the main chat goes out and the pull asks for scope=main`() = runTest {
        val relay = FakeRelay()
        val p = phone(relay, "phone-a", sideChats = false)
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.addSession("side", "Trip")
        p.chats.user("main", "hi"); p.chats.assistant("main", "hello")
        p.chats.user("side", "plan a trip"); p.chats.assistant("side", "where to?")

        assertEquals(3, p.engine.push())

        assertEquals(setOf("main"), relay.convs.values.map { it.kind }.toSet())
        assertEquals(2, relay.msgs.size)
        assertNull(p.store.convs["side"])
        assertTrue(relay.changeCalls.all { it.second == SyncApi.SCOPE_MAIN })
        // the first pull after sign-in asks for the tail; the ones after it do not
        assertEquals(Triple(0L, SyncApi.SCOPE_MAIN, SyncEngine.TAIL), relay.changeCalls.first())
        p.engine.pull()
        assertEquals(0, relay.changeCalls.last().third)
    }

    @Test fun `C9 scope - a side row that arrives while the switch is off makes no chat and no row here`() = runTest {
        val relay = FakeRelay(mapOf("pixel" to "Pixel 8"))
        relay.seed("pixel", "cid-m", "main", null, 1_700_000_000)
        relay.seedMessage("pixel", "cid-m", "mid-m", "user", "main line", 1_700_000_001)
        relay.seed("pixel", "cid-s", "side", "Groceries", 1_700_000_000)
        relay.seedMessage("pixel", "cid-s", "mid-s", "user", "milk", 1_700_000_002)
        val p = phone(relay, "phone-a", sideChats = false)
        p.chats.addSession("main"); p.chats.main = "main"

        // the fake honours scope=main; make it send the side rows anyway, as a relay from before C9 would
        relay.ignoreScope = true
        assertEquals(2, relay.changes(0, 500, SyncApi.SCOPE_MAIN, 0).conversations.size)
        p.engine.pull()

        assertEquals(1, p.chats.sessions.size)
        assertEquals(listOf("main line"), p.chats.messages("main").map { Transcript.items(listOf(it)).first().text })
        assertNull(p.store.conversationByCid("cid-s"))
    }

    @Test fun `C9 tail - the first pull after sign-in gets the newest rows, the rest is reported as skipped, the cursor is the latest`() = runTest {
        val relay = FakeRelay(mapOf("desk-1" to "Mac"))
        relay.seed("desk-1", "cid-main", "main", null, 1_700_000_000)
        for (i in 1..(SyncEngine.TAIL + 50)) relay.seedMessage("desk-1", "cid-main", "mid-$i", if (i % 2 == 1) "user" else "assistant", "line $i", 1_700_000_000L + i)
        val p = phone(relay, "phone-a", sideChats = false)

        val r = p.engine.pull()

        assertEquals(50, r.skipped)
        assertEquals(SyncEngine.TAIL, p.store.msgs.size)
        val main = p.chats.mainSessionId()!!
        val texts = p.chats.messages(main).map { Transcript.items(listOf(it)).first().text }
        assertEquals("line 51", texts.first())
        assertEquals("line ${SyncEngine.TAIL + 50}", texts.last())
        assertEquals(relay.seq, r.cursor)
        // a later pull continues from the cursor: nothing older comes, something newer does
        relay.seedMessage("desk-1", "cid-main", "mid-new", "assistant", "newest", 1_700_000_900)
        val r2 = p.engine.pull()
        assertEquals(1, r2.applied)
        assertEquals(0, r2.skipped)
        assertEquals(SyncEngine.TAIL + 1, p.store.msgs.size)
        // the relay's assistant row is reported, so the "working" line can go
        assertEquals(setOf(main), r2.replied)
    }

    @Test fun `C9 switch - turning side chats on pulls once from zero with scope=all and backfills this phone's side chats`() = runTest {
        val relay = FakeRelay(mapOf("pixel" to "Pixel 8"))
        relay.seed("pixel", "cid-s", "side", "Groceries", 1_700_000_000)
        relay.seedMessage("pixel", "cid-s", "mid-s", "user", "milk", 1_700_000_002)
        val p = phone(relay, "phone-a", sideChats = false)
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.addSession("side", "Trip")
        p.chats.user("main", "hi")
        p.chats.user("side", "plan a trip", at = 1_690_000_000_000L); p.chats.assistant("side", "where to?", at = 1_690_000_001_000L)
        p.engine.push()
        assertFalse(p.chats.sessions.values.any { it.title == "Groceries" }) // the other device's side chat is not here
        assertEquals(1, relay.convs.values.count { it.kind == "main" })
        assertNull(p.store.convs["side"])

        // the switch goes on
        p.sideChats = true
        p.engine.sideChatsTurnedOn()
        val before = relay.changeCalls.size
        p.engine.pull()
        assertEquals(Triple(0L, SyncApi.SCOPE_ALL, SyncEngine.TAIL), relay.changeCalls[before])
        // the other device's side chat is here now, the main chat is unchanged (one row per mid)
        assertTrue(p.chats.sessions.values.any { it.title == "Groceries" })
        assertEquals(1, p.chats.messages("main").size)
        // and the backfill: this phone's side chat goes up, oldest first
        p.engine.push()
        val sideCid = p.store.convs.getValue("side").cid
        assertEquals("side", relay.convs.getValue(sideCid).kind)
        val sent = relay.msgs.values.filter { it.cid == sideCid }.sortedBy { it.seq }
        assertEquals(listOf("plan a trip", "where to?"), sent.map { it.text })

        // off again: the side chats rest, the main chat still moves
        p.sideChats = false
        p.chats.user("side", "more"); p.chats.user("main", "again")
        p.engine.push()
        assertTrue(relay.msgs.values.any { it.text == "again" })
        assertFalse(relay.msgs.values.any { it.text == "more" })
        relay.seedMessage("pixel", "cid-s", "mid-s2", "user", "eggs", 1_700_000_500)
        assertEquals(0, p.engine.pull().applied)
        assertEquals(SyncApi.SCOPE_MAIN, relay.changeCalls.last().second)
        assertEquals(1, p.chats.messages(p.chats.sessions.values.first { it.title == "Groceries" }.id).size)
    }

    @Test fun `C9 remote rows - the rows another device wrote are known by id, this phone's are not`() = runTest {
        val relay = FakeRelay(mapOf("desk-1" to "Mac"))
        relay.seed("desk-1", "cid-main", "main", null, 1_700_000_000)
        relay.seedMessage("desk-1", "cid-main", "mid-0", "user", "from the mac", 1_700_000_000)
        val p = phone(relay, "phone-a", sideChats = false)
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.user("main", "from the phone", at = 1_700_000_001_000)
        p.engine.push()

        val remote = p.engine.remoteRows()
        val rows = p.chats.messages("main")
        assertEquals(2, rows.size)
        val macRow = rows.first { Transcript.items(listOf(it)).first().text == "from the mac" }
        val phoneRow = rows.first { Transcript.items(listOf(it)).first().text == "from the phone" }
        assertEquals(mapOf(macRow.id to "desk-1"), remote)
        assertFalse(phoneRow.id in remote)
        // an echo of our own row under a lost mid stays ours
        relay.seedMessage("phone-a", "cid-main", "mid-lost", "user", "from the phone", 1_700_000_001)
        p.engine.pull()
        assertEquals(1, p.engine.remoteRows().size)
    }

    @Test fun `C9 working - presence goes out for a pushed chat in scope, never for one the relay does not know`() = runTest {
        val relay = FakeRelay()
        val p = phone(relay, "phone-a", sideChats = false)
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.addSession("side", "Trip")
        p.chats.user("main", "hi"); p.chats.user("side", "x")

        // before the first push nothing is mapped: nothing goes out
        assertFalse(p.engine.working("main", true))
        p.engine.push()
        assertTrue(p.engine.working("main", true))
        assertTrue(p.engine.working("main", false))
        // a side chat while the switch is off is not on the relay
        assertFalse(p.engine.working("side", true))
        val cid = p.store.convs.getValue("main").cid
        assertEquals(listOf(Triple("phone-a", cid, true), Triple("phone-a", cid, false)), relay.workingCalls)
        // what the relay reports is readable through state()
        relay.workingNow += WorkingPresence(cid, "desk-1", "Mac", 1_700_000_000L)
        assertEquals("desk-1", relay.state().working.single().from)
        assertTrue(relay.state().working.single().live(1_700_000_000L + 599))
        assertFalse(relay.state().working.single().live(1_700_000_000L + 600))
    }

    @Test fun `a step goes out like the start does - pushed chat in scope only - with its state and words`() = runTest {
        val relay = FakeRelay()
        val p = phone(relay, "phone-a", sideChats = false)
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.addSession("side", "Trip")
        p.chats.user("main", "hi"); p.chats.user("side", "x")
        assertFalse(p.engine.step("main", WorkingPresence.STATE_WORKING, "打开携程网站"))
        p.engine.push()
        assertTrue(p.engine.step("main", WorkingPresence.STATE_WORKING, "打开携程网站"))
        assertTrue(p.engine.step("main", WorkingPresence.STATE_WAITING, ""))
        assertFalse(p.engine.step("side", WorkingPresence.STATE_WORKING, "no"))
        val cid = p.store.convs.getValue("main").cid
        assertEquals(listOf(listOf("phone-a", cid, "working", "打开携程网站"), listOf("phone-a", cid, "waiting", "")), relay.stepCalls)
        assertTrue(relay.workingCalls.isEmpty())
    }

    @Test fun `a pull after local home loss recovers old and newly arrived messages once`() = runTest {
        val relay = FakeRelay()
        val p = phone(relay, "phone-a")
        p.chats.addSession("main"); p.chats.main = "main"
        p.chats.user("main", "question")
        p.engine.push()
        p.engine.pull()
        val cid = p.store.convs.getValue("main").cid
        p.chats.deleteSession("main")
        relay.seedMessage("desktop", cid, "reply", "assistant", "answer", 1_700_000_002)
        p.engine.pull()
        val restored = p.chats.main!!
        assertEquals(listOf("question", "answer"), Transcript.items(p.chats.messages(restored)).map { it.text })
        assertEquals(0, p.engine.pull().applied)
        assertEquals(0, p.engine.push())
        assertTrue(relay.deletes.isEmpty())
    }

    @Test fun `missing local main session never tombstones main on relay and empty device recovers own turns`() = runTest {
        val relay = FakeRelay()
        val p1 = phone(relay, "phone-a")
        p1.chats.addSession("main"); p1.chats.main = "main"
        p1.chats.user("main", "first question")
        p1.chats.assistant("main", "first answer")
        p1.engine.push()
        val cid = p1.store.convs.getValue("main").cid

        // Even if the local main session row disappears transiently, push must NOT tombstone main on relay
        p1.chats.deleteSession("main")
        p1.chats.main = null
        p1.engine.push()
        assertFalse(relay.convs.getValue(cid).deleted)
        assertTrue(relay.deletes.isEmpty())

        // A freshly wiped install using the same device id restores all non-deleted main messages
        val freshSameDevice = phone(relay, "phone-a")
        freshSameDevice.engine.pull()
        val restoredMain = freshSameDevice.chats.main!!
        val texts = freshSameDevice.chats.messages(restoredMain).map { Transcript.items(listOf(it)).firstOrNull()?.text }
        assertEquals(listOf("first question", "first answer"), texts)
    }
}
