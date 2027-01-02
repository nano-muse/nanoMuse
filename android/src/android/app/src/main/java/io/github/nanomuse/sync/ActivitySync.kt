package io.github.nanomuse.sync

import android.content.Context
import android.util.AtomicFile
import com.openminis.app.BuildConfig
import io.github.nanomuse.account.AccountData
import io.github.nanomuse.cloud.NanoMuseCloud
import io.github.nanomuse.feed.FeedPost
import io.github.nanomuse.feed.FeedStore
import io.github.nanomuse.goals.GoalStore
import io.github.nanomuse.guard.AppAccess
import io.github.nanomuse.guard.SessionAccess
import io.github.nanomuse.hub.Hub
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File

internal data class ActivityView(
    val scope: String = "",
    val feedEpoch: Long? = null,
    val goalsEpoch: Long? = null,
    val feedEnabled: Boolean = false,
    val stoppingFeed: Boolean = false,
    val sharingGoals: Boolean = false,
    val clearingGoals: Boolean = false,
    val posts: List<SharedPost> = emptyList(),
    val goals: List<SharedGoal> = emptyList(),
) {
    val feedAvailable: Boolean get() = feedEpoch != null
    val goalsAvailable: Boolean get() = goalsEpoch != null

    fun pendingProposal(route: String): SharedGoal? = goals.firstOrNull {
        it.scope == scope && it.epoch == goalsEpoch && it.pending && it.route == route
    }
}

/** A cold start without a network still lets the owner withdraw a previously shared Feed. */
internal fun ActivityJournal.view(scope: String, device: String, feed: SharedFeed? = null, goals: SharedGoals? = null) =
    ActivityView(
        scope = scope,
        feedEpoch = if (feedUnavailable) null else feed?.epoch ?: feedEpoch ?: stoppingFeedEpoch,
        goalsEpoch = goals?.takeIf { it.enabled }?.epoch,
        feedEnabled = feedEpoch != null && !feedUnavailable,
        stoppingFeed = stoppingFeedEpoch != null,
        sharingGoals = shareEpoch != null && !clearing,
        clearingGoals = clearing,
        posts = if (feedEpoch == null) emptyList() else feed?.posts.orEmpty().filter {
            it.origin.device != device && it.origin !in removals
        },
        goals = goals?.goals.orEmpty().filter { it.origin.device != device },
    )

/** Feed and goal snapshots have separate cursors and never enter the conversation database.
 * Network calls run outside the chat/account lock, on the credentials captured for this session.
 * Check the session again before accepting results or reading a device-owned file. */
internal object ActivitySync {
    private val io = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val changes = MutableStateFlow(ActivityView())
    val view = changes.asStateFlow()
    private val feedLock = Mutex()
    private val goalLock = Mutex()
    private val feedRequests = Channel<Unit>(Channel.CONFLATED)
    private val goalRequests = Channel<Unit>(Channel.CONFLATED)
    @Volatile private var session: Session? = null
    @Volatile private var switching = false

    init {
        io.launch { for (request in feedRequests) feedLock.withLock { session?.refresh(feed = true) } }
        io.launch { for (request in goalRequests) goalLock.withLock { session?.refresh(feed = false) } }
    }

    private class Session(val context: Context, val account: String, val relay: String, val device: String, token: String) {
        val scope = fingerprint(relay, account, device)
        val api = ActivityApi(RelaySyncApi(relay, token, "nanoMuse-Android/${BuildConfig.VERSION_NAME}"), device, scope, account)
        val file = journalFile(context, scope)
        @Volatile var journal = runCatching { ActivityJournal.read(String(file.readFully(), Charsets.UTF_8)) }.getOrDefault(ActivityJournal())
        @Volatile var feed: SharedFeed? = null
        @Volatile var goals: SharedGoals? = null

        fun current(): Boolean = this === session && !switching && NanoMuseCloud.signedIn.value == true &&
            ConversationSync.enabled.value && relay == NanoMuseCloud.baseUrl(context) && account == AccountData.key(context)

