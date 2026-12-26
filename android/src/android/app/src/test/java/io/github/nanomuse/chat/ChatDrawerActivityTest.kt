package io.github.nanomuse.chat

import com.openminis.app.service.SessionActivityTracker
import io.github.nanomuse.goals.Goal
import io.github.nanomuse.sync.WorkingPresence
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ChatDrawerActivityTest {

    private val now = 1_700_000_000L

    @Test
    fun `idle session returns IDLE with no detail or remote device`() {
        val result = resolveChatRowActivity(
            sessionId = "s1",
            protectedSessions = emptySet(),
            localWaitingSessions = emptySet(),
            localActiveSessions = emptySet(),
            localSessionTools = emptyMap(),
            remoteWorking = emptyMap(),
            nowSeconds = now,
        )
        assertEquals(ChatRowActivity.Idle, result)
    }

    @Test
    fun `null or blank session returns IDLE`() {
        val result = resolveChatRowActivity(
            sessionId = "   ",
            protectedSessions = emptySet(),
            localWaitingSessions = setOf("s1"),
            localActiveSessions = setOf("s1"),
            localSessionTools = emptyMap(),
            remoteWorking = emptyMap(),
            nowSeconds = now,
        )
        assertEquals(ChatRowActivity.Idle, result)
    }

    @Test
    fun `local approval wait takes priority over active run and remote presence`() {
        val remote = WorkingPresence(
            cid = "c1",
            from = "pc-1",
            deviceName = "MacBook",
            at = now - 5,
            state = WorkingPresence.STATE_WORKING,
            detail = "Running tests",
        )
        val result = resolveChatRowActivity(
            sessionId = "s1",
            protectedSessions = emptySet(),
            localWaitingSessions = setOf("s1"),
            localActiveSessions = setOf("s1"),
            localSessionTools = mapOf(
                "s1" to SessionActivityTracker.SessionToolActivity(
                    toolName = "shell_execute",
                    toolTitle = "  Delete   build cache\n",
                    isRunning = true,
                ),
            ),
            remoteWorking = mapOf("s1" to remote),
            nowSeconds = now,
        )
        assertEquals(ChatActivityKind.NEEDS_APPROVAL, result.kind)
        assertEquals("Delete build cache", result.stepDetail)
        assertNull(result.remoteDeviceName)
    }

    @Test
    fun `remote waiting presence surfaces NEEDS_APPROVAL with device name and step`() {
        val remote = WorkingPresence(
            cid = "c1",
            from = "pc-1",
            deviceName = "Desk",
            at = now - 30,
            state = WorkingPresence.STATE_WAITING,
            detail = "Approve payment",
        )
        val result = resolveChatRowActivity(
            sessionId = "s1",
            protectedSessions = emptySet(),
            localWaitingSessions = emptySet(),
            localActiveSessions = emptySet(),
            localSessionTools = emptyMap(),
            remoteWorking = mapOf("s1" to remote),
            nowSeconds = now,
        )
        assertEquals(ChatActivityKind.NEEDS_APPROVAL, result.kind)
        assertEquals("Approve payment", result.stepDetail)
        assertEquals("Desk", result.remoteDeviceName)
    }

    @Test
    fun `local active run prefers toolTitle and falls back to formatted toolName`() {
        val withTitle = resolveChatRowActivity(
            sessionId = "s1",
            protectedSessions = emptySet(),
            localWaitingSessions = emptySet(),
            localActiveSessions = setOf("s1"),
            localSessionTools = mapOf(
                "s1" to SessionActivityTracker.SessionToolActivity(
                    toolName = "browser_use",
                    toolTitle = "Searching 12306…",
                    isRunning = true,
                ),
            ),
            remoteWorking = emptyMap(),
            nowSeconds = now,
        )
        assertEquals(ChatActivityKind.WORKING, withTitle.kind)
        assertEquals("Searching 12306…", withTitle.stepDetail)
        assertNull(withTitle.remoteDeviceName)

        val fallbackName = resolveChatRowActivity(
            sessionId = "s2",
            protectedSessions = emptySet(),
            localWaitingSessions = emptySet(),
            localActiveSessions = setOf("s2"),
            localSessionTools = mapOf(
                "s2" to SessionActivityTracker.SessionToolActivity(
                    toolName = "shell_execute",
                    toolTitle = null,
                    isRunning = true,
                ),
            ),
            remoteWorking = emptyMap(),
            nowSeconds = now,
        )
        assertEquals(ChatActivityKind.WORKING, fallbackName.kind)
        assertEquals("shell execute", fallbackName.stepDetail)
    }

    @Test
    fun `local active run between tools retains lastToolTitle`() {
        val result = resolveChatRowActivity(
            sessionId = "s1",
            protectedSessions = emptySet(),
            localWaitingSessions = emptySet(),
            localActiveSessions = setOf("s1"),
            localSessionTools = mapOf(
                "s1" to SessionActivityTracker.SessionToolActivity(
                    toolName = null,
                    toolTitle = null,
                    isRunning = false,
                    lastToolTitle = "Read project notes",
                ),
            ),
            remoteWorking = emptyMap(),
            nowSeconds = now,
        )
        assertEquals(ChatActivityKind.WORKING, result.kind)
        assertEquals("Read project notes", result.stepDetail)
    }

    @Test
    fun `remote working presence surfaces WORKING while live and clears after TTL`() {
        val fresh = WorkingPresence(
            cid = "c1",
            from = "pc-1",
            deviceName = "Workstation",
            at = now - 60,
            state = WorkingPresence.STATE_WORKING,
            detail = "Compiling release",
        )
        val liveResult = resolveChatRowActivity(
            sessionId = "s1",
            protectedSessions = emptySet(),
            localWaitingSessions = emptySet(),
            localActiveSessions = emptySet(),
            localSessionTools = emptyMap(),
            remoteWorking = mapOf("s1" to fresh),
            nowSeconds = now,
        )
        assertEquals(ChatActivityKind.WORKING, liveResult.kind)
        assertEquals("Compiling release", liveResult.stepDetail)
        assertEquals("Workstation", liveResult.remoteDeviceName)

        val expired = fresh.copy(at = now - WorkingPresence.TTL_SECONDS - 1)
        val expiredResult = resolveChatRowActivity(
            sessionId = "s1",
            protectedSessions = emptySet(),
            localWaitingSessions = emptySet(),
            localActiveSessions = emptySet(),
            localSessionTools = emptyMap(),
            remoteWorking = mapOf("s1" to expired),
            nowSeconds = now,
        )
        assertEquals(ChatRowActivity.Idle, expiredResult)
    }

    @Test
    fun `protecting a running chat hides current and previous steps while keeping approval status`() {
        val active = setOf("chat")
        val tool = SessionActivityTracker.SessionToolActivity(
            toolName = "browser_use", toolTitle = "Open calendar", isRunning = true, lastToolTitle = "Read notes",
        )
        fun row(protected: Set<String>, waiting: Boolean, running: Boolean, activeTurn: Boolean = true) =
            resolveChatRowActivity(
                sessionId = "chat",
                protectedSessions = protected,
                localWaitingSessions = if (waiting) active else emptySet(),
                localActiveSessions = if (activeTurn) active else emptySet(),
                localSessionTools = mapOf("chat" to tool.copy(isRunning = running)),
                remoteWorking = emptyMap(),
                nowSeconds = now,
            )

        assertEquals("Open calendar", row(emptySet(), waiting = false, running = true).stepDetail)
        assertEquals(ChatRowActivity(ChatActivityKind.WORKING), row(active, waiting = false, running = true))
        assertEquals(ChatRowActivity(ChatActivityKind.NEEDS_APPROVAL), row(active, waiting = true, running = true))
        assertEquals(ChatRowActivity(ChatActivityKind.WORKING), row(active, waiting = false, running = false))
        assertEquals("Read notes", row(emptySet(), waiting = false, running = false).stepDetail)
        // An approval still pending after the turn must not show the finished turn's step.
        assertEquals(
            ChatRowActivity(ChatActivityKind.NEEDS_APPROVAL),
            row(emptySet(), waiting = true, running = false, activeTurn = false),
        )
        assertEquals(ChatRowActivity.Idle, row(active, waiting = false, running = false, activeTurn = false))
    }

    @Test
    fun `protected chats and goals hide remote device and step until protection is removed`() {
        val goals = listOf(Goal(title = "Plan", sessionId = "goal", sourceSessionId = "source"))
        val remote = WorkingPresence("c1", "pc", "Desk", now, detail = "Review notes")
        fun row(protected: Set<String>, presence: WorkingPresence, time: Long = now) = resolveChatRowActivity(
            sessionId = "goal",
            protectedSessions = protectedDrawerSessions(protected, goals),
            localWaitingSessions = emptySet(),
            localActiveSessions = emptySet(),
            localSessionTools = emptyMap(),
            remoteWorking = mapOf("goal" to presence),
            nowSeconds = time,
        )

        val waiting = remote.copy(state = WorkingPresence.STATE_WAITING)
        for (id in listOf("goal", "source")) {
            assertEquals(ChatRowActivity(ChatActivityKind.WORKING), row(setOf(id), remote))
            assertEquals(ChatRowActivity(ChatActivityKind.NEEDS_APPROVAL), row(setOf(id), waiting))
            assertEquals(ChatRowActivity.Idle, row(setOf(id), waiting, now + WorkingPresence.TTL_SECONDS))
        }
        assertEquals(ChatRowActivity(ChatActivityKind.NEEDS_APPROVAL, "Review notes", "Desk"), row(emptySet(), waiting))
        assertEquals(ChatRowActivity(ChatActivityKind.WORKING, "Review notes", "Desk"), row(setOf("other"), remote))
    }

    @Test
    fun `sortSideChatsByActivity floats approval waits above pinned and recent chats`() {
        data class Row(val id: String, val pinnedAt: Long?, val updatedAt: Long)

        val rows = listOf(
            Row("recent", pinnedAt = null, updatedAt = 300L),
            Row("pinned", pinnedAt = 500L, updatedAt = 100L),
            Row("waiting-old", pinnedAt = null, updatedAt = 50L),
            Row("waiting-pinned", pinnedAt = 200L, updatedAt = 10L),
            Row("working", pinnedAt = null, updatedAt = 250L),
        )
        val activities = mapOf(
            "waiting-old" to ChatRowActivity(ChatActivityKind.NEEDS_APPROVAL),
            "waiting-pinned" to ChatRowActivity(ChatActivityKind.NEEDS_APPROVAL),
            "working" to ChatRowActivity(ChatActivityKind.WORKING, stepDetail = "Running shell"),
        )

        val sorted = sortSideChatsByActivity(
            items = rows,
            idOf = { it.id },
            pinnedAtOf = { it.pinnedAt },
            updatedAtOf = { it.updatedAt },
            activityOf = { activities[it] ?: ChatRowActivity.Idle },
        )

        assertEquals(
            listOf("waiting-pinned", "waiting-old", "pinned", "recent", "working"),
            sorted.map { it.id },
        )
    }
}
