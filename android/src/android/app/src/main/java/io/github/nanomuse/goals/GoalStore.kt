package io.github.nanomuse.goals

import android.content.Context
import com.openminis.app.logging.AppLogger
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import org.json.JSONArray
import java.io.File

/**
 * `minis-global/nanomuse/goals.json` — every goal, newest first. Small file, read once, written
 * whole on every change; the flow is what the Goals tab and the goal cards observe.
 */
class GoalStore private constructor(context: Context) {
    private val file = File(context.filesDir, "minis-global/nanomuse/goals.json")
    private val _goals = MutableStateFlow(load())
    val goals: StateFlow<List<Goal>> = _goals

    fun all(): List<Goal> = _goals.value

    /** The relay replaces this device's whole list at once. Never interpret a missing,
     * partially decoded or unsuccessfully saved file as an instruction to delete goals. */
    @Synchronized
    internal fun forSync(): List<Goal>? = runCatching {
        val stored = JSONArray(file.readText())
        val snapshot = List(stored.length()) { i ->
            val row = stored.getJSONObject(i)
            val steps = row.getJSONArray("steps")
            val goal = Goal.fromJson(row)
            require(goal.id == row.getString("id") && goal.steps.size == steps.length())
            require(goal.status.name == row.getString("status"))
            goal
        }.sortedByDescending { it.createdAt }
        snapshot.takeIf { it == all() }
    }.getOrNull()

    /** The file changed under the store — another account's set is in place (contract C12). */
    @Synchronized
    fun reload() {
        _goals.value = load()
    }

    fun get(id: String): Goal? = _goals.value.firstOrNull { it.id == id }

    fun forSession(sessionId: String): Goal? = _goals.value.firstOrNull { it.sessionId == sessionId }

    @Synchronized
    fun upsert(goal: Goal) {
        val stamped = goal.copy(updatedAt = System.currentTimeMillis())
        val rest = _goals.value.filterNot { it.id == goal.id }
        _goals.value = (listOf(stamped) + rest).sortedByDescending { it.createdAt }
        save()
    }

    @Synchronized
    fun delete(id: String) {
        _goals.value = _goals.value.filterNot { it.id == id }
        save()
    }

    @Synchronized
    fun update(id: String, transform: (Goal) -> Goal) {
        val current = get(id) ?: return
        val changed = transform(current)
        if (changed != current) upsert(changed)
    }

    /** A `nanomuse-goal-update` block from the goal's session. */
    @Synchronized
    fun applyUpdate(goalId: String, progress: Int?, status: String?, note: String?, completedSteps: Set<Int> = emptySet()) {
        val goal = get(goalId) ?: return
        val newStatus = when (status?.lowercase()) {
            "done", "completed" -> GoalStatus.DONE
            "paused" -> GoalStatus.PAUSED
            else -> goal.status
        }
        upsert(
            goal.copy(
                progress = (progress ?: goal.progress).coerceIn(0, 100),
                status = newStatus,
                steps = goal.steps.mapIndexed { i, step -> if (i + 1 in completedSteps) step.copy(done = true) else step },
                lastNote = note?.takeIf { it.isNotBlank() } ?: goal.lastNote,
                lastCheckedAt = System.currentTimeMillis(),
            ),
        )
    }

    private fun load(): List<Goal> {
        if (!file.exists()) return emptyList()
        return runCatching {
            val arr = JSONArray(file.readText())
            buildList { for (i in 0 until arr.length()) arr.optJSONObject(i)?.let { add(Goal.fromJson(it)) } }
        }.onFailure { AppLogger.warning(TAG, "goals.json unreadable: ${it.message}") }
            .getOrDefault(emptyList())
            .sortedByDescending { it.createdAt }
    }

    private fun save() {
        runCatching {
            file.parentFile?.mkdirs()
            val tmp = File(file.parentFile, file.name + ".tmp")
            tmp.writeText(JSONArray().apply { _goals.value.forEach { put(it.toJson()) } }.toString(2))
            if (!tmp.renameTo(file)) {
                file.writeText(tmp.readText())
                tmp.delete()
            }
        }.onSuccess { io.github.nanomuse.sync.ActivitySync.goalsChanged() }
            .onFailure { AppLogger.warning(TAG, "goals.json write failed: ${it.message}") }
    }

    companion object {
        private const val TAG = "Goals"

        @Volatile private var instance: GoalStore? = null

        fun get(context: Context): GoalStore =
            instance ?: synchronized(this) {
                instance ?: GoalStore(context.applicationContext).also { instance = it }
            }
    }
}
