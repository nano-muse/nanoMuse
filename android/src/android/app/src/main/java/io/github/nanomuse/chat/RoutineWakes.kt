package io.github.nanomuse.chat

import android.content.Context
import io.github.nanomuse.cloud.Provenance
import io.github.nanomuse.feed.FeedFlow
import io.github.nanomuse.goals.GoalStore
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * A routine's turn is not the person's words. When a scheduled task fires (the feed's daily
 * routine, a goal check-in, a routine the person set up), its prompt goes into the conversation
 * as a user turn, since that is how a turn starts; the chat shows that row as one quiet line
 * ("Routine · Morning brief · 08:00") instead of a bubble in the person's voice, and the model
 * is told, for that one turn, that nobody typed it, so it opens the way an assistant does who
 * comes to you with the thing done.
 *
 * Bind the label directly to the saved user row of the accepted turn. A failed or busy
 * dispatch must never leave a pending label for the next message in that conversation.
 */
object RoutineWakes {
    data class Wake(val label: String, val at: Long) {
        /** "08:00", in the phone's clock. */
        val time: String get() = SimpleDateFormat("HH:mm", Locale.getDefault()).format(Date(at))
    }

    private const val PREFS = "nanomuse"
    private const val KEY = "routines.wakes"
    private const val KEEP = 400

    private val lock = Any()
    private val _wakes = MutableStateFlow<Map<String, Wake>>(emptyMap())
    /** Persisted user row id → the routine that sent it. */
    val wakes: StateFlow<Map<String, Wake>> = _wakes

    fun init(context: Context) {
        synchronized(lock) { _wakes.value = load(context.applicationContext) }
    }

    /** Return the framing to the caller, never leave it in the session for a later turn. */
    fun record(context: Context, messageId: String, label: String): String {
        val wake = Wake(label.trim().take(60), System.currentTimeMillis())
        synchronized(lock) {
            val next = LinkedHashMap(_wakes.value)
            next[messageId] = wake
            while (next.size > KEEP) next.remove(next.keys.first())
            _wakes.value = next
            save(context.applicationContext, next)
        }
        return framing(wake)
    }

    /** Which routine fires in [sessionId], in the relay's words: the feed's, a goal's, else a task the person scheduled. */
    fun runKind(context: Context, sessionId: String): String = runCatching {
        when {
            FeedFlow.isFeedSession(context, sessionId) -> Provenance.RUN_FEED
            GoalStore.get(context).forSession(sessionId) != null -> Provenance.RUN_GOAL
            else -> Provenance.RUN_SCHEDULE
        }
    }.getOrDefault(Provenance.RUN_SCHEDULE)

    fun wakeFor(messageId: String): Wake? = _wakes.value[messageId]

    /** What the model is told for this one turn (not shown to the person; English like the rest of the system prompt). */
    private fun framing(wake: Wake): String = buildString {
        appendLine("## This turn is a routine's, not a message the person typed (nanoMuse)")
        append("The routine \"${wake.label}\" they set up fired at ${wake.time} and sent the next message on their behalf. ")
        append("Do what it asks, then write to them as the one who brings it up: open with the result or the point itself, ")
        append("do not thank them for asking or say \"as requested\", and keep it as short as the task allows. ")
        append("If something needs their say before you can act, ask plainly.")
    }

    private fun load(context: Context): Map<String, Wake> {
        val raw = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(KEY, null) ?: return emptyMap()
        return runCatching {
            val o = JSONObject(raw)
            val out = LinkedHashMap<String, Wake>()
            for (id in o.keys()) {
                val w = o.optJSONObject(id) ?: continue
                out[id] = Wake(w.optString("label"), w.optLong("at"))
            }
            out
        }.getOrDefault(emptyMap())
    }

    private fun save(context: Context, map: Map<String, Wake>) {
        val o = JSONObject()
        for ((id, w) in map) o.put(id, JSONObject().put("label", w.label).put("at", w.at))
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putString(KEY, o.toString()).apply()
    }
}
