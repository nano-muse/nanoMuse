package io.github.nanomuse.community

import android.content.Context
import android.os.SystemClock
import io.github.nanomuse.cloud.NanoMuseCloud
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch

/** A public, best-effort feed. No account token or conversation data is sent. */
object Announcements {
    private const val PREFS = "nm_official_announcements"
    private const val REFRESH_MILLIS = 15 * 60 * 1000L
    private val worker = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val fetch = AnnouncementFetch()
    private val mutable = MutableStateFlow(AnnouncementState())
    val state: StateFlow<AnnouncementState> = mutable
    private val inFlight = mutableSetOf<AnnouncementScope>()

    private fun prefs(context: Context) = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    @Synchronized
    fun refresh(context: Context, force: Boolean = false) {
        val app = context.applicationContext
        val selected = AnnouncementScope(
            NanoMuseCloud.baseUrl(app).trimEnd('/'),
            NanoMuseCloud.account(app)?.accountId.orEmpty(),
        )
        val saved = prefs(app)
        val prefix = selected.storageKey
        if (mutable.value.scope != selected) {
            val cached = saved.getString("$prefix.feed", null)
                ?.let { runCatching { AnnouncementParser.parse(it) }.getOrNull() }
            val wall = System.currentTimeMillis()
            val cachedAge = (wall - saved.getLong("$prefix.received", wall)).coerceAtLeast(0) / 1000
            mutable.value = AnnouncementState(
                scope = selected,
                items = cached?.items.orEmpty(),
                dismissed = saved.getStringSet("$prefix.dismissed", emptySet()).orEmpty().toSet(),
                clock = cached?.let { AnnouncementClock(it.serverTime + cachedAge, wall, SystemClock.elapsedRealtime()) },
            )
        }
        val now = System.currentTimeMillis()
        val previous = saved.getLong("$prefix.attempt", 0)
        if (selected in inFlight || (!force && now - previous in 0 until REFRESH_MILLIS)) return
        inFlight.add(selected)
        saved.edit().putLong("$prefix.attempt", now).apply()
        mutable.value = mutable.value.copy(loading = true, failed = false)
        worker.launch {
            val result = runCatching { fetch.get(selected.relay) }.getOrNull()
            complete(app, selected, result)
        }
    }

    @Synchronized
    private fun complete(context: Context, selected: AnnouncementScope, result: Pair<String, AnnouncementFeed>?) {
        inFlight.remove(selected)
        val wall = System.currentTimeMillis()
        if (result != null) prefs(context).edit().putString("${selected.storageKey}.feed", result.first)
            .putLong("${selected.storageKey}.received", wall).apply()
        mutable.value = mutable.value.received(selected, result?.second?.items,
            result?.let { AnnouncementClock(it.second.serverTime, wall, SystemClock.elapsedRealtime()) })
    }

    @Synchronized
    fun dismiss(context: Context, selected: AnnouncementScope, item: Announcement) {
        if (mutable.value.scope != selected || item !in mutable.value.items) return
        val dismissed = mutable.value.dismissed + item.dismissalKey
        prefs(context).edit().putStringSet("${selected.storageKey}.dismissed", dismissed).apply()
        mutable.value = mutable.value.copy(dismissed = dismissed)
    }
}
