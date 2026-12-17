package io.github.nanomuse.solina

import android.content.Context

/**
 * Cost, data and battery caps (item 21): the user sets a daily model-cost cap, an
 * internet-volume cap and a battery cap; heavy downloads wait for Wi-Fi when asked;
 * the agent warns before a cap ends instead of silently spending.
 * A cap of 0 means no cap, which is the default: nothing changes until the user sets one.
 */
object Caps {

    data class Limits(
        val dailyCostUsd: Double = 0.0,
        val dailyDataMb: Int = 0,
        val dailyBatteryPercent: Int = 0,
    )

    private fun prefs(context: Context) =
        context.getSharedPreferences(SolinaPrefs.PREFS_NAME, Context.MODE_PRIVATE)

    fun limits(context: Context): Limits = Limits(
        dailyCostUsd = prefs(context).getFloat("caps.cost", 0f).toDouble(),
        dailyDataMb = prefs(context).getInt("caps.data", 0),
        dailyBatteryPercent = prefs(context).getInt("caps.battery", 0),
    )

    fun save(context: Context, limits: Limits) {
        prefs(context).edit()
            .putFloat("caps.cost", limits.dailyCostUsd.toFloat())
            .putInt("caps.data", limits.dailyDataMb)
            .putInt("caps.battery", limits.dailyBatteryPercent)
            .apply()
        AuditLog.record("caps", limits.toString(), "done")
    }

    enum class Verdict { OK, WARN_NEAR_CAP, OVER_CAP }

    /** Pure check so the warning rule is testable. Warns at 80 percent of a cap. */
    fun verdict(used: Double, cap: Double): Verdict = when {
        cap <= 0.0 -> Verdict.OK
        used >= cap -> Verdict.OVER_CAP
        used >= cap * 0.8 -> Verdict.WARN_NEAR_CAP
        else -> Verdict.OK
    }
}
