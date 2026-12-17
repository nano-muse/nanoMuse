package io.github.nanomuse.solina

/**
 * Several collaborating agents under a supervisor (item 24), the visible form of the
 * parallelisation in item 12. The supervisor splits a job into independent parts,
 * each part runs with its own role, results are collected in one place, and the user
 * can stop each part separately. Parts that depend on each other stay in order.
 */
object Supervisor {

    enum class Role { RESEARCHER, CODER, MESSENGER, REVIEWER }

    data class Part(
        val id: String,
        val role: Role,
        val task: String,
        val dependsOn: List<String> = emptyList(),
    )

    data class Plan(val parts: List<Part>) {
        /** Parts that can run at the same time, in dependency waves. */
        fun waves(): List<List<Part>> {
            val done = mutableSetOf<String>()
            val remaining = parts.toMutableList()
            val waves = mutableListOf<List<Part>>()
            while (remaining.isNotEmpty()) {
                val ready = remaining.filter { part -> part.dependsOn.all { it in done } }
                if (ready.isEmpty()) {
                    // A cycle or a missing dependency: run the rest in listed order
                    // rather than deadlocking, and the caller reports it.
                    waves += remaining.toList()
                    break
                }
                waves += ready
                done += ready.map { it.id }
                remaining.removeAll(ready)
            }
            return waves
        }
    }

    /** Role guess from the task words, Persian and English. */
    fun roleFor(task: String): Role {
        val lower = task.lowercase()
        return when {
            listOf("پیام", "ارسال", "message", "send", "reply", "پاسخ بده").any { it in lower } ->
                Role.MESSENGER
            listOf("کد", "برنامه", "code", "build", "fix", "رفع").any { it in lower } ->
                Role.CODER
            listOf("بررسی", "بازبینی", "review", "check", "چک").any { it in lower } ->
                Role.REVIEWER
            else -> Role.RESEARCHER
        }
    }

    /** Splits a numbered or line-separated job into independent parts. */
    fun plan(job: String): Plan {
        val lines = job.lines()
            .map { it.trim().trimStart('-', '*', '•').trim() }
            .map { it.replace(Regex("""^\d+[.)]\s*"""), "") }
            .filter { it.isNotBlank() }
        val tasks = if (lines.size > 1) lines else listOf(job.trim())
        return Plan(
            tasks.mapIndexed { index, task ->
                Part(id = "part-${index + 1}", role = roleFor(task), task = task)
            },
        )
    }
}
