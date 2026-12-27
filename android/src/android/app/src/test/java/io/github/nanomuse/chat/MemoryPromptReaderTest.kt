package io.github.nanomuse.chat

import java.io.StringReader
import org.junit.Assert.assertEquals
import org.junit.Test

class MemoryPromptReaderTest {
    @Test fun stopsAfterOneExtraCharacterEvenWithoutLineBreaks() {
        val input = StringReader("x".repeat(100_000))
        assertEquals(4001, MemoryPromptReader.read(input, 4000, daily = true).length)
        assertEquals(95_999L, input.skip(100_000))
        assertEquals("abc", MemoryPromptReader.read(StringReader("abc"), 3, daily = false))
    }

    @Test fun countsWindowsLineBreaksOnceAndDoesNotSplitEmoji() {
        val source = "a\r\nb\rc\n"
        assertEquals("a\nb\nc", MemoryPromptReader.read(StringReader(source), 4, daily = true))
        assertEquals(source, MemoryPromptReader.read(StringReader(source), 10, daily = false))
        assertEquals("ab", MemoryPromptReader.cut("ab🙂c", 3))
        assertEquals("ab🙂", MemoryPromptReader.cut("ab🙂c", 4))
    }
}