        /** All journal changes use this monitor, including append/delete while a POST is in flight. */
        fun update(
            nextFeed: SharedFeed? = null,
            nextGoals: SharedGoals? = null,
            next: (ActivityJournal) -> ActivityJournal,
        ) = synchronized(ActivitySync) {
            check(current())
            val changed = next(journal)
            if (changed != journal) {
                val out = file.startWrite()
                try {
                    out.write(changed.serialize().toByteArray())
                    file.finishWrite(out)
                } catch (e: Exception) {
                    file.failWrite(out)
                    throw e
                }
                journal = changed
            }
            // A failed disk write must not advance the request cursor.
            if (nextFeed != null) feed = nextFeed
            if (nextGoals != null) goals = nextGoals
            changes.value = journal.view(scope, device, feed, goals)
        }

        suspend fun refresh(feed: Boolean) {
            try {
                if (!current()) return
                if (feed) {
                    receive(api.feed(this.feed))
                    val stop = journal.stoppingFeedEpoch
                    if (stop != null) {
                        // The GET above retires obsolete requests. The PUT checks the epoch again
                        // in case another device re-enabled sharing between these two calls.
                        if (current() && this.feed?.epoch == stop) receive(api.switchFeed(false, stop))
                    } else if (flushFeed()) receive(api.feed(this.feed))
                } else {
                    receive(api.goals(goals))
                    if (publishGoals()) receive(api.goals(goals))
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: SyncException) {
                if (!current()) return
                when (e.status) {
                    401 -> reset(context)
                    404, 405 -> runCatching {
                        // Forget the cursor, not the outbox. Recovery must fetch a complete
                        // snapshot and validate its epoch before sending anything.
                        if (feed) {
                            this.feed = null
                        } else {
                            goals = null
                            clearNotices()
                        }
                        update { it.unavailable(feed) }
                    }
                    409 -> runCatching {
                        // sync_off can be just the feed toggle. Refresh this channel only.
                        if (feed) receive(api.feed(null)) else receive(api.goals(null))
                    }
                    // Older or paused relays and offline phones keep both local stores usable.
                }
            } catch (_: Exception) {
                // A broken response or unreadable file is not an empty snapshot. Retry next tick.
            }
        }

        suspend fun receive(value: SharedFeed) {
            if (value === feed) return
            val deleted = value.deleted.filter { it.device == device }.mapTo(mutableSetOf()) { it.id }
            val published = value.posts.filter { it.origin.device == device }.mapTo(mutableSetOf()) { it.origin.id }
            update(nextFeed = value) {
                val observed = it.observe(value)
                if (observed.feedEpoch == null) observed
                else observed.copy(published = published, outgoing = observed.outgoing - deleted - published)
            }
            if (deleted.isNotEmpty()) ConversationSync.withStableChats {
                if (current() && journal.feedEpoch == value.epoch) {
                    FeedStore.removeSynced { it.shareable() && it.wireId(scope, value.epoch) in deleted }
                }
            }
        }

        private suspend fun flushFeed(): Boolean {
            val initial = journal
            val epoch = initial.feedEpoch ?: return false
            if (initial.outgoing.isEmpty() && initial.removals.isEmpty()) return false
            val entries = mutableMapOf<String, JSONObject>()
            if (initial.outgoing.isNotEmpty()) ConversationSync.withStableChats {
                if (!current()) return@withStableChats
                val store = RoomSyncStore(context)
                for (post in FeedStore.posts.value) {
                    if (!post.shareable()) continue
                    val id = post.wireId(scope, epoch)
                    val source = initial.outgoing[id] ?: continue
                    entries[id] = if (source.isEmpty()) post.upload(id) else {
                        if (SessionAccess.isProtected(source)) continue
                        post.fromChat(id, store.conversation(source), account, ConversationSync.sideChats.value) ?: continue
                    }
                }
            }
            if (!current()) return false
            // Deletions take precedence over a queued upload of the same item.
            for (batch in initial.removals.chunked(100)) {
                if (!current() || journal.feedEpoch != epoch) return false
                api.sendFeed(epoch, batch.map { it.deletion() })
                val remaining = feed?.let { old -> old.copy(posts = old.posts.filterNot { it.origin in batch }) }
                update(nextFeed = remaining) {
                    it.acknowledged(epoch, emptySet(), batch.toSet())
                }
            }
            for (batch in entries.keys.chunked(50)) {
                if (!current() || journal.feedEpoch != epoch) return false
                val pending = batch.filter { it in journal.outgoing }.toSet()
                if (pending.isEmpty()) continue
                api.sendFeed(epoch, pending.map { entries.getValue(it) })
                update { it.acknowledged(epoch, pending, emptySet()) }
            }
            return true
        }

        private fun clearNotices() = journal.notified.forEach { ProposalNotice.cancel(context, it) }

        fun receive(value: SharedGoals) {
            if (value === goals) return
            update(nextGoals = value) { old ->
                val pending = value.goals.filter { it.origin.device != device && it.pending }.associateBy { it.route }
                (old.notified - pending.keys).forEach { ProposalNotice.cancel(context, it) }
                val notified = pending.filter { (route, goal) -> route in old.notified || ProposalNotice.show(context, goal) }.keys
                old.observe(value).copy(notified = notified)
            }
        }

        suspend fun publishGoals(optIn: Boolean = false): Boolean {
            val observed = goals?.takeIf { it.enabled } ?: return false
            if (!optIn && journal.shareEpoch != observed.epoch) return false
            val clearing = !optIn && journal.clearing
            val own = observed.goals.filter { it.origin.device == device }.associate { it.origin.id to it.plan }
            val snapshot = if (clearing) emptyMap() else ConversationSync.withStableChats {
                check(current())
                val local = GoalStore.get(context)
                val all = local.forSync() ?: if (local.all().isEmpty() && own.isEmpty()) emptyList() else error("Incomplete goal list")
                goalSnapshot(all, SessionAccess.protected.value)
            }
            check(current())
            // Record the explicit choice after validation, before sending. If the reply is
            // lost, a device that has already shared its goals must still offer to stop.
            if (optIn) update { it.copy(shareEpoch = observed.epoch, clearing = false) }
            if (clearing || snapshot != own) api.publishGoals(observed, snapshot)
            if (clearing) update { it.copy(shareEpoch = null, clearing = false) }
            return clearing || snapshot != own
        }
    }

