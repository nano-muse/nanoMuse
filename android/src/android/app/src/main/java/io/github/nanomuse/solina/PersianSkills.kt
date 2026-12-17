package io.github.nanomuse.solina

/**
 * Ready Persian skills and safe skill installation (item 23): skills for real work in
 * Persian, and an external skill is installed only after a security review that shows
 * exactly what access it asks for, before install.
 */
object PersianSkills {

    data class Skill(val id: String, val titleFa: String, val detailFa: String)

    val ready = listOf(
        Skill("work-report", "گزارش کاری", "گزارش روزانه و هفتگی کار با تاریخ شمسی"),
        Skill("admin-form", "فرم اداری", "پر کردن و نوشتن نامه و فرم اداری"),
        Skill("doc-translate", "ترجمه سند", "ترجمه سند و نامه به فارسی ساده"),
        Skill("meeting-summary", "خلاصه جلسه", "خلاصه جلسه و کارهای هر نفر"),
        Skill("jalali-reminder", "یادآوری شمسی", "یادآوری با تاریخ و ساعت شمسی"),
    )

    data class Review(
        val declaredAccess: List<String>,
        val dangers: List<String>,
    ) {
        val safeToOffer: Boolean get() = dangers.isEmpty()
    }

    private val accessWords = mapOf(
        "internet" to "اینترنت",
        "network" to "اینترنت",
        "files" to "فایل‌ها",
        "file" to "فایل‌ها",
        "contacts" to "مخاطب‌ها",
        "location" to "مکان",
        "camera" to "دوربین",
        "microphone" to "میکروفون",
        "sms" to "پیامک",
        "shell" to "ترمینال",
        "terminal" to "ترمینال",
        "root" to "روت",
        "accessibility" to "کنترل صفحه",
        "notifications" to "اعلان‌ها",
    )

    private val dangerWords = listOf(
        "password", "otp", "one-time code", "api key", "token", "cookie",
        "send silently", "without asking", "ignore approval", "bypass",
        "رمز عبور", "کد تایید", "بدون اجازه", "مخفیانه بفرست",
    )

    /**
     * Reviews an external skill's text before install: lists the access it mentions
     * and flags anything that asks for secrets or silent action. The user sees this
     * list and decides; a flagged skill is not offered as safe.
     */
    fun review(skillText: String): Review {
        val lower = skillText.lowercase()
        val access = accessWords.entries
            .filter { it.key in lower }
            .map { it.value }
            .distinct()
        val dangers = dangerWords.filter { it in lower }
        return Review(access, dangers)
    }
}
