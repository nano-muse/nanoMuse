package io.github.nanomuse.guard

import android.content.Context
import android.content.SharedPreferences
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow

enum class SafetyLevel {
    CAUTIOUS, BALANCED, UNATTENDED;

    internal fun decision(assessment: RiskAssessment, scopedGrant: Boolean): ApprovalAction {
        if (!assessment.needsApproval && assessment.riskClass != RiskClass.INSTALL) return ApprovalAction.ALLOW
        if (this == CAUTIOUS) return ApprovalAction.ASK
        if (this == BALANCED && !assessment.needsApproval) return ApprovalAction.ALLOW
        val canUseGrant = assessment.rememberable && assessment.warnings.isEmpty() &&
            (this != UNATTENDED || (!assessment.target.isNullOrBlank() && assessment.riskClass != RiskClass.MONEY))
        if (canUseGrant && scopedGrant) return ApprovalAction.GRANTED
        return if (this == UNATTENDED) ApprovalAction.STOP else ApprovalAction.ASK
    }

    companion object {
        fun fromStored(value: String?): SafetyLevel = entries.firstOrNull { it.name == value } ?: BALANCED
    }
}

internal enum class ApprovalAction { ALLOW, GRANTED, ASK, STOP }

/** App-local preference. Agent tools and device sync cannot select a safety level. */
object SafetyLevels {
    private const val KEY = "level"
    private var prefs: SharedPreferences? = null
    private val selected = MutableStateFlow(SafetyLevel.BALANCED)
    val level = selected.asStateFlow()
    val unattended: Boolean get() = level.value == SafetyLevel.UNATTENDED

    fun init(context: Context) {
        if (prefs != null) return
        prefs = context.getSharedPreferences("nanomuse_safety", Context.MODE_PRIVATE)
        selected.value = SafetyLevel.fromStored(prefs?.getString(KEY, null))
    }

    fun select(value: SafetyLevel) {
        prefs?.edit()?.putString(KEY, value.name)?.apply() ?: return
        selected.value = value
    }

    const val NEEDS_PERMISSION = "Unattended mode stopped this step because it requires permission. Do not retry or work around it. Tell the user what was needed in the final reply."
}
