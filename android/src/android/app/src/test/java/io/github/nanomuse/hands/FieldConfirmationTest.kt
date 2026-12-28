package io.github.nanomuse.hands

import org.junit.Assert.assertEquals
import org.junit.Test

class FieldConfirmationTest {
    @Test fun acceptsDelayedTextWithoutRepeatingTheAction() {
        var waits = 0
        val values = listOf("", "", "文本")
        assertEquals(FieldConfirmation.MATCH, awaitFieldConfirmation("文本", { waits++ }) { values[waits] })
        assertEquals(2, waits)
        assertEquals(FieldConfirmation.MATCH, awaitFieldConfirmation("", { error("immediate") }) { "" })
    }

    @Test fun staleNodesPlaceholdersAndTruncatedTextNeverConfirmAnEdit() {
        for (value in listOf(null, "", "Tex")) {
            var reads = 0
            assertEquals(FieldConfirmation.UNCONFIRMED, awaitFieldConfirmation("Text", {}) { reads++; value })
            assertEquals(3, reads)
        }
    }
}
