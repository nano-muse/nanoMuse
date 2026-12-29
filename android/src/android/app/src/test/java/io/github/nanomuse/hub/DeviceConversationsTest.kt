package io.github.nanomuse.hub

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class DeviceConversationsTest {
    @Test fun clearingASubmittedDraftPreservesAnEditMadeDuringTheRemoteRun() {
        var disk = "[]"
        val desk = Device("desk", "Desk", "computer", "", "", true, listOf("task.status"), 0)
        lateinit var service: DeviceConversations
        lateinit var chat: String
        fun reopen() = DeviceConversations(
            devices = { listOf(desk) }, load = { disk }, persist = { disk = it },
            invoke = { _, _, _, _ ->
                service.saveDraft(chat, "A follow-up written while waiting")
                JSONObject().put("state", "completed").put("text", "Done")
            },
        )
        service = reopen()
        chat = service.create(desk).getString("id")
        service.saveDraft(chat, "Submitted prompt")
        service.send(chat, "Submitted prompt")
        service.clearDraftIfUnchanged(chat, "Submitted prompt")
        assertEquals("A follow-up written while waiting", reopen().draft(chat))
    }

    @Test fun clearingAnUnchangedSubmittedDraftDoesNotTouchAnotherConversation() {
        var disk = "[]"
        val desk = Device("desk", "Desk", "computer", "", "", true, listOf("task.status"), 0)
        val service = DeviceConversations(
            devices = { listOf(desk) }, load = { disk }, persist = { disk = it },
            invoke = { _, _, _, _ -> error("Saving a draft must not dispatch") },
        )
        val first = service.create(desk).getString("id")
        val second = service.create(desk).getString("id")
        service.saveDraft(first, "Submitted prompt")
        service.saveDraft(second, "Other draft")
        service.clearDraftIfUnchanged(first, "Submitted prompt")
        assertEquals("", service.draft(first))
        assertEquals("Other draft", service.draft(second))
    }

    @Test fun recoveringAnUncertainTurnOnlyQueriesTheOriginalTarget() {
        var disk = "[]"
        val actions = mutableListOf<String>()
        val desk = Device("desk", "Desk", "computer", "", "", true, listOf("task", "task.status"), 0)
        var sent: JSONObject? = null
        var savedAtDispatch: String? = null
        fun reopen() = DeviceConversations(
            devices = { listOf(desk) },
            load = { disk },
            persist = { disk = it },
            invoke = { target, action, args, _ ->
                assertEquals(desk.id, target)
                actions.add(action)
                if (action == "task") {
                    sent = args
                    savedAtDispatch = JSONArray(disk).getJSONObject(0).getJSONArray("turns").getJSONObject(0).getString("id")
                    throw HubException("disconnected", "connection lost")
                }
                assertEquals(sent?.getString("turn_id"), args.getString("turn_id"))
                assertEquals(sent?.getString("conversation"), args.getString("conversation"))
                JSONObject().put("state", "completed").put("text", "recovered answer")
            },
        )
        val chat = reopen().create(desk).getString("id")
        val uncertain = reopen().send(chat, "run once")
        assertEquals(sent?.getString("turn_id"), savedAtDispatch)
        assertEquals("unknown", DeviceConversations.pending(uncertain)?.getString("state"))
        val recovered = DeviceConversations.turns(reopen().refresh(chat).first)
        assertEquals(1, recovered.size)
        assertEquals("recovered answer", recovered.single().getString("answer"))
        reopen().refresh(chat)
        assertEquals(listOf("task", "task.status"), actions)
    }

    @Test fun aRejectedFirstTurnCanBeSentAfterCorrectingTheSetup() {
        for (rejection in listOf("no_model", "not_ready", "denied", "not_allowed", "busy", "usage")) {
            var disk = "[]"
            val calls = mutableListOf<JSONObject>()
            val desk = Device("desk", "Desk", "computer", "", "", true, listOf("task.status"), 0)
            fun reopen() = DeviceConversations(
                devices = { listOf(desk) }, load = { disk }, persist = { disk = it },
                invoke = { _, _, args, _ ->
                    calls.add(args)
                    if (calls.size == 1) throw HubException(rejection, "correct the setup first")
                    assertTrue(args.getBoolean("new_conversation"))
                    JSONObject().put("state", "completed").put("text", "ready")
                },
            )
            val chat = reopen().create(desk).getString("id")
            assertEquals(rejection, DeviceConversations.turns(reopen().send(chat, "first"))[0].getString("error"))
            val retried = DeviceConversations.turns(reopen().send(chat, "try again"))[1]
            assertEquals("completed", retried.getString("state"))
            assertEquals("ready", retried.getString("answer"))
            assertNotEquals(calls[0].getString("turn_id"), calls[1].getString("turn_id"))
            assertEquals(calls[0].getString("conversation"), calls[1].getString("conversation"))
        }
    }

    @Test fun aLateErrorAfterAcceptanceStillRequiresStatusForThatTurn() {
        var disk = "[]"
        val desk = Device("desk", "Desk", "computer", "", "", true, listOf("task.status"), 0)
        val calls = mutableListOf<String>()
        val service = DeviceConversations(
            devices = { listOf(desk) }, load = { disk }, persist = { disk = it },
            sender = { it.run() },
            invoke = { _, action, args, onEvent ->
                calls += action
                if (action == "task") {
                    onEvent?.invoke(JSONObject().put("stage", "accepted").put("turn_id", args.getString("turn_id")))
                    throw HubException("busy", "late error")
                }
                JSONObject().put("state", "completed").put("text", "Done")
            },
        )
        val id = service.create(desk).getString("id")
        assertEquals("accepted", DeviceConversations.pending(service.send(id, "hello"))?.getString("state"))
        assertEquals("Done", DeviceConversations.turns(service.refresh(id).first).single().getString("answer"))
        assertEquals(listOf("task", "task.status"), calls)
    }

    @Test fun aStoreFailureWhileSavingTheRejectionDoesNotEscapeTheWorker() {
        var disk = "[]"
        var writable = true
        val desk = Device("desk", "Desk", "computer", "", "", true, listOf("task.status"), 0)
        val service = DeviceConversations(
            devices = { listOf(desk) }, load = { disk },
            persist = {
                check(writable) { "Could not save the rejection" }
                disk = it
            },
            sender = { it.run() },
            invoke = { _, _, _, onEvent ->
                onEvent?.invoke(JSONObject().put("stage", "accepted").put("turn_id", "another-turn"))
                writable = false
                throw HubException("denied", "not accepted")
            },
        )
        val id = service.create(desk).getString("id")
        assertEquals("unknown", DeviceConversations.pending(service.send(id, "hello"))?.getString("state"))
    }

    @Test fun aFailedAcceptedTurnCannotRecreateItsMissingContext() {
        for (state in listOf("failed", "cancelled", "interrupted")) {
            var disk = "[]"
            val calls = mutableListOf<JSONObject>()
            val desk = Device("desk", "Desk", "computer", "", "", true, listOf("task.status"), 0)
            val service = DeviceConversations(
                devices = { listOf(desk) }, load = { disk }, persist = { disk = it },
                invoke = { _, _, args, _ ->
                    calls.add(args)
                    if (calls.size == 1) JSONObject().put("state", state).put("error", "no_model")
                    else {
                        assertFalse(args.getBoolean("new_conversation"))
                        throw HubException("context_lost", "the saved context disappeared")
                    }
                },
            )
            val chat = service.create(desk).getString("id")
            service.send(chat, "first")
            assertEquals("context_lost", DeviceConversations.turns(service.send(chat, "follow up"))[1].getString("error"))
            try {
                service.send(chat, "another follow-up")
                fail("a lost context cannot be recreated")
            } catch (error: HubException) {
                assertEquals("context_lost", error.code)
            }
            assertEquals(2, calls.size)
        }
    }

    @Test fun anOfflineDestinationKeepsItsDraftWithoutDispatching() {
        var disk = "[]"
        var desk = Device("desk", "Desk", "computer", "", "", false, listOf("task", "task.status"), 0)
        val actions = mutableListOf<String>()
        fun reopen() = DeviceConversations(
            devices = { listOf(desk) }, load = { disk }, persist = { disk = it },
            invoke = { _, action, _, _ -> actions += action; JSONObject().put("state", "completed") },
        )
        val id = reopen().create(desk).getString("id")
        reopen().saveDraft(id, "keep this while the desktop is offline")

        val error = runCatching { reopen().send(id, "keep this while the desktop is offline") }.exceptionOrNull()

        assertEquals("device_offline", (error as HubException).code)
        assertTrue(actions.isEmpty())
        assertEquals("keep this while the desktop is offline", reopen().draft(id))
    }

    @Test fun boundConversationsKeepTheirStableDeviceAndSeparateRemoteContexts() {
        var disk = "[]"
        var desk = Device("desk-stable", "Office", "computer", "", "", true, listOf("task", "task.status"), 0)
        val sent = mutableListOf<Pair<String, JSONObject>>()
        val service = DeviceConversations(
            devices = { listOf(desk) }, load = { disk }, persist = { disk = it },
            invoke = { target, action, args, _ ->
                assertEquals("desk-stable", target)
                assertEquals("task", action)
                sent += target to args
                JSONObject().put("state", "completed").put("text", "answer")
            },
        )
        val a = service.create(desk).getString("id")
        val b = service.create(desk).getString("id")
        desk = desk.copy(name = "Renamed Office")

        service.send(a, "context A")
        service.send(b, "context B")

        assertEquals("desk-stable", service.list().first { it.getString("id") == a }.getString("device"))
        assertEquals(setOf(a, b), sent.map { it.second.getString("conversation") }.toSet())
        assertNotEquals(sent[0].second.getString("conversation"), sent[1].second.getString("conversation"))
    }

    @Test fun sendingReturnsOnAcceptanceAndTheAnswerSettlesInTheBackground() {
        val disk = java.util.concurrent.atomic.AtomicReference("[]")
        val desk = Device("desk", "Desk", "computer", "", "", true, listOf("task", "task.status"), 0)
        val finish = java.util.concurrent.CountDownLatch(1)
        val service = DeviceConversations(
            devices = { listOf(desk) }, load = { disk.get() }, persist = { disk.set(it) },
            invoke = { _, action, args, onEvent ->
                assertEquals("task", action)
                onEvent?.invoke(JSONObject().put("stage", "accepted").put("turn_id", args.getString("turn_id")))
                assertTrue(finish.await(5, java.util.concurrent.TimeUnit.SECONDS))
                JSONObject().put("state", "completed").put("text", "Done")
            },
        )
        val chat = service.create(desk).getString("id")

        val accepted = service.send(chat, "hello")
        assertEquals("accepted", DeviceConversations.pending(accepted)?.getString("state"))
        assertEquals("hello", DeviceConversations.turns(accepted).single().getString("text"))

        finish.countDown()
        val deadline = System.currentTimeMillis() + 5_000
        fun settled() = DeviceConversations.turns(service.list().single()).single()
        while (settled().optString("answer") != "Done" && System.currentTimeMillis() < deadline) Thread.sleep(20)
        assertEquals("completed", settled().getString("state"))
        assertEquals("Done", settled().getString("answer"))
    }


    @Test fun aLocallySavedReplyStillShowsWhenTheDestinationGoesOfflineBeforeTheNextPoll() {
        val disk = java.util.concurrent.atomic.AtomicReference("[]")
        var desk = Device("desk", "Desk", "computer", "", "", true, listOf("task", "task.status"), 0)
        val finish = java.util.concurrent.CountDownLatch(1)
        val service = DeviceConversations(
            devices = { listOf(desk) }, load = { disk.get() }, persist = { disk.set(it) },
            invoke = { _, action, args, onEvent ->
                assertEquals("task", action)
                onEvent?.invoke(JSONObject().put("stage", "accepted").put("turn_id", args.getString("turn_id")))
                assertTrue(finish.await(5, java.util.concurrent.TimeUnit.SECONDS))
                JSONObject().put("state", "completed").put("text", "Saved reply")
            },
        )
        val chat = service.create(desk).getString("id")
        assertEquals("accepted", DeviceConversations.pending(service.send(chat, "hello"))?.getString("state"))

        // The turn finishes and is saved on this phone after the target dropped, before
        // the chat's next progress poll could have asked it.
        desk = desk.copy(online = false)
        finish.countDown()
        val deadline = System.currentTimeMillis() + 5_000
        fun saved() = DeviceConversations.turns(service.list().single()).single()
        while (saved().optString("answer") != "Saved reply" && System.currentTimeMillis() < deadline) Thread.sleep(20)
        assertEquals("Saved reply", saved().getString("answer"))

        val (row, events) = service.refresh(chat)
        assertEquals("completed", DeviceConversations.turns(row).single().getString("state"))
        assertEquals("Saved reply", DeviceConversations.turns(row).single().getString("answer"))
        assertTrue(events.isEmpty())
    }

}
