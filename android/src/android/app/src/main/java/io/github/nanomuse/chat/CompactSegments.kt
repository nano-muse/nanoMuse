package io.github.nanomuse.chat

import com.openminis.app.data.model.LLMError
import com.openminis.app.data.model.LLMMessage
import com.openminis.app.provider.LLMProvider
import java.security.MessageDigest
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import org.json.JSONObject

/** A temporary provider may have the same name and model ID as the saved entry. */
internal class CompactRoute private constructor(val provider: LLMProvider, val key: String) {
    companion object {
        fun resolve(turn: LLMProvider?, bound: LLMProvider?, entryId: String?): CompactRoute? {
            val provider = turn ?: bound ?: return null
            val key = if (provider === bound) "entry:$entryId" else "turn:${System.identityHashCode(provider)}"
            return CompactRoute(provider, key)
        }
    }
}

/**
 * One per chat. Feed each checkpoint into the next segment, charging the actual prompt,
 * task, checkpoint and output allowance before taking more history. Only a finished run is
 * returned to the caller for persistence. Continuation state is private to this view model.
 */
internal class CompactSegments {
    private data class Record(val role: String, val json: String) {
        val tokens = ContextEstimate.text(json)
    }
    private data class Cursor(val index: Int = 0, val offset: Int = 0)
    private data class Segment(val text: String, val next: Cursor)
    private data class Resume(
        val fingerprint: ByteArray, val recordCount: Int, val next: Cursor,
        val checkpoint: String, val ceiling: Int,
    )

    @Volatile private var pending: Resume? = null

    suspend fun summarize(
        messages: List<LLMMessage>,
        previousSummary: String?,
        activeTask: String?,
        route: String,
        window: Int,
        maxOutput: Int,
        maxCalls: Int,
        retryable: (Throwable) -> Boolean,
        send: suspend (message: LLMMessage, prompt: String, output: Int, call: Int, split: Boolean) -> String,
    ): String {
        require(messages.isNotEmpty() && maxCalls > 0)
        val last = pending
        pending = null
        val prompt = CompactSummary.systemPrompt(activeTask != null)
        fun request(text: String, checkpoint: String?) =
            LLMMessage(LLMMessage.Role.USER, CompactSummary.userMessage(text, checkpoint, activeTask))
        fun cost(message: LLMMessage) = ContextEstimate.request(listOf(message), prompt)
        val output = CompactSummaryBudget.outputTokens(0, window, maxOutput)
        val inputLimit = window - output
        // An older, much larger model can leave a checkpoint bigger than the new window.
        // In that case summarize it as the oldest source material, never silently drop it.
        val records = ArrayList<Record>(messages.size)
        var checkpoint = previousSummary
        if (!previousSummary.isNullOrBlank() && cost(request("", previousSummary)) > inputLimit / 2) {
            records += Record("previous_checkpoint", JSONObject()
                .put("previous_checkpoint", previousSummary).toString() + "\n")
            checkpoint = null
        }
        for (message in messages) {
            currentCoroutineContext().ensureActive()
            records += Record(message.role.value, CompactSummary.transcript(listOf(message)))
        }

        // Continue may append a reminder. Reuse only if all the prior records match on the
        // same route with the same task and starting checkpoint, never a changed request.
        fun fingerprint(count: Int): ByteArray {
            val hash = MessageDigest.getInstance("SHA-256")
            hash.update(JSONObject.quote(route).toByteArray())
            hash.update("$window/$maxOutput\n".toByteArray())
            hash.update(request("", previousSummary).content.toByteArray())
            for (i in 0 until count) hash.update(records[i].json.toByteArray())
            return hash.digest()
        }
        val resume = last?.takeIf {
            it.recordCount <= records.size && it.fingerprint.contentEquals(fingerprint(it.recordCount))
        }
        var cursor = resume?.next ?: Cursor()
        var ceiling = resume?.ceiling ?: inputLimit
        if (resume != null) checkpoint = resume.checkpoint
        fun rememberProgress() {
            val complete = checkpoint ?: return
            if (cursor != Cursor()) {
                pending = Resume(fingerprint(records.size), records.size, cursor, complete, ceiling)
            }
        }
        var retries = 0
        for (call in 1..maxCalls) {
            currentCoroutineContext().ensureActive()
            val budget = minOf(ceiling, inputLimit - cost(request("", checkpoint)))
            val segment = take(records, cursor, budget)
            val message = request(segment.text, checkpoint)
            // Check the final wire representation, including the quoted checkpoint.
            val allowed = CompactSummaryBudget.outputTokens(cost(message), window, maxOutput)
            val split = cursor != Cursor() || segment.next.index < records.size
            currentCoroutineContext().ensureActive()
            val result = try {
                send(message, prompt, allowed, call, split)
            } catch (error: CancellationException) {
                throw error
            } catch (error: Exception) {
                // The provider's tokenizer may disagree. Shrink this and all following
                // segments without replaying earlier ones or retrying quota/network errors.
                currentCoroutineContext().ensureActive()
                if (error is LLMError.Cancelled) throw error
                if (!retryable(error) || retries >= 3) {
                    rememberProgress()
                    throw error
                }
                ceiling = ContextEstimate.text(segment.text) / 2
                if (call == maxCalls) {
                    rememberProgress()
                    throw error
                }
                retries++
                continue
            }
            currentCoroutineContext().ensureActive()
            if (segment.next.index == records.size) return result
            cursor = segment.next
            checkpoint = result
        }
        rememberProgress()
        throw CompactSummaryOutputException(CompactSummaryOutputException.Reason.INCOMPLETE)
    }

