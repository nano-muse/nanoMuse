package io.github.nanomuse.chat

import com.openminis.app.ui.chat.MdBlock
import com.openminis.app.ui.chat.parseMarkdownBlocks
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Test

class MarkdownProgressTest {
    @Test fun hashPrefixesMakeProgressEvenInStreamingFragments(): Unit = runBlocking {
        withTimeout(3_000) {
            for (line in listOf("#123", "#标签", "##", "  #topic", "##partial")) {
                val paragraph = parseMarkdownBlocks(line).single() as MdBlock.Paragraph
                assertEquals(line, paragraph.raw)
            }
        }
    }

    @Test fun proseAndQuotedTagsDoNotSwallowTheNextHeading(): Unit = runBlocking {
        withTimeout(3_000) {
            val blocks = parseMarkdownBlocks("see\n#921\n## Details\n> #topic")
            assertEquals(3, blocks.size)
            assertEquals("see\n#921", (blocks[0] as MdBlock.Paragraph).raw)
            assertEquals("Details", (blocks[1] as MdBlock.Heading).text)
            val quote = blocks[2] as MdBlock.BlockQuote
            assertEquals("#topic", (quote.innerBlocks.single() as MdBlock.Paragraph).raw)
        }
    }
}