    private fun journalFile(ctx: Context, scope: String) = AtomicFile(File(ctx.noBackupFilesDir, "activity/$scope.json"))

    /** Block all binds before sign-in replaces the key and until the new account's files are in place. */
    @Synchronized fun changing(context: Context) {
        switching = true
        reset(context)
    }

    @Synchronized fun reset(context: Context, erase: Boolean = false) {
        val old = session
        session = null
        changes.value = ActivityView()
        old?.journal?.notified?.forEach { ProposalNotice.cancel(context, it) }
        if (erase) {
            val scope = old?.scope ?: fingerprint(NanoMuseCloud.baseUrl(context), AccountData.key(context), Hub.deviceId(context))
            journalFile(context, scope).delete()
        }
    }

    fun signedIn(context: Context) {
        switching = false
        syncSoon(context)
    }

    fun syncSoon(context: Context, channel: String? = null) {
        val app = context.applicationContext
        io.launch {
            if (switching || NanoMuseCloud.signedIn.value != true || !ConversationSync.active(app)) return@launch
            if (session?.current() != true) ConversationSync.withStableChats {
                synchronized(this@ActivitySync) {
                    if (switching || NanoMuseCloud.signedIn.value != true || !ConversationSync.active(app)) return@synchronized
                    val token = NanoMuseCloud.apiKey(app) ?: return@synchronized
                    val owner = NanoMuseCloud.account(app)?.accountId?.takeIf { it.isNotBlank() } ?: return@synchronized
                    if (session?.current() != true) {
                        reset(app)
                        val bound = Session(app, owner, NanoMuseCloud.baseUrl(app), Hub.deviceId(app), token)
                        session = bound
                        changes.value = bound.journal.view(bound.scope, bound.device)
                    }
                }
            }
            if (channel != "goals") feedRequests.trySend(Unit)
            if (channel != "feed") goalRequests.trySend(Unit)
        }
    }

