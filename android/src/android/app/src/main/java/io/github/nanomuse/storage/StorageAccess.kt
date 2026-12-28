package io.github.nanomuse.storage

import android.content.Context
import com.openminis.app.data.db.ChatDao
import io.github.nanomuse.account.AccountData
import io.github.nanomuse.feed.FeedFlow
import io.github.nanomuse.guard.AppAccess
import io.github.nanomuse.guard.SessionAccess
import io.github.nanomuse.sync.ConversationSync
import io.github.nanomuse.sync.SyncDatabase
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/** Keep a pending cleanup tied to the account that opened the screen. */
internal class StorageAccess(private val context: Context) {
    private val owner = AccountData.key(context)

    fun available(id: String): Boolean = !AppAccess.locked.value &&
        !SessionAccess.isLocked(id) && id !in ConversationSync.hidden.value &&
        id !in FeedFlow.hidden.value && owner == AccountData.key(context)

    suspend fun owns(id: String): Boolean = check {
        available(id) && SyncDatabase.get(context).dao().ownedCandidates(owner, listOf(id)).isNotEmpty()
    } == true

    suspend fun owned(): Set<String>? = check {
        val ids = AccountData.sessionsOf(context, owner).toSet()
        if (owner != AccountData.key(context)) null
        else ids - ConversationSync.hidden.value - FeedFlow.hidden.value
    }

    suspend fun chats(chatDao: ChatDao, id: String? = null): List<StorageChat>? = check {
        val allowed = if (id == null) owned() ?: return@check null
        else if (owns(id)) setOf(id) else return@check null
        chatDao.storageChats(id).filter { it.id in allowed && SessionStorage.validId(it.id) }
    }

    suspend fun verifiedMedia(chatDao: ChatDao, ids: Set<String>): Set<String>? = check {
        removableMedia(ids, chatDao::storageMediaPage)
    }

    private suspend fun <T> check(operation: suspend () -> T): T? = try {
        withTimeoutOrNull(5_000) {
            withContext(Dispatchers.IO) { operation().takeIf { owner == AccountData.key(context) } }
        }
    } catch (cancel: CancellationException) {
        throw cancel
    } catch (_: Exception) {
        null
    }
}
