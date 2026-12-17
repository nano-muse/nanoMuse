package io.github.nanomuse.solina

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.BatteryManager
import android.os.PowerManager
import android.provider.Settings
import com.openminis.app.accessibility.MinisAccessibilityService
import com.openminis.app.offload.MinisNotificationListenerService
import com.openminis.app.offload.ShizukuManager
import java.io.File

/**
 * App health page (item 25): model route, network, permissions, connectors' prerequisites,
 * root/Shizuku and battery, each with a plain reason and the fix. Built for a user with no
 * server, no VPN and no technical background: every check says what is wrong in simple
 * words and what tapping the fix does. Nothing here needs an account or a server.
 */
object HealthCheck {

    enum class State { OK, WARN, OFF }

    data class Check(
        val id: String,
        val state: State,
        val detail: String,
    )

    fun run(context: Context): List<Check> {
        val checks = mutableListOf<Check>()

        // Network: any validated connection counts; no VPN is required.
        val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
        val caps = cm?.activeNetwork?.let { cm.getNetworkCapabilities(it) }
        val online = caps?.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) == true
        val vpn = caps?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true
        checks += Check(
            "network",
            if (online) State.OK else State.OFF,
            when {
                !online -> "no internet connection"
                vpn -> "online via VPN"
                else -> "online, no VPN needed"
            },
        )

        // Accessibility (Hands) and notification access (invisible reading).
        val a11y = MinisAccessibilityService.getInstance() != null
        checks += Check("accessibility", if (a11y) State.OK else State.OFF,
            if (a11y) "screen control ready" else "screen control off, enable accessibility")
        val notif = MinisNotificationListenerService.isEnabled(context)
        checks += Check("notifications", if (notif) State.OK else State.OFF,
            if (notif) "notification reading ready" else "notification access off, invisible reading unavailable")

        val overlay = Settings.canDrawOverlays(context)
        checks += Check("overlay", if (overlay) State.OK else State.WARN,
            if (overlay) "floating button allowed" else "floating button not allowed")

        // Root / Shizuku ladder (item 13): either is a bonus, neither is required.
        val root = RootAccess.status.value
        val shizukuReady = runCatching {
            ShizukuManager.snapshot.value.state == ShizukuManager.State.READY
        }.getOrDefault(false)
        checks += Check(
            "privilege",
            when {
                root.granted -> State.OK
                shizukuReady -> State.WARN
                else -> State.OFF
            },
            when {
                root.granted -> "root granted by ${root.manager?.label ?: "root manager"}"
                root.manager != null -> "${root.manager!!.label} found, root not granted yet"
                shizukuReady -> "Shizuku ready, no root needed"
                else -> "no root, ordinary permissions still work"
            },
        )

        // Battery: optimisation can kill background work.
        val pm = context.getSystemService(Context.POWER_SERVICE) as? PowerManager
        val ignoring = pm?.isIgnoringBatteryOptimizations(context.packageName) == true
        val bm = context.getSystemService(Context.BATTERY_SERVICE) as? BatteryManager
        val level = bm?.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY) ?: -1
        checks += Check(
            "battery",
            if (ignoring) State.OK else State.WARN,
            "battery $level%, background " + if (ignoring) "allowed" else "may be stopped by battery saver",
        )

        // Storage for logs and downloads.
        val freeMb = File(context.filesDir.absolutePath).usableSpace / (1024 * 1024)
        checks += Check(
            "storage",
            if (freeMb > 500) State.OK else State.WARN,
            "free space ${freeMb} MB",
        )

        // Profile and standing permissions, so the user sees the current mode at a glance.
        val prefs = SolinaPrefs.current
        checks += Check(
            "profile",
            State.OK,
            "profile ${prefs.profile.storedValue}, age confirmation " +
                (if (prefs.mayConfirmAge) "on" else "off") +
                ", adult section " + (if (prefs.adultAllowed) "on" else "off"),
        )
        return checks
    }
}
