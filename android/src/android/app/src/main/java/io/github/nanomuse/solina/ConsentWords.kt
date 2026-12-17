package io.github.nanomuse.solina

/**
 * Routine consent buttons a site or app puts in the way (item 1): age gates, cookie
 * banners, terms acceptance, plain continue/enter. Labels in English, Persian and Arabic.
 * This only recognises the button; whether the agent may click it is decided by
 * [SolinaPrefs] (age) and by remembered per-site/per-app grants (the rest).
 * Password, OTP, CAPTCHA, payment, ID and date-of-birth steps are never consent buttons.
 */
enum class ConsentKind(val key: String) {
    AGE("age"),
    COOKIE("cookie"),
    TERMS("terms"),
    CONTINUE("continue"),
}

object ConsentWords {

    private val age = Regex(
        "18\\s*\\+|over\\s*(the\\s*)?18|18\\s*(or\\s*)?(older|over|above)|of\\s*legal\\s*age|i\\s*am\\s*(an?\\s*)?adult|age\\s*(verification|confirmation|gate)|verify\\s*(your\\s*)?age|بالای\\s*۱۸|بالای\\s*18|سن\\s*قانونی|تایید\\s*سن|تأیید\\s*سن|۱۸\\s*سال|18\\s*سال|فوق\\s*18|أكبر\\s*من\\s*18|تأكيد\\s*العمر",
        RegexOption.IGNORE_CASE,
    )
    private val cookie = Regex(
        "cookie|کوکی|ملفات\\s*تعريف\\s*الارتباط|accept\\s*all|قبول\\s*همه|پذیرش\\s*همه",
        RegexOption.IGNORE_CASE,
    )
    private val terms = Regex(
        "terms|privacy\\s*policy|قوانین|شرایط|حریم\\s*خصوصی|i\\s*agree|agree\\s*(and|&)?\\s*(continue|accept)?|موافقم|قبول\\s*دارم|می‌پذیرم|أوافق|الشروط",
        RegexOption.IGNORE_CASE,
    )
    private val continueWords = Regex(
        "^\\s*(continue|enter|proceed|got\\s*it|ok|okay|ادامه|ورود|باشه|فهمیدم|متوجه\\s*شدم|متابعة|دخول)\\s*$",
        RegexOption.IGNORE_CASE,
    )

    fun classify(label: String): ConsentKind? {
        val text = label.trim()
        if (text.isBlank()) return null
        return when {
            age.containsMatchIn(text) -> ConsentKind.AGE
            cookie.containsMatchIn(text) -> ConsentKind.COOKIE
            terms.containsMatchIn(text) -> ConsentKind.TERMS
            continueWords.containsMatchIn(text) -> ConsentKind.CONTINUE
            else -> null
        }
    }

    /** Grant target: one kind on exactly one host/app, never wider (item 1). */
    fun target(kind: ConsentKind, hostOrApp: String?): String =
        kind.key + ":" + (hostOrApp?.ifBlank { null } ?: "*")

    fun reason(kind: ConsentKind, short: String, where: String?): String {
        val what = when (kind) {
            ConsentKind.AGE -> "confirms the user is over 18"
            ConsentKind.COOKIE -> "accepts cookies"
            ConsentKind.TERMS -> "accepts terms/privacy"
            ConsentKind.CONTINUE -> "continues past a notice"
        }
        return "taps “$short”: $what" + (where?.let { " on $it" } ?: "")
    }
}
