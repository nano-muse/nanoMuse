package io.github.nanomuse.sandbox

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.async
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

class ShellCommandChannelTest {
    private val busybox = File("/bin/busybox")

    private fun shell(directory: File, chunk: Int = 4096): ShellCommandChannel {
        val args = if (busybox.canExecute()) {
            listOf(busybox.path, "sh", "-c", ShellCommandChannel.launch)
        } else {
            listOf("/bin/sh")
        }
        val process = ProcessBuilder(args).directory(directory).redirectErrorStream(true).start()
        val channel = ShellCommandChannel(process)
        thread(isDaemon = true) {
            try {
                val reader = process.inputStream.reader()
                val buffer = CharArray(chunk)
                while (true) {
                    val n = reader.read(buffer)
                    if (n < 0) break
                    channel.receive(String(buffer, 0, n))
                }
            } catch (_: java.io.IOException) {
                // A stopped process closes its pipes.
            } finally {
                channel.readerEnded()
            }
        }
        return channel
    }

    private fun withShell(chunk: Int = 4096, block: suspend (ShellCommandChannel, File) -> Unit) {
        assumeTrue(File("/bin/sh").canExecute())
        val directory = Files.createTempDirectory("nm-shell").toFile()
        val original = shell(directory, chunk)
        try {
            runBlocking { withTimeout(10_000) { block(original, directory) } }
        } finally {
            original.stop()
            directory.deleteRecursively()
        }
    }

    @Test fun `timeout makes the shell unusable without ending an earlier background job`() = withShell { old, directory ->
        // This job belongs to a completed request. A kill of every descendant would lose it.
        val job = "(sleep 1; echo finished > prior) </dev/null >/dev/null 2>&1 &"
        assertEquals(0, old.execute(job, 2_000, null)?.second)
        assertNull(old.execute("sleep 2; echo LATE-DONE > late", 200, null))
        assertFalse(old.isAlive)
        val next = shell(directory)
        try {
            assertEquals("ALIVE\n" to 0, next.execute("echo ALIVE", 1_000, null))
            assertEquals("finished\n" to 0, next.execute("sleep 2; cat prior", 4_000, null))
            if (busybox.canExecute()) assertFalse(directory.resolve("late").exists())
        } finally {
            next.stop()
        }
    }

    @Test fun `cancellation retires a shell running a builtin and ignores its late output`() = withShell { old, directory ->
        assumeTrue("The Android launcher uses BusyBox ash", busybox.canExecute())
        coroutineScope {
            directory.resolve("running").createNewFile()
            val started = CompletableDeferred<Unit>()
            val lines = mutableListOf<String>()
            val command = async {
                old.execute("echo START; while [ -f running ]; do :; done", 5_000) { lines += it; started.complete(Unit) }
            }
            started.await()
            command.cancelAndJoin()
            assertFalse(old.isAlive)
            val next = shell(directory)
            try {
                val ready = CompletableDeferred<Unit>()
                val fresh = async {
                    next.execute("echo fresh; sleep 1; echo end", 3_000) { ready.complete(Unit) }
                }
                ready.await()
                old.receive("LATE-DONE\n")
                old.readerEnded()
                assertEquals(listOf("START"), lines)
                assertTrue(old.process.waitFor(1, TimeUnit.SECONDS))
                assertEquals("fresh\nend\n" to 0, fresh.await())
            } finally {
                next.stop()
            }
        }
    }

    @Test fun `stop prevents later statements even when the script exceeds pipe capacity`() = withShell { channel, directory ->
        coroutineScope {
            val started = CompletableDeferred<Unit>()
            val command = async {
                // The first sleep lets both pipes fill before Stop. Without full-script
                // framing cat cannot see EOF until ash has resumed after the second sleep.
                val script = "sleep 1; echo READY; sleep 1; echo LATE > late\n#" + "x".repeat(512 * 1024)
                channel.execute(script, 6_000) { started.complete(Unit) }
            }
            started.await()
            channel.stop()
            assertEquals(-1, withTimeout(1_000) { command.await() }?.second)
            assertFalse(channel.isAlive)
            if (busybox.canExecute()) {
                assertTrue(channel.process.waitFor(3, TimeUnit.SECONDS))
                assertFalse("A stopped script resumed after sleep", directory.resolve("late").exists())
            }
        }
    }

    @Test fun `large scripts preserve quoted heredocs, expansion and status in the same shell`() = withShell { channel, _ ->
        val script = """
            mkdir work && cd work
            export NAME="O'Brien"
            cat <<'LITERAL'
            ${'$'}NAME 'quote' \ $(printf literal)
            LITERAL
            cat <<EXPANDED
            ${'$'}NAME
            EXPANDED
            false
            # trailing comment
        """.trimIndent() + "x".repeat(512 * 1024)
        assertEquals("\$NAME 'quote' \\ \$(printf literal)\nO'Brien\n" to 1, channel.execute(script, 4_000, null))
        assertEquals("work:O'Brien\n" to 0, channel.execute("echo \"\${PWD##*/}:\$NAME\"", 2_000, null))
    }

    @Test fun `empty commands and broken quotes cannot consume the next command`() = withShell { channel, _ ->
        assertEquals("" to 0, channel.execute("", 2_000, null))
        assertEquals("" to 0, channel.execute("# comment only", 2_000, null))
        val result = channel.execute("echo 'unterminated", 2_000, null)
        assertEquals(2, result?.second)
        assertEquals("ALIVE\n" to 0, channel.execute("echo ALIVE", 2_000, null))
    }

    @Test fun `split markers do not leak and normal commands keep shell state`() = withShell(1) { channel, _ ->
        val streamed = StringBuilder()
        assertEquals("" to 0, channel.execute("mkdir work && cd work && export GREETING=hello", 2_000, null))
        assertEquals(
            "hello" to 1,
            channel.execute("printf '%s' \"\$GREETING\"; false", 2_000) { streamed.append(it) },
        )
        assertEquals("hello", streamed.toString())
        assertEquals("work\n" to 0, channel.execute("basename \"\$PWD\"", 2_000, null))
        assertEquals("" to 124, channel.execute("(exit 124)", 2_000, null))
        assertTrue(channel.isAlive)
    }
}
