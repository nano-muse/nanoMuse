package io.github.nanomuse.ui.cloud

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class DeviceChatDraftTest {
    @Test fun aLateDraftLoadDoesNotReplaceNewTyping() {
        val draft = DeviceChatDraft()
        draft.edit("Typed before loading finished")
        draft.load("The saved draft")
        assertEquals("Typed before loading finished", draft.text)
    }

    @Test fun aLateDraftLoadStillFillsAnUntouchedComposer() {
        val draft = DeviceChatDraft()
        draft.load("The saved draft")
        assertEquals("The saved draft", draft.text)
        assertEquals("The saved draft", draft.flushOnClose())
    }

    @Test fun closingFlushesTheLastEditEvenBeforeTheDebounce() {
        val draft = DeviceChatDraft()
        draft.load("The saved draft")
        draft.edit("The last edit")
        assertEquals("The last edit", draft.flushOnClose())
    }

    @Test fun closingNeverWritesTheBlankFieldBeforeTheDraftArrives() {
        val draft = DeviceChatDraft()
        assertNull(draft.flushOnClose())
        draft.edit("New typing")
        assertEquals("New typing", draft.flushOnClose())
    }

    @Test fun aFailedSendRestoresThePromptUnlessSomethingNewerWasTyped() {
        val draft = DeviceChatDraft()
        draft.edit("First prompt")
        draft.clearSubmitted()
        draft.restore("First prompt")
        assertEquals("First prompt", draft.text)

        draft.clearSubmitted()
        draft.edit("Newer prompt")
        draft.restore("First prompt")
        assertEquals("Newer prompt", draft.text)
    }

    @Test fun aSendDoesNotSaveItsTemporaryBlankOrUndoAnExplicitClear() {
        val draft = DeviceChatDraft()
        draft.load("First prompt")
        draft.clearSubmitted()
        assertNull(draft.flushOnClose())
        draft.edit("A follow-up")
        draft.edit("")
        draft.restore("First prompt")
        assertEquals("", draft.text)
        assertEquals("", draft.flushOnClose())
    }
}
