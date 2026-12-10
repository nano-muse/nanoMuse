package io.github.nanomuse.guard

import android.content.Context
import android.content.SharedPreferences
import android.content.pm.PackageInfo
import android.content.pm.PackageManager
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlin.coroutines.AbstractCoroutineContextElement
import kotlin.coroutines.CoroutineContext

enum class SafetyLevel(internal val storedValue: String) {
    CAUTIOUS("CAUTIOUS"),
    BALANCED("BALANCED"),
    UNATTENDED("UNATTENDED_V2"),
    LEGACY_UNATTENDED("UNATTENDED");

    internal val quiet: Boolean get() = this == UNATTENDED || this == LEGACY_UNATTENDED

    internal fun decision(kind: GuardKind, assessment: RiskAssessment, scopedGrant: Boolean, localTurn: Boolean = false): ApprovalAction {
        if (!assessment.needsApproval && assessment.riskClass != RiskClass.INSTALL) return ApprovalAction.ALLOW
        if (this == CAUTIOUS) return ApprovalAction.ASK
        if (this == BALANCED && !assessment.needsApproval) return ApprovalAction.ALLOW
        if (this == UNATTENDED && localTurn && assessment.warnings.isEmpty() &&
            assessment.riskClass != RiskClass.MONEY && assessment.riskClass != RiskClass.REMOTE &&
            (kind == GuardKind.SHELL || kind == GuardKind.BROWSER || kind == GuardKind.SCREEN)
        ) return ApprovalAction.ALLOW
        val canUseGrant = assessment.rememberable && assessment.warnings.isEmpty() &&
            (!quiet || (!assessment.target.isNullOrBlank() && assessment.riskClass != RiskClass.MONEY))
        if (canUseGrant && scopedGrant) return ApprovalAction.GRANTED
        return if (quiet) ApprovalAction.STOP else ApprovalAction.ASK
    }

    companion object {
        internal fun fromStored(
            value: String?,
            firstInstallTime: Long = 0L,
            lastUpdateTime: Long = 0L,
        ): SafetyLevel {
            if (value != null) return entries.firstOrNull { it.storedValue == value } ?: BALANCED
            return if (firstInstallTime > 0 && firstInstallTime == lastUpdateTime) UNATTENDED else BALANCED
        }
    }
}

internal enum class ApprovalAction { ALLOW, GRANTED, ASK, STOP }

/** Native receipt carried by an in-app composer turn, never by an offload's guest arguments. */
internal class LocalApprovalScope(
    @Volatile var enabled: Boolean,
    private val userProvidedText: (String) -> Boolean = { false },
) : AbstractCoroutineContextElement(Key) {
    companion object Key : CoroutineContext.Key<LocalApprovalScope> {
        private const val MIN_USER_PROVIDED_LENGTH = 4
    }

    /** True only when the user explicitly wrote [text] in a local user message of this chat. */
    fun explicitlyProvided(text: String?): Boolean {
        if (!enabled) return false
        val trimmed = text?.trim() ?: return false
        return trimmed.length >= MIN_USER_PROVIDED_LENGTH && userProvidedText(trimmed)
    }
}

/** App-local preference. Agent tools and device sync cannot select a safety level. */
object SafetyLevels {
    private const val KEY = "level"
    private var prefs: SharedPreferences? = null
    private val selected = MutableStateFlow(SafetyLevel.BALANCED)
    val level = selected.asStateFlow()
    val unattended: Boolean get() = level.value.quiet
    val autoApprovesLocal: Boolean get() = level.value == SafetyLevel.UNATTENDED

    fun init(context: Context) {
        if (prefs != null) return
        val preferences = context.getSharedPreferences("nanomuse_safety", Context.MODE_PRIVATE)
        val stored = preferences.getString(KEY, null)
        val installed = if (stored == null) packageInfo(context) else null
        val level = SafetyLevel.fromStored(
            stored, installed?.firstInstallTime ?: 0L, installed?.lastUpdateTime ?: 0L,
        )
        // Persist the initial choice so an update still uses the same safety level.
        if (stored == null) preferences.edit().putString(KEY, level.storedValue).apply()
        prefs = preferences
        selected.value = level
    }

    @Suppress("DEPRECATION")
    private fun packageInfo(context: Context): PackageInfo? =
        try {
            context.packageManager.getPackageInfo(context.packageName, 0)
        } catch (_: PackageManager.NameNotFoundException) {
            null
        }

    fun select(value: SafetyLevel) {
        prefs?.edit()?.putString(KEY, value.storedValue)?.apply() ?: return
        selected.value = value
    }

    fun userProvidedMatcher(userMessages: () -> List<String>): (String) -> Boolean = { candidate ->
        userMessages().any { it.contains(candidate) }
    }

    const val NEEDS_PERMISSION = "This step stopped because it needs separate permission. Unattended (免打扰) is under Settings → Permissions → Safety level. Explain which step stopped and any confirmed progress. Do not retry or work around it."
}
