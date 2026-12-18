package io.github.nanomuse.solina

import android.content.Context
import android.content.SharedPreferences
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/** Who is using the phone right now (item 16). Each profile gates features separately. */
enum class SolinaProfile(val storedValue: String) {
    PERSONAL("personal"),
    WORK("work"),
    CHILD("child"),
    GUEST("guest");

    companion object {
        fun fromStored(value: String?): SolinaProfile =
            entries.firstOrNull { it.storedValue == value } ?: PERSONAL
    }
}

/**
 * Solina feature switches (items 1, 13, 14, 16). One SharedPreferences file is the single
 * source of truth: the Settings UI writes it, and the same keys are registered in
 * minis-config (ConfigBuiltins.registerSolina) so the user can also flip them by telling
 * the agent in chat — the config confirm dialog is the explicit user statement there.
 * Everything defaults to the pre-Solina behaviour: age confirmation off, adult section
 * off, root off, personal profile.
 */
object SolinaPrefs {
    const val PREFS_NAME = "solina_features"
    const val KEY_AGE18 = "age18_confirmation"
    const val KEY_ADULT = "adult_section"
    const val KEY_PROFILE = "profile"
    const val KEY_ROOT = "root_access"
    const val KEY_STOP_ALL = "stop_all"
    const val KEY_LIVE_TRANSLATE = "live_translate"
    const val KEY_HANDS_FREE = "hands_free"
    const val KEY_WIFI_ONLY_DOWNLOADS = "wifi_only_downloads"
    const val KEY_ADULT_IMAGE_PROVIDER = "adult_image_provider_id"
    const val KEY_ADULT_IMAGE_MODEL = "adult_image_model"

    data class Snapshot(
        val age18Confirmation: Boolean = false,
        val adultSection: Boolean = false,
        val profile: SolinaProfile = SolinaProfile.PERSONAL,
        val rootAccess: Boolean = false,
        val stopAll: Boolean = false,
        val liveTranslate: Boolean = false,
        val handsFree: Boolean = false,
        val wifiOnlyDownloads: Boolean = false,
        /** Item 14: the image provider/model the user chose for adult work; blank = none chosen. */
        val adultImageProviderId: String = "",
        val adultImageModel: String = "",
    ) {
        /** The agent may click an 18+ age-confirmation gate itself (item 1). */
        val mayConfirmAge: Boolean
            get() = age18Confirmation && profile != SolinaProfile.CHILD

        /**
         * The adult section is usable (item 14): opt-in, age-confirmed, never in the
         * child profile, and kept out of the work profile.
         */
        val adultAllowed: Boolean
            get() = adultSection && age18Confirmation &&
                profile != SolinaProfile.CHILD && profile != SolinaProfile.WORK

        /** Purchases and other money moves stay with the user in child/guest profiles. */
        val moneyAllowed: Boolean
            get() = profile == SolinaProfile.PERSONAL || profile == SolinaProfile.WORK
    }

    private var prefs: SharedPreferences? = null
    private val _state = MutableStateFlow(Snapshot())
    val state: StateFlow<Snapshot> = _state.asStateFlow()
    val current: Snapshot get() = _state.value

    fun init(context: Context) {
        if (prefs != null) return
        val p = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        prefs = p
        reload()
        // minis-config writes the same keys directly; keep the flow in step.
        p.registerOnSharedPreferenceChangeListener { _, _ -> reload() }
    }

    private fun reload() {
        val p = prefs ?: return
        _state.value = Snapshot(
            age18Confirmation = p.getBoolean(KEY_AGE18, false),
            adultSection = p.getBoolean(KEY_ADULT, false),
            profile = SolinaProfile.fromStored(p.getString(KEY_PROFILE, null)),
            rootAccess = p.getBoolean(KEY_ROOT, false),
            stopAll = p.getBoolean(KEY_STOP_ALL, false),
            liveTranslate = p.getBoolean(KEY_LIVE_TRANSLATE, false),
            handsFree = p.getBoolean(KEY_HANDS_FREE, false),
            wifiOnlyDownloads = p.getBoolean(KEY_WIFI_ONLY_DOWNLOADS, false),
            adultImageProviderId = p.getString(KEY_ADULT_IMAGE_PROVIDER, null).orEmpty(),
            adultImageModel = p.getString(KEY_ADULT_IMAGE_MODEL, null).orEmpty(),
        )
    }

    fun setAge18Confirmation(on: Boolean) {
        // Turning the age confirmation off also closes the adult section.
        prefs?.edit()?.putBoolean(KEY_AGE18, on)?.apply {
            if (!on) putBoolean(KEY_ADULT, false)
        }?.apply()
        reload()
    }

    fun setAdultSection(on: Boolean) {
        if (on && current.profile == SolinaProfile.CHILD) return
        prefs?.edit()?.apply {
            putBoolean(KEY_ADULT, on)
            // Enabling the adult section is itself the 18+ confirmation (item 14).
            if (on) putBoolean(KEY_AGE18, true)
        }?.apply()
        reload()
    }

    fun setProfile(profile: SolinaProfile) {
        prefs?.edit()?.apply {
            putString(KEY_PROFILE, profile.storedValue)
            if (profile == SolinaProfile.CHILD) putBoolean(KEY_ADULT, false)
        }?.apply()
        reload()
    }

    /** Item 17: the big stop switch. While on, gated actions are refused. */
    fun setStopAll(on: Boolean) {
        prefs?.edit()?.putBoolean(KEY_STOP_ALL, on)?.apply()
        reload()
        AuditLog.record("stop-all", if (on) "on" else "off", "done")
    }

    fun setLiveTranslate(on: Boolean) {
        prefs?.edit()?.putBoolean(KEY_LIVE_TRANSLATE, on)?.apply()
        reload()
    }

    fun setHandsFree(on: Boolean) {
        prefs?.edit()?.putBoolean(KEY_HANDS_FREE, on)?.apply()
        reload()
    }

    fun setWifiOnlyDownloads(on: Boolean) {
        prefs?.edit()?.putBoolean(KEY_WIFI_ONLY_DOWNLOADS, on)?.apply()
        reload()
    }

    /** Item 14: pick (or clear, with a blank id) the adult image provider/model. */
    fun setAdultImageProvider(providerId: String, model: String) {
        prefs?.edit()
            ?.putString(KEY_ADULT_IMAGE_PROVIDER, providerId)
            ?.putString(KEY_ADULT_IMAGE_MODEL, if (providerId.isBlank()) "" else model)
            ?.apply()
        reload()
    }

    fun setRootAccess(on: Boolean) {
        prefs?.edit()?.putBoolean(KEY_ROOT, on)?.apply()
        reload()
    }
}
