package io.github.nanomuse.ui.chat

import org.junit.Assert.assertEquals
import org.junit.Test

class ChatOverflowMenuOrderTest {
    @Test
    fun `blank input yields factory default order`() {
        assertEquals(ChatOverflowMenuOrderStore.defaultOrder, ChatOverflowMenuOrderStore.parse(null))
        assertEquals(ChatOverflowMenuOrderStore.defaultOrder, ChatOverflowMenuOrderStore.parse("   "))
    }

    @Test
    fun `persisted custom order preserves user ordering and appends new items`() {
        val parsed = ChatOverflowMenuOrderStore.parse("COMPACT_NOW, NEW_CHAT, UNKNOWN_ITEM, NEW_CHAT")
        assertEquals(ChatMenuItemId.COMPACT_NOW, parsed[0])
        assertEquals(ChatMenuItemId.NEW_CHAT, parsed[1])
        assertEquals(ChatOverflowMenuOrderStore.defaultOrder.size, parsed.size)
        assertEquals(ChatOverflowMenuOrderStore.defaultOrder.toSet(), parsed.toSet())
    }
}
