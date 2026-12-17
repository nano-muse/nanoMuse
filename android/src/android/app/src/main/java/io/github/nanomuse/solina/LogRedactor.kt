package io.github.nanomuse.solina

/**
 * Safe log export (item 27): a log the user can send to an agent, an AI or a person
 * helping fix a problem, without danger. Secrets and personal data are replaced with
 * [حذف شد] before the file exists, the user previews exactly what will be sent, and a
 * final scan refuses to call the file safe if anything secret-looking remains.
 */
object LogRedactor {

    enum class Level { SAFE_SUMMARY, TECHNICAL_REDACTED, FULL_LOCAL_ONLY }

    data class Result(val text: String, val redactions: Int, val stillSuspicious: List<String>)

    private val patterns: List<Pair<Regex, String>> = listOf(
        // API keys and tokens, by shape and by label
        Regex("""(?i)\b(sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,}|xox[baprs]-[A-Za-z0-9-]{8,}|AIza[A-Za-z0-9_-]{8,}|AKIA[A-Z0-9]{12,})\b""") to "[حذف شد: کلید]",
        Regex("""(?i)(api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|bearer|password|passwd|secret|cookie|session[_-]?id)\s*[:=]\s*\S+""") to "$1=[حذف شد]",
        Regex("""(?i)(رمز|کد تایید|کد تأیید|گذرواژه)\s*[:=]?\s*\S+""") to "$1 [حذف شد]",
        // One-time codes standing alone after a label
        Regex("""(?i)(otp|one[- ]time code|verification code)\D{0,20}\d{4,8}""") to "$1 [حذف شد]",
        // Card numbers
        Regex("""\b(?:\d[ -]?){13,19}\b""") to "[حذف شد: شماره کارت]",
        // Email and phone (Iranian and international shapes)
        Regex("""[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}""") to "[حذف شد: ایمیل]",
        Regex("""(?:\+98|0098|0)?9\d{9}\b""") to "[حذف شد: شماره تلفن]",
        Regex("""\+\d{1,3}[\s-]?\d{6,14}\b""") to "[حذف شد: شماره تلفن]",
        // IP addresses and precise coordinates
        Regex("""\b(?:\d{1,3}\.){3}\d{1,3}\b""") to "[حذف شد: نشانی شبکه]",
        Regex("""-?\d{1,2}\.\d{5,}\s*,\s*-?\d{1,3}\.\d{5,}""") to "[حذف شد: مکان]",
        // Private file paths under the app / user storage
        Regex("""(/data/(?:data|user)/[^\s"']+|/storage/emulated/\d+/[^\s"']+)""") to "[حذف شد: مسیر فایل]",
        // Long opaque blobs (base64-ish) that are likely credentials or payloads
        Regex("""\b[A-Za-z0-9+/=_-]{64,}\b""") to "[حذف شد: داده بلند]",
    )

    private val suspicious = listOf(
        Regex("""(?i)password\s*[:=]\s*(?!\[)"""),
        Regex("""(?i)bearer\s+(?!\[)[A-Za-z0-9]"""),
        Regex("""\bsk-[A-Za-z0-9]"""),
    )

    fun redact(raw: String): Result {
        var text = raw
        var count = 0
        for ((regex, replacement) in patterns) {
            text = regex.replace(text) { m ->
                count++
                if (replacement.contains("$1") && m.groupValues.size > 1) {
                    replacement.replace("$1", m.groupValues[1])
                } else {
                    replacement
                }
            }
        }
        val remaining = suspicious.filter { it.containsMatchIn(text) }.map { it.pattern }
        return Result(text, count, remaining)
    }

    /**
     * Builds the shareable file: a plain Persian summary first (what happened, likely
     * cause, suggested next step), then the redacted technical log. FULL_LOCAL_ONLY is
     * never built for sharing; it exists so the UI can refuse it by name.
     */
    fun buildExport(
        level: Level,
        summaryFa: String,
        technicalLog: String,
        appVersion: String,
        device: String,
    ): Result {
        require(level != Level.FULL_LOCAL_ONLY) { "full log stays on the phone" }
        val redacted = redact(technicalLog)
        val header = buildString {
            appendLine("گزارش عیب‌یابی Solina Agent")
            appendLine("تاریخ: ${JalaliCalendar.today()} (${java.time.LocalDate.now()})")
            appendLine("نسخه اپ: $appVersion")
            appendLine("گوشی: $device")
            appendLine("سطح فایل: ${if (level == Level.SAFE_SUMMARY) "خلاصه امن" else "فنی پاکسازی‌شده"}")
            appendLine("موارد حذف‌شده برای امنیت: ${redacted.redactions}")
            appendLine()
            appendLine("خلاصه مشکل:")
            appendLine(summaryFa.ifBlank { "توضیحی ثبت نشده است." })
        }
        val body = if (level == Level.SAFE_SUMMARY) {
            // Summary only: error lines, no full transcript.
            redacted.text.lineSequence()
                .filter { line ->
                    val l = line.lowercase()
                    "error" in l || "warn" in l || "fail" in l || "exception" in l || "خطا" in line
                }
                .take(200)
                .joinToString("\n")
        } else {
            redacted.text
        }
        return Result(
            text = header + "\n--- لاگ فنی ---\n" + body,
            redactions = redacted.redactions,
            stillSuspicious = redacted.stillSuspicious,
        )
    }
}
