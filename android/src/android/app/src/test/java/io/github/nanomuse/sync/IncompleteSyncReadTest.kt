package io.github.nanomuse.sync

import android.content.Context
import com.openminis.app.data.db.ChatDao
import com.openminis.app.data.db.ChatSessionEntity
import com.openminis.app.data.db.MessageEntity
import com.openminis.app.data.repository.ChatRepository
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.mockito.Mockito

class IncompleteSyncReadTest {
    private val relay = FakeRelay()
    private val store = MemorySyncStore()
    private val chats = MemoryChats()
    private var incomplete = 0
    private fun engine(local: LocalChats = chats) = SyncEngine(
        store, local, relay, "phone", "account", onIncompleteHistory = { incomplete++ },
    )

    @Test fun `an unreadable message between readable rows cannot delete history on the relay`() = runTest {
        chats.addSession("home")
        chats.main = "home"
        chats.user("home", "first")
        val answer = chats.assistant("home", "answer")
        chats.user("home", "second")
        engine().push()
        val original = store.msgs.toMap()
        val rows = chats.messages("home").mapIndexed { order, m ->
            MessageEntity(m.id, m.sessionId, m.role, m.partsJson, m.createdAt, sortOrder = order)
        }
        // Exercise the real paged loader and its CursorWindow fallback. Only the middle
        // row fails, even when fetched individually. The index still contains all three.
        val dao = Mockito.mock(ChatDao::class.java) { call ->
            when (call.method.name) {
                "getSession" -> ChatSessionEntity("home", modelId = "model", createdAt = 1, updatedAt = 2)
                "messageCountForSession" -> rows.size
                "messageIdsForSession" -> rows.map { it.id }
                "loadMessagesPage" -> {
                    val page = rows.drop(call.getArgument(1)).take(call.getArgument(2))
                    check(page.none { it.id == answer }) { "CursorWindow: row too large" }
                    page
                }
                "withMessageReadTransaction" -> runBlocking { call.getArgument<suspend () -> Unit>(0)() }
                else -> error(call.method.name)
            }
        }
        val room = RoomChats(Mockito.mock(Context::class.java), ChatRepository(dao))
        val local = object : LocalChats by chats {
            override suspend fun messages(sessionId: String) = room.messages(sessionId)
        }
        repeat(2) { attempt ->
            engine(local).push()
            assertFalse(relay.msgs.values.any { it.deleted })
            assertEquals(original, store.msgs)
            assertEquals(attempt + 1, incomplete)
        }
        assertEquals(0, engine().push())
        chats.clearMessages("home")
        engine().push()
        assertTrue(relay.msgs.values.all { it.deleted })
    }

    @Test fun `local ownership beats a stale mapping on both push and pull`() = runTest {
        chats.addSession("side", "Notes")
        chats.user("side", "hello")
        engine().push()
        val mapping = store.convs.getValue("side").copy(owner = null)
        store.putConversation(mapping)
        val other = object : LocalChats by chats {
            override suspend fun excludedSessions(account: String) = setOf("side")
        }
        chats.user("side", "another account's message")
        engine(other).push()
        assertEquals(listOf("hello"), relay.msgs.values.map { it.text })
        relay.deleteConversation(mapping.cid)
        engine(other).pull()
        assertEquals(2, chats.messages("side").size)
        assertEquals(mapping, store.convs["side"])
    }

    @Test fun `a filtered session is not a locally deleted session`() = runTest {
        chats.addSession("side")
        chats.user("side", "hello")
        engine().push()
        val mapping = store.convs.getValue("side")
        val filtered = object : LocalChats by chats {
            override suspend fun sessions() = emptyList<LocalSession>()
        }
        engine(filtered).push()
        assertFalse(relay.convs.getValue(mapping.cid).deleted)
        assertEquals(mapping, store.convs["side"])
        assertEquals(0, engine().push())
        chats.deleteSession("side")
        engine().push()
        assertEquals(listOf(mapping.cid), relay.deletes)
    }

    @Test fun `a row that fails to decode is not a local edit`() = runTest {
        chats.addSession("home")
        chats.main = "home"
        val id = chats.user("home", "hello")
        engine().push()
        val original = store.msgs.getValue(id)
        chats.addSession("other")
        chats.user("other", "new question")
        val local = object : LocalChats by chats {
            override suspend fun messages(sessionId: String) = chats.messages(sessionId).map {
                if (it.id == id) it.copy(partsJson = "[") else it
            }
        }
        engine(local).push()
        assertFalse(relay.msgs.getValue(original.mid).deleted)
        assertEquals(original, store.msgs[id])
        assertEquals(1, incomplete)
        assertTrue(relay.msgs.values.any { it.text == "new question" })
        assertEquals(0, engine().push())
    }

    @Test fun `a rolled back local pull must not turn into a delete on the next push`() = runTest {
        relay.seed("desktop", "remote", "side", "Notes", 1_700_000_000)
        val failed = object : LocalChats by chats {
            override suspend fun <T> transaction(block: suspend () -> T): T {
                // A failure at the end of a local read rolls back the new Room session.
                val before = chats.sessions.keys.toSet()
                block()
                for (id in chats.sessions.keys - before) chats.deleteSession(id)
                error("local transaction aborted")
            }
        }
        assertTrue(runCatching { engine(failed).pull() }.isFailure)
        assertTrue(chats.sessions.isEmpty())
        engine().push()
        assertFalse(relay.convs.getValue("remote").deleted)
        assertEquals("Notes", chats.sessions.values.single().title)
    }

    @Test fun `a rolled back message page is retried instead of tombstoned`() = runTest {
        chats.addSession("side", "Notes")
        engine().push()
        val cid = store.convs.getValue("side").cid
        relay.seedMessage("desktop", cid, "remote", "user", "new note", 1_700_000_001)
        val failed = object : LocalChats by chats {
            override suspend fun <T> transaction(block: suspend () -> T): T {
                val result = block()
                if (chats.messages("side").isNotEmpty()) {
                    chats.clearMessages("side")
                    error("local message transaction aborted")
                }
                return result
            }
        }
        assertTrue(runCatching { engine(failed).pull() }.isFailure)
        engine().push()
        assertFalse(relay.msgs.getValue("remote").deleted)
        engine().pull()
        assertEquals("new note", Transcript.items(chats.messages("side")).single().text)
    }
}
