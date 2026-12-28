package io.github.nanomuse.chat

import com.openminis.app.data.model.ThinkingLevel
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Test

class SessionPromotionTest {
    @Test fun groupDefaultAndExplicitOffStayOnTheDraftUntilFirstWrite() = runBlocking {
        var id = ""
        val promotion = SessionPromotion({ id }, { true })
        promotion.saveThinking(ThinkingLevel.HIGH) { _, _ -> error("No persisted chat") }
        promotion.saveThinking(ThinkingLevel.OFF) { _, _ -> error("No persisted chat") }
        assertEquals("", id)
        promotion.ensure { previous, level ->
            assertEquals("", previous)
            assertEquals(ThinkingLevel.OFF, level)
            id = "first"
            id
        }
        assertEquals("first", id)
    }

    @Test fun concurrentFirstWritesUseOneSessionAndDoNotLoseAChangeDuringInsert() = runBlocking {
        var id = ""
        var inserts = 0
        val promotion = SessionPromotion({ id }, { it == "first" })
        val inserted = CompletableDeferred<Unit>()
        val updates = mutableListOf<Pair<String, ThinkingLevel>>()
        promotion.saveThinking(ThinkingLevel.HIGH) { _, _ -> error("No persisted chat") }
        val send = async(start = CoroutineStart.UNDISPATCHED) {
            promotion.ensure { _, level ->
                inserts++
                assertEquals(ThinkingLevel.HIGH, level)
                inserted.await()
                id = "first"
                id
            }
        }
        val protect = async(start = CoroutineStart.UNDISPATCHED) {
            promotion.ensure { _, _ -> error("Duplicate insert") }
        }
        val change = async(start = CoroutineStart.UNDISPATCHED) {
            promotion.saveThinking(ThinkingLevel.LOW) { sid, level -> updates += sid to level }
        }
        assertFalse(protect.isCompleted)
        assertFalse(change.isCompleted)
        inserted.complete(Unit)
        assertEquals("first", send.await())
        assertEquals("first", protect.await())
        change.await()
        assertEquals(1, inserts)
        assertEquals(listOf("first" to ThinkingLevel.LOW), updates)
    }

    @Test fun recreateOnlyIfTheExistingRowWasDeleted() = runBlocking {
        var id = "old"
        val promotion = SessionPromotion({ id }, { it == "new" })
        promotion.ensure { previous, level ->
            assertEquals("old", previous)
            assertNull(level)
            id = "new"
            id
        }
        assertEquals("new", promotion.ensure { _, _ -> error("Duplicate insert") })
    }
}