    fun written(posts: List<FeedPost>, localSession: String?) {
        val current = session ?: return
        if (current.journal.feedEpoch == null || posts.isEmpty()) return
        runCatching { current.update { it.append(current.scope, posts, localSession) } }
        feedRequests.trySend(Unit)
    }

    fun isShared(post: FeedPost): Boolean {
        val current = session ?: return false
        val ledger = current.journal
        val id = post.wireId(current.scope, ledger.feedEpoch ?: return false)
        return id in ledger.published || id in ledger.outgoing
    }

    fun removed(post: FeedPost) {
        val current = session ?: return
        val epoch = current.journal.feedEpoch ?: return
        val id = post.wireId(current.scope, epoch)
        runCatching {
            current.update { if (id in it.outgoing || id in it.published) it.remove(Origin(current.device, id), current.device) else it }
        }
        feedRequests.trySend(Unit)
    }

    fun goalsChanged() {
        if (session?.journal?.shareEpoch != null) goalRequests.trySend(Unit)
    }

    suspend fun delete(post: SharedPost) = withContext(Dispatchers.IO) {
        val s = checkNotNull(session)
        s.update {
            check(post.scope == s.scope && post.epoch == it.feedEpoch && post in changes.value.posts)
            it.remove(post.origin, s.device)
        }
        feedRequests.trySend(Unit)
        Unit
    }

    suspend fun setFeedEnabled(view: ActivityView, on: Boolean) = withContext(Dispatchers.IO) {
        val s = checkNotNull(session)
        val epoch = checkNotNull(view.feedEpoch)
        check(s.scope == view.scope)
        if (!on) {
            // Do not wait for the network mutex to stop collecting posts or for the next GET
            // to persist the withdrawal. A running upload may finish but cannot resume sharing.
            s.update { it.stopFeed(epoch) }
            feedRequests.trySend(Unit)
            return@withContext
        }
        feedLock.withLock {
            check(s.current() && s.feed?.epoch == epoch && s.journal.stoppingFeedEpoch == null)
            try {
                s.receive(s.api.switchFeed(true, epoch))
            } finally {
                feedRequests.trySend(Unit)
            }
        }
    }

    suspend fun setSharingGoals(view: ActivityView, on: Boolean) = withContext(Dispatchers.IO) {
        val s = checkNotNull(session)
        val epoch = checkNotNull(view.goalsEpoch)
        goalLock.withLock {
            check(s.current() && s.scope == view.scope && s.goals?.epoch == epoch)
            if (!on) s.update { it.copy(clearing = true) }
            try {
                if (on) s.receive(s.api.goals(null))
                check(s.goals?.enabled == true && s.goals?.epoch == epoch)
                s.publishGoals(optIn = on)
            } finally {
                goalRequests.trySend(Unit)
            }
        }
    }

    /** An explicit user tap for exactly the proposal shown. No offline approval outbox and no
     * replay against a newer plan, even on a timeout after the relay received the decision. */
    suspend fun decide(goal: SharedGoal, accept: Boolean) = withContext(Dispatchers.IO) {
        val s = checkNotNull(session)
        goalLock.withLock {
            try {
                val snapshot = checkNotNull(s.goals)
                check(s.current() && !AppAccess.locked.value && goal in snapshot.goals && goal.pending)
                s.api.decide(goal, accept)
                s.receive(snapshot.copy(goals = snapshot.goals.map {
                    if (it == goal) it.copy(decision = if (accept) "accept" else "reject") else it
                }))
            } finally {
                goalRequests.trySend(Unit)
            }
        }
    }
}
