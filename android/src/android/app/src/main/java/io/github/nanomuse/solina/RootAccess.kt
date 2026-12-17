package io.github.nanomuse.solina

import android.content.Context
import android.content.pm.PackageManager
import com.openminis.app.logging.AppLogger
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.withContext
import java.io.File

/**
 * Root access (item 13): Magisk, KernelSU, APatch and friends. The user flips the switch
 * in Settings → Permissions and grants root in their root manager; after that the agent
 * can run root shell commands without Shizuku. Without root everything else still works
 * (Shizuku → accessibility → ordinary permissions), and the status says so honestly.
 */
object RootAccess {
    private const val TAG = "RootAccess"

    enum class Manager(val label: String, val packages: List<String>) {
        MAGISK("Magisk", listOf("com.topjohnwu.magisk")),
        KERNELSU("KernelSU", listOf("me.weishu.kernelsu", "com.rifsxd.ksunext")),
        APATCH("APatch", listOf("me.bmax.apatch")),
    }

    data class Status(
        val manager: Manager? = null,
        val granted: Boolean = false,
        val checked: Boolean = false,
    )

    private val _status = MutableStateFlow(Status())
    val status: StateFlow<Status> = _status.asStateFlow()

    fun detectManager(context: Context): Manager? = Manager.entries.firstOrNull { manager ->
        manager.packages.any { pkg ->
            try {
                context.packageManager.getPackageInfo(pkg, 0)
                true
            } catch (e: PackageManager.NameNotFoundException) {
                false
            }
        }
    }

    private fun suBinary(): String? = listOf(
        "/system/bin/su", "/system/xbin/su", "/sbin/su", "/data/adb/ksu/bin/su",
        "/data/adb/magisk/magisk", "/system/bin/magisk",
    ).firstOrNull { File(it).exists() }

    /** Asks the root manager for root (its prompt appears); true when uid=0 answers. */
    suspend fun request(context: Context): Status = withContext(Dispatchers.IO) {
        val manager = detectManager(context)
        val result = runSu("id")
        val granted = result?.contains("uid=0") == true
        AppLogger.info(TAG, "root request: manager=${manager?.label} granted=$granted")
        Status(manager, granted, checked = true).also { _status.value = it }
    }

    /** Refreshes status without prompting when root was never granted. */
    fun refresh(context: Context) {
        _status.value = _status.value.copy(manager = detectManager(context))
    }

    data class RootResult(val exitCode: Int, val output: String)

    /**
     * Runs one root command. Dangerous, hard-to-undo commands are refused here; they go
     * through the approval card first (the caller confirms, then passes [confirmed]).
     */
    suspend fun run(command: String, confirmed: Boolean = false): RootResult =
        withContext(Dispatchers.IO) {
            if (!SolinaPrefs.current.rootAccess) {
                return@withContext RootResult(-1, "Root access is off in Settings → Permissions.")
            }
            if (!confirmed && isDangerous(command)) {
                return@withContext RootResult(-2, "Dangerous root command needs the user's confirmation first.")
            }
            val out = runSu(command)
            if (out == null) RootResult(-3, "Root was not granted (no su answer).")
            else RootResult(0, out)
        }

    private fun runSu(command: String): String? = try {
        val su = suBinary() ?: "su"
        val process = ProcessBuilder(su, "-c", command)
            .redirectErrorStream(true)
            .start()
        val output = process.inputStream.bufferedReader().readText()
        val code = process.waitFor()
        if (code == 0) output.trim() else null
    } catch (e: Exception) {
        AppLogger.warning(TAG, "su failed: ${e.message}")
        null
    }

    private val dangerous = listOf(
        Regex("""\brm\s+-[a-z]*r[a-z]*f?\s+/(\s|$)"""),
        Regex("""\bdd\s+.*of=/dev/"""),
        Regex("""\bmkfs"""),
        Regex("""\bwipe\b|\bfactory.?reset\b""", RegexOption.IGNORE_CASE),
        Regex("""\bpm\s+(uninstall|clear)\b"""),
        Regex("""\bsetenforce\s+0\b"""),
        Regex(""">\s*/(system|vendor|product|odm)/"""),
        Regex("""\breboot\b"""),
    )

    fun isDangerous(command: String): Boolean = dangerous.any { it.containsMatchIn(command) }
}
