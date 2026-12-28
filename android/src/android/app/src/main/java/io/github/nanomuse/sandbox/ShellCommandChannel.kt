package io.github.nanomuse.sandbox

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.asExecutor
import kotlinx.coroutines.withTimeoutOrNull
import java.util.UUID
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

/**
 * Exactly one shell process and its pipes. The coordinator serializes commands, but a reader
 * can outlive its process: a background task may still have the old stdout open. It must never
 * see a replacement's command, even when the old pipe finally reaches EOF.
 */
internal class ShellCommandChannel(val process: Process) {
    companion object {
        /**
         * The process Java owns is PRoot, not the guest shell. Killing the tracer would also
         * break earlier background jobs. Give Alpine's non-interactive ash exactly one job:
         * the input forwarder and a persistent shell. When the app closes stdin, cat exits;
         * ash's CHLD trap stops the remaining member of that job. No process tree walk or
         * process-group signal. A command's own children may still run under PRoot.
         */
        val launch = """
            exec 3<&0
            trap 'kill -KILL %1 2>/dev/null' CHLD
            /bin/cat <&3 3<&- | /bin/sh 3<&- &
            wait "${'$'}!"
        """.trimIndent()
    }

    private val writer = process.outputStream.bufferedWriter()
    private val pending = AtomicReference<Command?>()
    private val stopped = AtomicBoolean()
    private val io = Dispatchers.IO.asExecutor()
    val isAlive: Boolean get() = !stopped.get() && process.isAlive
    val retired: Boolean get() = stopped.get()

    private class Command(val line: ((String) -> Unit)?) {
        val marker = "__MINIS_DONE_${UUID.randomUUID()}_EXIT_"
        val output = StringBuilder()
        var delivered = 0
        val result = CompletableDeferred<Pair<String, Int>>()
    }

    /** Null is our deadline, distinct from a program returning status 124 on its own. */
    suspend fun execute(
        command: String,
        timeout: Long,
        line: ((String) -> Unit)?,
    ): Pair<String, Int>? = withTimeoutOrNull(timeout) {
        val current = Command(line)
        check(pending.compareAndSet(null, current))
        try {
            // A long script may block writing to a full pipe. The deadline and Stop must
            // be able to release the session mutex even while the writer is blocked.
            io.execute {
                try {
                    synchronized(writer) {
                        if (pending.get() !== current || stopped.get()) return@synchronized
                        // Pass one literal argument to ash's eval builtin. It must read
                        // the whole script before the first line can block, so cat can
                        // still see EOF on Stop. No subshell: cd and export persist.
                        writer.write("command eval '")
                        writer.write(command.replace("'", "'\\''"))
                        // A cancellation during a large write must not complete the frame.
                        if (pending.get() !== current || stopped.get()) return@synchronized
                        writer.write("'; command printf '${current.marker}%s__' \"\$?\"\n")
                        writer.flush()
                    }
                } catch (e: Exception) {
                    if (pending.compareAndSet(current, null)) {
                        stop()
                        current.result.complete("[Write error: ${e.message}]" to -1)
                    }
                }
            }
            if (stopped.get()) finish(current, "", -1)
            current.result.await()
        } finally {
            // Timeout or parent cancellation before the matching marker: never enqueue
            // another command behind an operation whose completion we cannot confirm.
            if (pending.compareAndSet(current, null)) stop()
        }
    }.also { if (it == null) stop() }

    fun applyEnvironment(envVars: Map<String, String>, previousKeys: Set<String>) {
        synchronized(writer) {
            if (stopped.get()) return
            for (key in previousKeys - envVars.keys) writer.write("unset $key\n")
            for ((key, value) in envVars) {
                val escaped = value.replace("'", "'\\''")
                writer.write("export $key='$escaped'\n")
            }
            writer.flush()
        }
    }

    /** The reader is the sole writer of the output buffer. Hold back split marker prefixes. */
    fun receive(text: String) {
        val current = pending.get() ?: return
        val output = current.output.append(text)
        val marker = current.marker
        val index = output.indexOf(marker, current.delivered)
        var end = if (index >= 0) index else output.length
        if (index < 0) {
            var overlap = minOf(marker.length - 1, end - current.delivered)
            while (overlap > 0 && !output.regionMatches(end - overlap, marker, 0, overlap)) overlap--
            end -= overlap
        }
        current.line?.let { callback ->
            if (end > current.delivered) {
                for (raw in output.substring(current.delivered, end).split('\n')) {
                    if (pending.get() !== current) return
                    val line = raw.replace("\r", "")
                    if (line.isNotEmpty()) callback(line)
                }
            }
        }
        current.delivered = end
        if (index < 0) return
        val start = index + marker.length
        val last = output.indexOf("__", start)
        if (last < 0) return
        val status = output.substring(start, last).toIntOrNull() ?: -1
        finish(current, output.substring(0, index), status)
    }

    private fun finish(current: Command, output: String, status: Int) {
        if (pending.compareAndSet(current, null)) current.result.complete(output to status)
    }

    fun readerEnded(): Boolean {
        if (!stopped.compareAndSet(false, true)) return false
        pending.get()?.let { finish(it, it.output.toString(), -1) }
        closeInput()
        return true
    }

    fun stop() {
        if (!stopped.compareAndSet(false, true)) return
        pending.getAndSet(null)?.result?.complete("" to -1)
        closeInput()
    }

    private fun closeInput() {
        // A full pipe may be locked by a blocked write. Never wait for it on the caller.
        io.execute { runCatching { process.outputStream.close() } }
    }
}
