package io.github.nanomuse.solina

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.time.LocalTime

/**
 * Conditional automation (item 26): "at 7 in the morning", "when Wi-Fi connects",
 * "when charging starts". Each rule is separate and disableable, and a rule only ever
 * asks the agent to act: sensitive actions still go through the normal approval gate.
 */
object Automation {

    enum class Trigger { TIME, WIFI_CONNECTED, CHARGING, MANUAL }

    data class Rule(
        val id: String,
        val trigger: Trigger,
        val time: String = "",          // "07:00" for TIME
        val action: String,             // what the agent should do, in the user's words
        val enabled: Boolean = true,
    )

    private const val KEY = "automation.rules"

    private fun prefs(context: Context) =
        context.getSharedPreferences(SolinaPrefs.PREFS_NAME, Context.MODE_PRIVATE)

    fun rules(context: Context): List<Rule> {
        val raw = prefs(context).getString(KEY, null) ?: return emptyList()
        return runCatching {
            val arr = JSONArray(raw)
            List(arr.length()) { i ->
                val o = arr.getJSONObject(i)
                Rule(
                    id = o.optString("id"),
                    trigger = runCatching { Trigger.valueOf(o.optString("trigger")) }
                        .getOrDefault(Trigger.MANUAL),
                    time = o.optString("time"),
                    action = o.optString("action"),
                    enabled = o.optBoolean("enabled", true),
                )
            }
        }.getOrDefault(emptyList())
    }

    fun save(context: Context, rules: List<Rule>) {
        val arr = JSONArray()
        rules.forEach { rule ->
            arr.put(
                JSONObject()
                    .put("id", rule.id)
                    .put("trigger", rule.trigger.name)
                    .put("time", rule.time)
                    .put("action", rule.action)
                    .put("enabled", rule.enabled),
            )
        }
        prefs(context).edit().putString(KEY, arr.toString()).apply()
    }

    fun add(context: Context, rule: Rule) {
        save(context, rules(context) + rule)
        AuditLog.record("automation", "added ${rule.trigger} ${rule.time}", "done")
    }

    fun setEnabled(context: Context, id: String, on: Boolean) {
        save(context, rules(context).map { if (it.id == id) it.copy(enabled = on) else it })
    }

    /** Pure check: which enabled rules fire for this event right now. */
    fun dueRules(
        rules: List<Rule>,
        trigger: Trigger,
        now: LocalTime = LocalTime.now(),
    ): List<Rule> = rules.filter { rule ->
        if (!rule.enabled || rule.trigger != trigger) return@filter false
        if (trigger != Trigger.TIME) return@filter true
        val parts = rule.time.split(":")
        val hour = parts.getOrNull(0)?.toIntOrNull() ?: return@filter false
        val minute = parts.getOrNull(1)?.toIntOrNull() ?: 0
        now.hour == hour && now.minute == minute
    }
}
