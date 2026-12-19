package io.github.nanomuse.ui.chat

import com.openminis.app.ui.chat.AssistantBlock
import com.openminis.app.ui.chat.ChatMessage
import com.openminis.app.ui.chat.FlatChatItem
import com.openminis.app.ui.chat.buildFlatChatItems
import java.time.Instant
import java.time.ZoneId
import java.util.Locale
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class MessageTimesTest {
    private val now = Instant.parse("2026-12-18T12:11:03Z").toEpochMilli()

    @Test fun relativeTimesRespectTheBoundariesAndUnknowns() {
        assertNull(messageTimeStyle(null, now, false))
        assertNull(messageTimeStyle(0L, now, true))
        assertEquals(MessageTimeStyle.NOW, messageTimeStyle(now + 50_000, now, false))
        assertEquals(MessageTimeStyle.NOW, messageTimeStyle(now - 59_999, now, false))
        assertEquals(MessageTimeStyle.RECENT, messageTimeStyle(now - 60_000, now, false))
        assertEquals(MessageTimeStyle.RECENT, messageTimeStyle(now - 3 * 86_400_000L, now, false))
        assertEquals(MessageTimeStyle.DATE, messageTimeStyle(now - 7 * 86_400_000L, now, false))
        assertEquals(MessageTimeStyle.DATE, messageTimeStyle(now + 86_400_000L, now, false))
        assertEquals(MessageTimeStyle.EXACT, messageTimeStyle(now, now, true))
    }

    @Test fun expandedTimeShowsTheCorrectZoneAndOffsetForTheMessage() {
        val zone = ZoneId.of("America/New_York")
        assertEquals("2026-12-18 07:11", absoluteMessageTime(now, false, zone, Locale.US))
        assertEquals(
            "2026-12-18 07:11:03 America/New_York (-05:00)",
            absoluteMessageTime(now, true, zone, Locale.US),
        )
    }

    @Test fun oneTimestampForANonStreamingReplyWithMultipleBlocks() {
        val reply = ChatMessage(
            "reply", "assistant", "", createdAt = now,
            toolBlocks = listOf(
                AssistantBlock("1", "text", content = "First"),
                AssistantBlock("2", "tool_use"),
                AssistantBlock("3", "text", content = "Last"),
            ),
        )
        fun footers(message: ChatMessage) = buildFlatChatItems(listOf(message))
            .filterIsInstance<FlatChatItem.NanoMuseThumbs>()
        assertEquals(now, footers(reply).single().createdAt)
        assertTrue(footers(reply.copy(isStreaming = true)).isEmpty())
        assertNull(footers(ChatMessage("intro", "assistant", "Welcome")).single().createdAt)
        val sent = ChatMessage("sent", "user", "Hello", createdAt = now)
        val bubble = buildFlatChatItems(listOf(sent)).single() as FlatChatItem.UserBubble
        assertEquals(now, bubble.message.createdAt)
    }
}
