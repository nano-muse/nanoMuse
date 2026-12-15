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
        if (this == UNATTENDED && (kind == GuardKind.SHELL || kind == GuardKind.BROWSER || kind == GuardKind.SCREEN)) {
            if (assessment.warnings.isNotEmpty() || assessment.riskClass == RiskClass.REMOTE) return ApprovalAction.STOP
            // A sensitive step is never promoted to an automatic approval or a hand-over.
            if (assessment.riskClass == RiskClass.MONEY || assessment.deletesData) return ApprovalAction.STOP
            if (localTurn) return ApprovalAction.ALLOW
        }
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

    const val NEEDS_PERMISSION = "Unattended mode stopped this step. Report the blocked step and confirmed progress. Do not ask for permission, ask a question, hand it over, retry, or work around it."

    // Only the currently displayed DOM can establish a missing credential. Return no field data.
    const val MISSING_LOGIN_JS = """
(() => {
  const blocked = /支付|付款|下单|订单|转账|红包|银行卡|信用卡|交易密码|删除|授权|结算|checkout|payment|pay now|card number|credit card|cvv|cvc|purchase|place order|delete|authorize|permission/i;
  const login = /登录|登陆|账号|验证码|动态码|校验码|密码|登入|驗證碼|密碼|sign[ -]?in|log[ -]?in|username|password|one[- ]time|verification[ -]?code|\botp\b|\b2fa\b/i;
  const page = [document.title, location.pathname, document.body?.innerText?.slice(0, 3000)].join(' ');
  if (blocked.test(page)) return false;
  return Array.from(document.querySelectorAll('input')).some(el => {
    if (el.disabled || el.readOnly || el.value || el.type === 'hidden' || !el.getClientRects().length) return false;
    const style = getComputedStyle(el);
    if (style.visibility !== 'visible' || style.opacity === '0') return false;
    const label = [el.type, el.autocomplete, el.name, el.id, el.placeholder, el.getAttribute('aria-label')].join(' ');
    if (blocked.test(label) || /cc-|new-password/i.test(label)) return false;
    return login.test(label) || (login.test(page) && /^(email|tel)$/.test(el.type));
  });
})()
"""

    /** A model's reason alone must never open the device or browser for approval. */
    fun mayInterruptForLogin(local: Boolean, verifiedMissingLogin: Boolean, protectedSurface: Boolean): Boolean =
        local && verifiedMissingLogin && !protectedSurface
}
