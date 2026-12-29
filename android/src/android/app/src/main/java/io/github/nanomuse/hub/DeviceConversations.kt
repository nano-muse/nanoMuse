package io.github.nanomuse.hub

import android.content.Context
import io.github.nanomuse.cloud.NanoMuseCloud
import io.github.nanomuse.sync.RemoteDeviceRoute
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executor
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

/**
 * Only send() dispatches a turn. Reopening a chat can query but never dispatch it again.
 * [invoke] carries the hub's progress callback, so a turn can report that the target took
 * it without waiting for the whole run to finish.
 */
internal class DeviceConversations(
    private val devices: () -> List<Device>,
    private val load: () -> String,
    private val persist: (String) -> Unit,
    private val invoke: (String, String, JSONObject, ((JSONObject) -> Unit)?) -> JSONObject,
    private val sender: Executor = senders,
) {

    fun list(): List<JSONObject> = synchronized(lock) { deduplicateEmpty(read()) }

    fun draft(id: String): String = find(id).optString("draft")

    fun saveDraft(id: String, text: String) {
        update { rows ->
            rows.onEach { chat -> if (chat.getString("id") == id) chat.put("draft", text) }
        }
    }

    /** Clear only the submitted draft; edits made while the target works are newer data. */
    fun clearDraftIfUnchanged(id: String, submitted: String) {
        update { rows ->
            rows.onEach { chat ->
                if (chat.getString("id") == id && chat.optString("draft") == submitted) chat.put("draft", "")
            }
        }
    }

    /**
     * Open an existing usable conversation for [device] instead of minting duplicate empty entries
     * every time the user taps a device. Pass [forceNew] = true to explicitly mint a new chat.
     */
    fun openOrCreate(device: Device, forceNew: Boolean = false): JSONObject {
        if (devices().none { it.id == device.id }) throw HubException("not_found", "The device is no longer on this account")
        if (!forceNew) {
            val current = synchronized(lock) { deduplicateEmpty(read()) }
            val reusable = current.lastOrNull { row ->
                row.optString("device") == device.id &&
                    turns(row).none { !it.has("destination") && it.optString("error") == "context_lost" }
            }
            if (reusable != null) {
                reusable.put("name", device.name)
                reusable.put("kind", device.kind)
                update { rows ->
                    deduplicateEmpty(rows).onEach { row ->
                        if (row.optString("id") == reusable.optString("id")) {
                            row.put("name", device.name)
                            row.put("kind", device.kind)
                        }
                    }
                }
                return reusable
            }
        }
        val chat = JSONObject().put("id", UUID.randomUUID().toString()).put("device", device.id)
            .put("name", device.name).put("kind", device.kind).put("turns", JSONArray())
        update { deduplicateEmpty(it) + chat }
        return chat
    }

    fun delete(id: String) {
        update { rows -> rows.filterNot { it.optString("id") == id } }
    }

    fun create(device: Device): JSONObject {
        if (devices().none { it.id == device.id }) throw HubException("not_found", "The device is no longer on this account")
        val chat = JSONObject().put("id", UUID.randomUUID().toString()).put("device", device.id)
            .put("name", device.name).put("kind", device.kind).put("turns", JSONArray())
        update { it + chat }
        return chat
    }

    fun send(id: String, text: String): JSONObject {
        val chat = find(id)
        val route = RemoteDeviceRoute.resolve(text, devices())
        if (route == RemoteDeviceRoute.Ambiguous) throw HubException("usage", "More than one device has that name")
        val mention = route as? RemoteDeviceRoute.Selected
        val device = mention?.device?.id ?: chat.getString("device")
        val remoteConversation = if (mention == null) id else UUID.randomUUID().toString()
        requireDevice(device)
        val prompt = (mention?.text ?: text).trim()
        require(prompt.isNotBlank())
        val turn = UUID.randomUUID().toString()
        var first = false
        update { rows ->
            rows.onEach { chat ->
                if (chat.getString("id") == id) {
                    if (pending(chat) != null) throw HubException("busy", "Resolve the previous turn before sending another")
                    if (mention == null && turns(chat).any { !it.has("destination") && it.optString("error") == "context_lost" }) {
                        throw HubException("context_lost", "Start a new conversation on this device")
                    }
                    val turns = chat.getJSONArray("turns")
                    first = mention != null || turns(chat).all { it.has("destination") || it.optBoolean("rejectedBeforeAcceptance") }
                    val entry = JSONObject().put("id", turn).put("text", text.trim()).put("state", "unknown")
                    mention?.let {
                        entry.put("destination", JSONObject().put("id", device).put("name", it.device.name).put("conversation", remoteConversation))
                    }
                    turns.put(entry)
                }
            }
        }
        // The target answers `task` only when the whole turn is over, but it emits an
        // `accepted` event the moment it takes the prompt. Wait for that here, settle the
        // rest on a worker, and let the caller (the composer, the Stop button) go on.
        val accepted = CountDownLatch(1)
        val args = args(remoteConversation, turn).put("text", prompt).put("new_conversation", first).put("stream", true)
        sender.execute {
            try {
                val result = try {
                    call(device, "task", args, onEvent = { event ->
                        if (event.optString("stage") == "accepted" && event.optString("turn_id") == turn) {
                            try {
                                reconcile(id, turn, JSONObject().put("state", "accepted"))
                            } finally {
                                accepted.countDown()
                            }
                        }
                    })
                } catch (error: HubException) {
                    // A later transport error cannot undo an observed acceptance. Ask for
                    // the result by turn ID rather than recreating a bound conversation.
                    if (accepted.count != 0L && error.code in definiteFailures) {
                        val failure = JSONObject().put("state", "failed").put("error", error.code)
                        reconcile(id, turn, failure, rejectedBeforeAcceptance = true)
                    }
                    return@execute
                }
                reconcile(id, turn, result)
            } catch (_: Exception) {
                // The account changed or the store refused the write: the turn keeps its state
                // and refresh() reports whatever the target knows.
            } finally {
                accepted.countDown()
            }
        }
        // A refusal, a disconnect or a target that never says `accepted` releases the wait in
        // the worker; the cap only keeps a silent target from holding the composer hostage.
        accepted.await(ACCEPT_WAIT_MS, TimeUnit.MILLISECONDS)
        return find(id)
    }

    /**
     * Ask the target for the open turn's status. An offline target makes no call: the
     * locally stored row is returned instead, so a reply already saved on this phone
     * still shows before the next poll.
     */
    fun refresh(id: String): Pair<JSONObject, List<JSONObject>> {
        val chat = find(id)
        val entry = pending(chat) ?: return chat to emptyList()
        val turn = entry.getString("id")
        val device = target(chat, entry)
        if (devices().find { it.id == device }?.online != true) return chat to emptyList()
        requireDevice(device)
        val result = call(device, "task.status", args(conversation(chat, entry), turn))
        reconcile(id, turn, result)
        return find(id) to objects(result.optJSONArray("events"))
    }

    fun stop(id: String): Boolean {
        val chat = find(id)
        val turn = pending(chat) ?: return false
        return call(target(chat, turn), "stop", args(conversation(chat, turn), turn.getString("id"))).optBoolean("stopped")
    }

    fun approve(id: String, approvalId: String, allow: Boolean) {
        val chat = find(id)
        val turn = pending(chat) ?: return
        call(target(chat, turn), "approve", JSONObject().put("approval_id", approvalId).put("allow", allow))
    }

    private fun call(device: String, action: String, args: JSONObject, onEvent: ((JSONObject) -> Unit)? = null): JSONObject =
        invoke(device, action, args, onEvent)

    private fun find(id: String): JSONObject =
        synchronized(lock) { read() }.first { it.getString("id") == id }

    private fun requireDevice(id: String) {
        val target = devices().find { it.id == id }
        if (target?.online != true) throw HubException("device_offline", "The destination is offline")
        if ("task.status" !in target.actions) throw HubException("unknown_action", "The destination does not support persistent conversations")
    }

    private fun read(): List<JSONObject> = objects(JSONArray(load()))

    /** Collapse duplicate empty shells per device so repeated taps never clutter the sidebar. */
    private fun deduplicateEmpty(rows: List<JSONObject>): List<JSONObject> {
        val seenEmpty = HashSet<String>()
        val kept = ArrayList<JSONObject>(rows.size)
        for (i in rows.indices.reversed()) {
            val row = rows[i]
            val isEmpty = turns(row).isEmpty() && row.optString("draft").isBlank()
            if (isEmpty) {
                val dev = row.optString("device")
                if (!seenEmpty.add(dev)) continue
            }
            kept.add(row)
        }
        kept.reverse()
        return kept
    }

    private fun update(change: (List<JSONObject>) -> List<JSONObject>) = synchronized(lock) {
        val next = change(read())
        persist(JSONArray(next).toString())
    }

    private fun reconcile(id: String, turn: String, result: JSONObject, rejectedBeforeAcceptance: Boolean = false) {
        val state = result.optString("state")
        if (state !in states) return
        update { rows ->
            rows.onEach { chat ->
                if (chat.getString("id") == id) turns(chat).find { it.getString("id") == turn && unsettled(it) }?.let {
                    // A concurrent status poll can observe acceptance before the event arrives.
                    if (rejectedBeforeAcceptance && it.optString("state") == "accepted") return@let
                    it.put("state", state)
                    if (rejectedBeforeAcceptance) it.put("rejectedBeforeAcceptance", true)
                    if (result.has("text")) it.put("answer", result.optString("text"))
                    if (result.has("error")) it.put("error", result.optString("error"))
                }
            }
        }
    }

    companion object {
        fun open(context: Context, account: String): DeviceConversations {
            val app = context.applicationContext
            val prefs = app.getSharedPreferences("nanomuse_device_conversations", Context.MODE_PRIVATE)
            fun checkAccount() {
                check(account.isNotBlank() && NanoMuseCloud.account(app)?.accountId == account) { "The account changed" }
            }
            return DeviceConversations(
                devices = { Hub.others(app) },
                load = { checkAccount(); prefs.getString(account, "[]").orEmpty() },
                persist = { snapshot ->
                    checkAccount()
                    check(prefs.edit().putString(account, snapshot).commit()) { "Could not save the conversation" }
                },
                invoke = { device, action, args, onEvent ->
                    checkAccount()
                    Hub.call(device, action, args, timeoutMs = if (action == "task") 15 * 60_000L else 10_000L, onEvent = onEvent)
                },
            )
        }
        private val lock = Any()
        /** Turns settle off the caller's thread: the hub call outlives the send() that started it. */
        private val senders = Executors.newCachedThreadPool { r -> Thread(r, "device-turn").apply { isDaemon = true } }
        /** How long send() waits for the target's `accepted` before it returns anyway. */
        private const val ACCEPT_WAIT_MS = 15_000L
        private val definiteFailures = setOf("not_allowed", "denied", "usage", "no_model", "not_ready", "context_lost", "busy")
        private val states = setOf("unknown", "accepted", "completed", "failed", "cancelled", "interrupted")
        private fun args(id: String, turn: String) = JSONObject().put("conversation", id).put("turn_id", turn)
        private fun objects(array: JSONArray?): List<JSONObject> =
            if (array == null) emptyList() else List(array.length()) { array.getJSONObject(it) }
        fun turns(chat: JSONObject): List<JSONObject> = objects(chat.getJSONArray("turns"))
        fun pending(chat: JSONObject): JSONObject? = turns(chat).lastOrNull(::unsettled)
        fun target(chat: JSONObject, turn: JSONObject?): String =
            turn?.optJSONObject("destination")?.getString("id") ?: chat.getString("device")
        private fun conversation(chat: JSONObject, turn: JSONObject): String =
            turn.optJSONObject("destination")?.getString("conversation") ?: chat.getString("id")
        private fun unsettled(turn: JSONObject): Boolean = turn.optString("state") in setOf("unknown", "accepted")
    }
}
