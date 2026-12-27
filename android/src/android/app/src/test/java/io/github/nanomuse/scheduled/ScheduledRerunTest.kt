package io.github.nanomuse.scheduled

import android.content.Context
import com.openminis.app.data.db.ChatDao
import com.openminis.app.data.db.MessageEntity
import com.openminis.app.data.repository.ChatRepository
import com.openminis.app.provider.LLMProvider
import com.openminis.app.ui.chat.ChatMessage
import com.openminis.app.ui.chat.ChatViewModel
import io.github.nanomuse.hub.HeadlessTurn
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Test
import org.mockito.Mockito

class ScheduledRerunTest {
    private suspend fun rerun(send: (HeadlessTurn.Receipt) -> Unit) = HeadlessTurn.run(
        turnId = "alarm", routineLabel = "Reminder", rerunMessageId = "target", timeoutMs = 1000,
        send = send, stop = { error("must not stop an unrelated stream") }, text = { it },
    )

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test fun busyMissingAndDraftTargetsDoNotRewindOrReadAnOldAnswer() = runBlocking {
        val vm = Mockito.mock(ChatViewModel::class.java, Mockito.CALLS_REAL_METHODS)
        fun field(name: String, value: Any) {
            ChatViewModel::class.java.getDeclaredField(name).apply { isAccessible = true }.set(vm, value)
        }
        field("realSessionId", "routine-session")
        field("currentProvider", Mockito.mock(LLMProvider::class.java))
        field("sessionLoaded", MutableStateFlow(true))
        field("_isCompacting", MutableStateFlow(false))
        field("_editingMessageId", MutableStateFlow<String?>(null))
        for (name in listOf("_attachments", "_pastedTexts", "_promptQueue")) {
            field(name, MutableStateFlow(emptyList<Any>()))
        }
        val streaming = MutableStateFlow(true)
        val draft = MutableStateFlow("")
        val messages = MutableStateFlow(listOf(
            ChatMessage("target", "user", "Check"), ChatMessage("old", "assistant", "Old answer"),
        ))
        field("_isStreaming", streaming)
        field("_inputText", draft)
        field("_messages", messages)
        suspend fun refused() {
            val before = messages.value
            assertEquals(HeadlessTurn.Outcome.NotStarted, rerun { vm.nmSendHeadless("", it) })
            assertSame(before, messages.value)
        }
        refused()
        streaming.value = false
        draft.value = "Unsent message"
        refused()
        draft.value = ""
        val original = messages.value
        messages.value = messages.value.drop(1)
        refused()
        messages.value = original + ChatMessage("later", "user", "Follow-up from another device")
        refused()
        // The selected row is visible, but another device deleted it before the atomic rewind.
        messages.value = original
        val repo = Mockito.mock(ChatRepository::class.java)
        field("chatRepository", repo)
        field("context", Mockito.mock(Context::class.java))
        Mockito.`when`(repo.rewindForRoutine("routine-session", "target")).thenReturn(false)
        Dispatchers.setMain(Dispatchers.Unconfined)
        try {
            assertEquals(HeadlessTurn.Outcome.Failed, rerun { vm.nmSendHeadless("", it) })
        } finally {
            Dispatchers.resetMain()
        }
        Mockito.verify(repo).rewindForRoutine("routine-session", "target")
        Mockito.verifyNoMoreInteractions(repo)
        assertSame(original, messages.value)
        assertEquals(false, streaming.value)
    }

    @Test fun aRewindCanDiscardToolResultsButNoLaterUserMessage() {
        val tool = """{"type":"toolResult","value":{"toolUseId":"call","output":"ok"}}"""
        val text = """{"type":"text","value":"Follow-up from another device"}"""
        val photo = """{"type":"mediaRef","value":{"id":"photo"}}"""
        val invalidTool = """{"type":"toolResult","value":{"toolUseId":null}}"""
        assertEquals(true, AlarmWork.onlyToolResults("[$tool,$tool]"))
        for (json in listOf("[$text]", "[$photo]", "[$tool,$text]", "[$invalidTool]", "[]", "[", "[{}]")) {
            assertEquals(false, AlarmWork.onlyToolResults(json))
        }
    }

    @Test fun aSyncedUserRowBeyondTheFirstPageProtectsTheEntireTurn() = runBlocking {
        // Run the DAO transaction body with only the underlying Room queries replaced.
        val queries = Mockito.mock(ChatDao::class.java)
        val dao = object : ChatDao by queries {
            override suspend fun rewindForRoutine(sessionId: String, userId: String) =
                super<ChatDao>.rewindForRoutine(sessionId, userId)
        }
        Mockito.`when`(queries.userOrder("chat", "gone")).thenReturn(null)
        assertEquals(false, dao.rewindForRoutine("chat", "gone"))
        Mockito.`when`(queries.userOrder("chat", "bad")).thenReturn(Int.MAX_VALUE)
        assertEquals(false, dao.rewindForRoutine("chat", "bad"))
        Mockito.`when`(queries.userOrder("chat", "target")).thenReturn(9)
        val tools = List(8) { """[{"type":"toolResult","value":{"toolUseId":"call$it","output":"ok"}}]""" }
        Mockito.`when`(queries.laterUserParts("chat", "target", 9, 0)).thenReturn(tools)
        Mockito.`when`(queries.laterUserParts("chat", "target", 9, 8))
            .thenReturn(listOf("""[{"type":"text","value":"Synced follow-up"}]"""), emptyList())
        assertEquals(false, dao.rewindForRoutine("chat", "target"))
        Mockito.verify(queries, Mockito.never()).deleteMessagesAfter(Mockito.anyString(), Mockito.anyInt())
        assertEquals(true, dao.rewindForRoutine("chat", "target"))
        Mockito.verify(queries).deleteMessagesAfter("chat", 10)
    }

    @Test fun rerunNeedsTheSelectedUserAndItsOwnNewFinalAnswer() = runBlocking {
        val target = MessageEntity("target", "chat", "user", "Check", 0, sortOrder = 2)
        val answer = target.copy(id = "new", role = "assistant", partsJson = "New answer", sortOrder = 3)
        suspend fun finish(user: MessageEntity, rows: List<MessageEntity>, stopped: Boolean = false) =
            rerun { receipt ->
                receipt.start()
                receipt.saved(user.id)
                receipt.finalReply(answer.id, "stop")
                if (stopped) receipt.requestStop()
                receipt.complete(rows)
                receipt.jobEnded(stopped)
            }
        val pair = listOf(target, answer)
        val replacement = target.copy(id = "other")
        assertEquals(HeadlessTurn.Outcome.Failed, finish(replacement, listOf(replacement, answer)))
        assertEquals(HeadlessTurn.Outcome.Failed, finish(target, listOf(answer)))
        assertEquals(HeadlessTurn.Outcome.Failed, finish(target, listOf(target, answer.copy(id = "old"))))
        assertEquals(HeadlessTurn.Outcome.Cancelled, finish(target, pair, stopped = true))
        assertEquals(HeadlessTurn.Outcome.Completed("New answer"), finish(target, pair))
    }
}
