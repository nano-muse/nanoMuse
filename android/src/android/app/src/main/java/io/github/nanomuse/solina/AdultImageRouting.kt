package io.github.nanomuse.solina

/**
 * Item 14 fix: an adult image request must not die in the chat model. The adult toggle
 * only ever injected policy text, so a chat model could pre-refuse (even inventing an
 * excuse) before the image tool ran, and the image provider kept its own rules anyway.
 * Routing is explicit now: when the adult section is allowed, the request goes to the
 * image provider/model the user chose for adult work; with none chosen it tries the
 * ordinary image model once, and a provider block is reported honestly — the provider's
 * own rule, which no app toggle overrides — with the download route offered instead.
 */
object AdultImageRouting {

    sealed interface Route {
        /** Adult section off / no 18+ confirmation / child or work profile. */
        data object NotAllowed : Route

        /** The user picked an adult image provider (and maybe a model on it). */
        data class Configured(val providerId: String, val model: String) : Route

        /** Nothing picked: one attempt through the ordinary image model, honest fallback. */
        data object DefaultImageModel : Route
    }

    fun route(s: SolinaPrefs.Snapshot): Route = when {
        !s.adultAllowed -> Route.NotAllowed
        s.adultImageProviderId.isNotBlank() ->
            Route.Configured(s.adultImageProviderId, s.adultImageModel)
        else -> Route.DefaultImageModel
    }

    /** True when a provider failure reads as its content rule, not network/auth trouble. */
    fun looksLikeContentBlock(message: String): Boolean {
        val m = message.lowercase()
        return listOf(
            "safety", "policy", "content_filter", "content filter", "moderation",
            "blocked", "refus", "not allowed", "inappropriate", "explicit",
            "nudity", "sexual", "adult content", "prohibited",
        ).any { m.contains(it) }
    }

    /** Simple Persian, said exactly when the provider itself blocks (item 14 honesty). */
    const val BLOCKED_FA =
        "ارائه‌دهنده عکس خودش رد کرد؛ این قانون خود ارائه‌دهنده‌ست و کلید بخش بزرگسالانه " +
            "نمی‌تونه عوضش کنه. می‌تونم به‌جاش دانلودش کنم، یا تو تنظیمات ← مجوزها یه " +
            "ارائه‌دهنده عکس آزادتر برای بخش بزرگسالانه انتخاب کن."

    /** Simple Persian when no adult image provider is configured and none can draw. */
    const val NO_PROVIDER_FA =
        "برای بخش بزرگسالانه ارائه‌دهنده عکس انتخاب نشده و مدل عکس معمولی هم در دسترس " +
            "نیست. تو تنظیمات ← مجوزها یه ارائه‌دهنده از ارائه‌دهنده‌های خودت انتخاب کن، " +
            "یا بگو دانلودش کنم."

    /** Simple Persian when the adult section is not actually allowed right now. */
    const val NOT_ALLOWED_FA =
        "بخش بزرگسالانه الان فعال نیست (کلیدش، تایید بالای ۱۸، یا پروفایل کاری/کودک). " +
            "تو تنظیمات ← مجوزها فعالش کن."
}
