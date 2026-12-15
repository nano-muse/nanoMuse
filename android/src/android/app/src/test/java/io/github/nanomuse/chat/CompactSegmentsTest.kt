package io.github.nanomuse.chat

import com.openminis.app.data.model.AgentContentPart
import com.openminis.app.data.model.LLMError
import com.openminis.app.data.model.LLMMessage
import com.openminis.app.data.model.LLMModel
import com.openminis.app.data.model.LLMStreamChunk
import com.openminis.app.provider.openai.OpenAIProvider
import com.openminis.app.ui.chat.ChatViewModel.Companion.shouldSplitOnError
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.async
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.test.runTest
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class CompactSegmentsTest {
    private fun user(text: String) = LLMMessage(LLMMessage.Role.USER, text)
    private fun assistant(text: String) = LLMMessage(LLMMessage.Role.ASSISTANT, text)

    private fun segment(message: LLMMessage) = message.content
        .substringAfter("CONVERSATION SEGMENT TO COMPACT:\n")
        .substringBefore("\nEND OF CONVERSATION SEGMENT.")

    // Reassemble the original transcript to catch skipped or duplicated text and split emoji.
    private fun unpack(text: String) = buildString {
        for (line in text.lineSequence().filter { it.isNotEmpty() }) {
            val row = JSONObject(line)
            if (row.has("transcript_fragment")) {
                val piece = row.getString("transcript_fragment")
                assertEquals(piece, piece.toByteArray().toString(Charsets.UTF_8))
                append(piece)
            } else {
                append(line).append('\n')
            }
        }
    }

    private suspend fun CompactSegments.run(
        history: List<LLMMessage>,
        previous: String? = null,
        task: String? = null,
        route: String = "session/model",
        window: Int = 128_000,
        calls: Int = 6,
        send: suspend (LLMMessage, Int, Boolean) -> String,
    ) = summarize(history, previous, task, route, window, 16_384, calls, ::shouldSplitOnError) {
            message, prompt, output, call, split ->
        assertTrue(ContextEstimate.request(listOf(message), prompt) + output <= window)
        assertEquals(8_192, output)
        send(message, call, split)
    }

    @Test fun `switching to 128k compacts 305465 tokens and proceeds with the actual request`() = runTest {
        val request = user("明天是否下雨")
        val reminder = user("<system-reminder>Continue</system-reminder>")
        val source = listOf(user("旧问题"), assistant("一".repeat(152_000)), request, reminder)
        val extra = 305_465 - ContextEstimate.request(source)
        val history = source.toMutableList().apply { this[1] = assistant(this[1].content + "a".repeat(4 * extra)) }
        assertEquals(305_465, ContextEstimate.request(history))
        val active = CompactSummary.activeTaskReference(history.last(ContextTurns::isUserRequest))
        val budget = ContextBudget.forModel(128_000, 16_384)
        val guard = ContextMaintenance()
        var outbound: List<LLMMessage> = history
        val seen = StringBuilder()
        var sent = 0
        val action = guard.check(budget, { ContextEstimate.request(outbound) }) { _, _ ->
            val done = CompactSegments().run(history, "旧摘要", active) { message, call, split ->
                assertTrue(split)
                assertEquals(++sent, call)
                assertTrue(message.content.contains(request.content))
                assertTrue(message.content.contains(if (call == 1) "旧摘要" else "第${call - 1}段"))
                seen.append(unpack(segment(message)))
                CompactSummary.collect(flowOf(LLMStreamChunk.Text("第${call}段"), LLMStreamChunk.Finished("stop")))
            }
            val replay = CompactHistory.retainForBudget(history, budget, ContextEstimate.text(done))
            outbound = replay + user(done)
            true
        }
        assertEquals(ContextMaintenance.Action.COMPACTED, action)
        assertEquals(CompactSummary.transcript(history), seen.toString())
        assertTrue(sent in 3..4)
        assertTrue(request in outbound)
        assertEquals(ContextMaintenance.Action.PROCEED, guard.check(budget, { ContextEstimate.request(outbound) }) { _, _ ->
            error("The same history cannot trigger a second immediate compaction")
        })
        assertEquals(305_465, ContextEstimate.request(history))
    }

    @Test fun `structured long messages preserve emoji and escapes in quoted fragments`() = runTest {
        val original = "🧩\n\"\\中文".repeat(14_000)
        val message = assistant("should not be sent twice").copy(
            contentParts = listOf(AgentContentPart.Text(original), AgentContentPart.Text("结尾")),
        )
        val history = listOf(message)
        val seen = StringBuilder()
        CompactSegments().run(history) { request, _, split ->
            assertTrue(split)
            seen.append(unpack(segment(request)))
            "checkpoint"
        }
        assertEquals(CompactSummary.transcript(history), seen.toString())
        assertFalse(seen.contains(message.content))
    }

    @Test fun `a prior checkpoint larger than the new window is handled as older context`() = runTest {
        val old = "过去的记录".repeat(15_000)
        val seen = StringBuilder()
        val messages = listOf(user("new"))
        CompactSegments().run(messages, old) { request, _, _ ->
            seen.append(unpack(segment(request)))
            "shorter"
        }
        assertEquals(old, JSONObject(seen.toString().lineSequence().first()).getString("previous_checkpoint"))
        assertTrue(seen.endsWith(CompactSummary.transcript(messages)))
    }

    @Test fun `a real length refusal shrinks subsequent segments without redoing earlier work`() = runTest {
        val history = listOf(user("first"), assistant("二".repeat(85_000)), user("last"))
        val seen = StringBuilder()
        var sent = 0
        CompactSegments().run(history) { message, call, _ ->
            sent++
            if (call == 2) throw LLMError.ProviderError("context_length_exceeded")
            seen.append(unpack(segment(message)))
            "checkpoint"
        }
        assertTrue(sent in 4..6)
        assertEquals(CompactSummary.transcript(history), seen.toString())
    }

    @Test fun `more than six requests resume on Continue without installing an incomplete checkpoint`() = runTest {
        val run = CompactSegments()
        val history = listOf(user("旧问题"), assistant("a".repeat(2_930_000)), user("新请求"))
        val seen = StringBuilder()
        var sent = 0
        try {
            run.run(history, task = "新请求") { message, call, _ ->
                seen.append(unpack(segment(message)))
                assertEquals(++sent, call)
                "summary-$call"
            }
            error("A partial summary must never be returned for installation")
        } catch (_: CompactSummaryOutputException) { }
        assertEquals(6, sent)
        val continued = history + user("<system-reminder>Continue</system-reminder>")
        val final = run.run(continued, task = "新请求") { message, call, _ ->
            if (call == 1) assertTrue(message.content.contains("summary-6"))
            seen.append(unpack(segment(message)))
            "done"
        }
        assertEquals("done", final)
        assertEquals(CompactSummary.transcript(continued), seen.toString())
    }

    @Test fun `a stalled segment can resume from the last completed segment without saving partial output`() = runTest {
        val run = CompactSegments()
        val history = listOf(user("任务"), assistant("一".repeat(75_000)))
        val seen = StringBuilder()
        try {
            run.run(history) { message, call, _ ->
                if (call == 2) throw CompactSummaryIdleTimeoutException(120_000)
                seen.append(unpack(segment(message)))
                "complete first segment"
            }
            error("The failed segment cannot produce an installable checkpoint")
        } catch (_: CompactSummaryIdleTimeoutException) { }
        run.run(history) { message, call, _ ->
            assertEquals(1, call)
            assertTrue(message.content.contains("complete first segment"))
            seen.append(unpack(segment(message)))
            "done"
        }
        assertEquals(CompactSummary.transcript(history), seen.toString())
    }

    @Test fun `manual compaction follows the binding and a one-turn retry owns its summary`() {
        val bound = OpenAIProvider(apiKey = "", model = LLMModel.gpt4oMini)
        val temporary = OpenAIProvider(apiKey = "", model = LLMModel.gpt4oMini)
        val manual = checkNotNull(CompactRoute.resolve(null, bound, "saved"))
        assertSame(bound, manual.provider)
        assertEquals(manual.key, CompactRoute.resolve(bound, bound, "saved")?.key)
        val retry = checkNotNull(CompactRoute.resolve(temporary, bound, "saved"))
        assertSame(temporary, retry.provider)
        assertNotEquals(manual.key, retry.key)
        assertEquals(retry.key, CompactRoute.resolve(temporary, null, null)?.key)
        assertSame(bound, CompactRoute.resolve(null, bound, "saved")?.provider)
        assertNull(CompactRoute.resolve(null, null, null))
    }

    @Test fun `changing the covered prefix route or task invalidates unfinished work`() = runTest {
        val messages = listOf(user("旧问题"), assistant("一".repeat(64_000)))
        repeat(3) { variant ->
            val run = CompactSegments()
            try {
                run.run(messages, calls = 1) { _, _, _ -> "must-not-reuse" }
                error("Expected the real call limit")
            } catch (_: CompactSummaryOutputException) { }
            val changed = if (variant == 0) listOf(user("更新"), messages[1]) else messages
            run.run(changed, route = if (variant == 1) "new" else "session/model",
                task = if (variant == 2) "新任务" else null) { message, call, _ ->
                if (call == 1) assertTrue(segment(message).contains(changed.first().content))
                assertFalse(message.content.contains("must-not-reuse"))
                "done"
            }
        }
    }

    @Test fun `cancelling a later segment clears temporary progress`() = runTest {
        val run = CompactSegments()
        val history = listOf(user("first"), assistant("一".repeat(75_000)))
        try {
            run.run(history) { _, call, _ ->
                if (call > 1) throw LLMError.Cancelled()
                "discarded"
            }
            error("Expected cancellation")
        } catch (_: LLMError.Cancelled) { }
        run.run(history) { message, call, _ ->
            assertFalse(message.content.contains("discarded"))
            if (call == 1) assertTrue(segment(message).contains("first"))
            "ok"
        }
    }

    @Test fun `rate limits cancellation and incomplete output never multiply calls`() = runTest {
        for (failure in listOf(LLMError.RateLimited(), CancellationException("stop"),
            CompactSummaryOutputException(CompactSummaryOutputException.Reason.INCOMPLETE))) {
            var sent = 0
            try {
                CompactSegments().run(listOf(user("one"), assistant("two"))) { _, _, split ->
                    assertFalse(split)
                    sent++
                    throw failure
                }
                error("Expected propagation")
            } catch (error: Exception) {
                assertTrue(error === failure)
            }
            assertEquals(1, sent)
        }
    }

    @Test fun `provider overflow reloads the checkpoint and retries with the completed tool result`() = runTest {
        val tool = assistant("").copy(contentParts = listOf(AgentContentPart.ToolUse("id", "read", JSONObject())))
        val result = user("").copy(contentParts = listOf(AgentContentPart.ToolResult("id", "read", "已有结果")))
        val current = listOf(user("继续分析"), tool, result)
        val original = listOf(user("旧问题"), assistant("x".repeat(10_000))) + current
        var prepared = original
        var history = original
        val retries = mutableListOf<Boolean>()
        val reduced = ContextMaintenance().recoverOverflow(
            measure = { ContextEstimate.request(prepared) },
            forceTrim = { reload ->
                retries += reload
                if (reload) prepared = history
            },
            compact = {
                history = CompactHistory.retainRecentTurns(original, maxTokens = 500) + user("新摘要")
                true
            },
        )
        assertTrue(reduced)
        assertEquals(listOf(false, true), retries)
        assertEquals(current + user("新摘要"), prepared)
        assertEquals(5, original.size)
    }

    @Test fun `overflow avoids duplicate compaction and never retries an unchanged request`() = runTest {
        var tokens = 100
        assertTrue(ContextMaintenance().recoverOverflow({ tokens }, { tokens = 50 }) { error("already smaller") })
        for (installed in listOf(false, true)) {
            val trims = mutableListOf<Boolean>()
            assertFalse(ContextMaintenance().recoverOverflow({ tokens }, { trims += it }) { installed })
            assertEquals(if (installed) listOf(false, true) else listOf(false), trims)
        }
    }

    @Test fun `clearing while a marker is being inserted discards old writes and cached segments`() = runTest {
        val session = CompactSession()
        val old = session.current
        val messages = listOf(user("first"), assistant("一".repeat(75_000)))
        try {
            old.run(messages, calls = 1) { _, _, _ -> "old-checkpoint" }
            error("Expected one segment to remain")
        } catch (_: CompactSummaryOutputException) { }
        val finishInsert = CompletableDeferred<Unit>()
        val rows = mutableListOf<String>()
        val inserting = async(start = CoroutineStart.UNDISPATCHED) {
            session.write(old) { finishInsert.await(); rows += "in-flight marker" }
        }
        val clearing = async(start = CoroutineStart.UNDISPATCHED) { session.clear { rows.clear() } }
        val fresh = session.current
        assertTrue(fresh !== old)
        val newWrite = async(start = CoroutineStart.UNDISPATCHED) {
            session.write(fresh) { rows += "fresh marker" }
        }
        finishInsert.complete(Unit)
        assertFalse(inserting.await())
        clearing.await()
        assertTrue(newWrite.await())
        assertFalse(session.write(old) { rows += "late partial reply" })
        assertEquals(listOf("fresh marker"), rows)
        fresh.run(messages) { message, call, _ ->
            if (call == 1) assertTrue(segment(message).contains("first"))
            assertFalse(message.content.contains("old-checkpoint"))
            "new-checkpoint"
        }
    }
}