    /** Keep ordinary JSON lines intact. A single huge record can span multiple windows. */
    private fun take(records: List<Record>, start: Cursor, budget: Int): Segment {
        var cursor = start
        var remaining = budget
        val text = StringBuilder()
        while (cursor.index < records.size) {
            val record = records[cursor.index]
            val size = record.tokens
            if (cursor.offset == 0 && size <= remaining) {
                text.append(record.json)
                remaining -= size
                cursor = Cursor(cursor.index + 1)
                continue
            }
            if (text.isNotEmpty() && (size <= budget || remaining < budget / 4)) break
            // Re-quote pieces of the source record, including structured messages. Never
            // let a split expose raw user or tool text as instructions outside the record.
            fun fragment(end: Int) = JSONObject()
                .put("role", record.role)
                .put("record_index", cursor.index)
                .put("offset", cursor.offset)
                .put("continues", end < record.json.length)
                .put("transcript_fragment", record.json.substring(cursor.offset, end))
                .toString() + "\n"
            var low = cursor.offset
            var high = minOf(record.json.length.toLong(), low + 4L * remaining).toInt()
            while (low < high) {
                var end = low + (high - low + 1) / 2
                if (end < record.json.length && record.json[end].isLowSurrogate()) end++
                if (end <= high && ContextEstimate.text(fragment(end)) <= remaining) {
                    low = end
                } else {
                    high = end - 1
                    if (record.json[high].isLowSurrogate()) high--
                }
            }
            if (low == cursor.offset) break
            text.append(fragment(low))
            cursor = if (low == record.json.length) Cursor(cursor.index + 1) else Cursor(cursor.index, low)
            break
        }
        if (text.isEmpty()) throw CompactSummaryOutputException(CompactSummaryOutputException.Reason.INCOMPLETE)
        return Segment(text.toString(), cursor)
    }
}

/**
 * One history generation owns all partial checkpoints and deferred writes. Clear detaches it
 * immediately, then serializes deletion behind any insert already in the database. A late
 * completion from an old generation cannot republish its checkpoint in the new conversation.
 */
internal class CompactSession {
    @Volatile var current = CompactSegments()
        private set
    private val writes = Mutex()

    suspend fun write(owner: CompactSegments, insert: suspend () -> Unit): Boolean = writes.withLock {
        if (current !== owner) return@withLock false
        insert()
        current === owner
    }

    suspend fun clear(delete: suspend () -> Unit) {
        current = CompactSegments()
        writes.withLock { delete() }
    }
}
