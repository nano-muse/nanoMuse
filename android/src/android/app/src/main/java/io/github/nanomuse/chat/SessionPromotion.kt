package io.github.nanomuse.chat

import com.openminis.app.data.model.ThinkingLevel
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/** One gate per chat. A model group's defaults must not create an empty chat in the drawer. */
internal class SessionPromotion(
    private val currentId: () -> String,
    private val exists: suspend (String) -> Boolean,
) {
    private val lock = Mutex()
    private var draftThinking: ThinkingLevel? = null

    suspend fun saveThinking(level: ThinkingLevel, update: suspend (String, ThinkingLevel) -> Unit) {
        lock.withLock {
            val id = currentId()
            if (id.isEmpty()) draftThinking = level else update(id, level)
        }
    }

    // The creator publishes the new ID and rebinds the draft before releasing the lock.
    // A concurrent send or protection request must recheck that ID after acquiring the lock.
    suspend fun ensure(create: suspend (String, ThinkingLevel?) -> String): String = lock.withLock {
        val id = currentId()
        if (id.isNotEmpty() && exists(id)) return@withLock id
        create(id, draftThinking).also { draftThinking = null }
    }
}
