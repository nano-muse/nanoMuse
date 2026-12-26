package io.github.nanomuse.hands

import android.content.Context
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.os.Build
import android.provider.Settings
import com.openminis.app.MinisApp
import com.openminis.app.accessibility.MinisAccessibilityService
import com.openminis.app.data.model.ModelEntry
import com.openminis.app.data.model.ProviderInstance
import com.openminis.app.data.model.hasImageInput
import com.openminis.app.data.repository.ProviderRepository
import com.openminis.app.offload.ShizukuManager
import io.github.nanomuse.hands.pairing.HandsWireless
import io.github.nanomuse.cloud.NanoMuseCloud
import kotlinx.coroutines.channels.awaitClose
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.callbackFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

internal fun interface HandsStopTarget {
    fun requestStop(reason: String)
}

/**
 * The screen as a hand (0.1.12). Off by default; when the user switches it on and the three
 * prerequisites hold, the agent gets `nanomuse-hands` — a screenshot-driven operator that taps,
 * types and swipes in the apps that have no API — as the last rung of the ladder.
 *
 * The eyes are the screenshot alone: no accessibility tree is read for perception. The
 * accessibility service is the hand (gestures, the screenshot itself, the focused field to
 * type into) and nothing more.
 */
object Hands {
    private const val PREFS = "nanomuse"
    private const val KEY_ENABLED = "hands.enabled"
    private const val KEY_BACKGROUND = "hands.background_screen"
    private const val KEY_BACKGROUND_OVERLAY = "hands.background_overlay.v2"
    private const val KEY_OVERLAY_SCALE = "hands.overlay_scale"
    private const val KEY_MODEL = "hands.model_entry"
    const val MIN_OVERLAY_SCALE = 0.7f
    const val MAX_OVERLAY_SCALE = 1.3f
    const val DEFAULT_OVERLAY_SCALE = 1.0f
    const val DEEP_LINK = "minis://settings/hands"
    const val MIN_SDK = Build.VERSION_CODES.R
    const val BACKGROUND_MIN_SDK = Build.VERSION_CODES.UPSIDE_DOWN_CAKE
    const val BACKGROUND_MIN_SHIZUKU = 13

    /** How background screen runs appear over other apps when Background Screen is enabled. */
    enum class BackgroundOverlayMode(val id: String) {
        /** Default: no floating window while working; pops up only for approval or manual handover. */
        CHAT_ONLY("chat_only"),
        /** Starts collapsed as a compact floating pill with Expand and Stop. */
        COMPACT("compact"),
        /** Starts expanded with the live read-only screen preview window. */
        PREVIEW("preview");

        companion object {
            fun fromId(raw: String?): BackgroundOverlayMode =
                values().firstOrNull { it.id == raw } ?: CHAT_ONLY
        }
    }

    private fun prefs(context: Context): SharedPreferences = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    fun enabled(context: Context): Boolean = prefs(context).getBoolean(KEY_ENABLED, false)
    fun setEnabled(context: Context, on: Boolean) {
        prefs(context).edit().putBoolean(KEY_ENABLED, on).apply()
        if (!on) stopCurrent("Operating the screen was switched off.")
    }

    fun backgroundScreen(context: Context): Boolean = prefs(context).getBoolean(KEY_BACKGROUND, false)

    @Synchronized
    fun setBackgroundScreen(context: Context, on: Boolean) {
        if (!active.value) prefs(context).edit().putBoolean(KEY_BACKGROUND, on).apply()
    }

    fun backgroundOverlayMode(context: Context): BackgroundOverlayMode =
        BackgroundOverlayMode.fromId(prefs(context).getString(KEY_BACKGROUND_OVERLAY, null))

    @Synchronized
    fun setBackgroundOverlayMode(context: Context, mode: BackgroundOverlayMode) {
        if (!active.value) prefs(context).edit().putString(KEY_BACKGROUND_OVERLAY, mode.id).apply()
    }

    private val _overlayScale = MutableStateFlow(DEFAULT_OVERLAY_SCALE)
    val overlayScaleFlow: StateFlow<Float> = _overlayScale.asStateFlow()

    fun clampOverlayScale(raw: Float): Float =
        if (raw.isNaN()) DEFAULT_OVERLAY_SCALE else raw.coerceIn(MIN_OVERLAY_SCALE, MAX_OVERLAY_SCALE)

    fun overlayScale(context: Context): Float {
        val value = clampOverlayScale(prefs(context).getFloat(KEY_OVERLAY_SCALE, DEFAULT_OVERLAY_SCALE))
        _overlayScale.value = value
        return value
    }

    fun setOverlayScale(context: Context, scale: Float): Float {
        val clamped = clampOverlayScale(scale)
        prefs(context).edit().putFloat(KEY_OVERLAY_SCALE, clamped).apply()
        _overlayScale.value = clamped
        return clamped
    }

    /** The switch as a flow: the current value, then every change, wherever it is made. */
    fun enabledFlow(context: Context): Flow<Boolean> = callbackFlow {
        val p = prefs(context.applicationContext)
        val listener = SharedPreferences.OnSharedPreferenceChangeListener { _, key ->
            if (key == KEY_ENABLED) trySend(p.getBoolean(KEY_ENABLED, false))
        }
        p.registerOnSharedPreferenceChangeListener(listener)
        trySend(p.getBoolean(KEY_ENABLED, false))
        awaitClose { p.unregisterOnSharedPreferenceChangeListener(listener) }
    }

    /** The chosen screen model's entry id; null means "pick one" ([screenModel]). */
    fun modelEntryId(context: Context): String? = prefs(context).getString(KEY_MODEL, null)?.takeIf { it.isNotBlank() }
    /** Null forgets the choice: the screen's model follows the automatic order again. */
    fun setModelEntryId(context: Context, id: String?) {
        prefs(context).edit().apply { if (id == null) remove(KEY_MODEL) else putString(KEY_MODEL, id) }.apply()
    }

    // ── readiness ──────────────────────────────────────────────────────────

    internal fun missingScreenPermissions(serviceOn: Boolean, overlayOk: Boolean): List<String> = buildList {
        if (!serviceOn) add("Accessibility service is not running. Check Settings → Hands → Accessibility service")
        if (!overlayOk) add("Display over other apps is off. Check Settings → Hands → Display over other apps")
    }

    data class Readiness(
        val androidOk: Boolean,
        val serviceOn: Boolean,
        val overlayOk: Boolean,
        val model: ScreenModel?,
        val backgroundScreen: Boolean,
        val backgroundAndroidOk: Boolean,
        val secondaryDisplays: Boolean,
        val shizukuReady: Boolean,
        val backgroundBridgeReady: Boolean = shizukuReady,
        val wirelessPaired: Boolean = false,
    ) {
        private val requirementsMet get() = androidOk && serviceOn && overlayOk && model != null &&
            (!backgroundScreen || (backgroundAndroidOk && secondaryDisplays))
        val ready: Boolean get() = requirementsMet && (!backgroundScreen || backgroundBridgeReady)
        val canStart: Boolean get() = ready || (requirementsMet && backgroundScreen && wirelessPaired)

        fun missing(): List<String> = buildList {
            if (backgroundScreen && !backgroundAndroidOk) add("background screen requires Android 14 or newer")
            else if (!androidOk) add("Android 11 or newer is required")
            addAll(missingScreenPermissions(serviceOn, overlayOk))
            if (model == null) add("no model that can see pictures is configured")
            if (backgroundScreen && !secondaryDisplays) add("this device does not support activities on secondary displays")
            if (backgroundScreen && !backgroundBridgeReady) add("authorize the background screen connection in Screen Operation settings")
        }
    }

    fun readiness(context: Context): Readiness = Readiness(
        androidOk = Build.VERSION.SDK_INT >= MIN_SDK,
        serviceOn = MinisAccessibilityService.getInstance() != null,
        overlayOk = Settings.canDrawOverlays(context),
        model = screenModel(context),
        backgroundScreen = backgroundScreen(context),
        backgroundAndroidOk = Build.VERSION.SDK_INT >= BACKGROUND_MIN_SDK,
        secondaryDisplays = context.packageManager.hasSystemFeature(PackageManager.FEATURE_ACTIVITIES_ON_SECONDARY_DISPLAYS),
        shizukuReady = ShizukuManager.snapshot.value.let { it.state == ShizukuManager.State.READY && it.version >= BACKGROUND_MIN_SHIZUKU },
        backgroundBridgeReady = HandsDisplayHost.isReady(),
        wirelessPaired = HandsWireless.hasIdentity(context),
    )

    /** Usable right now: switched on and every prerequisite in place. */
    fun usable(context: Context): Boolean = enabled(context) && readiness(context).canStart

    // ── the screen model ───────────────────────────────────────────────────

    /** How the screen model was arrived at, for the settings page to say. */
    enum class Why { CHOSEN, CHAT_PROVIDER, MENU, DEFAULT, CHAT, GROUP, VISION_GROUP, ANY }

    /**
     * The own-key fallback for the hands (contract C4): `qwen3.8-27b` on 阿里云百炼,
     * `qwen/qwen3.8-27b` on OpenRouter. Cloud names and recommends its screen model in the
     * menu instead. The chat model is a separate setting.
     */
    val DEFAULT_MODEL_IDS = listOf("qwen3.8-27b", "qwen/qwen3.8-27b")

    /** A model that sees pictures, with the key to call it. */
    data class ScreenModel(val instance: ProviderInstance, val entry: ModelEntry, val apiKey: String, val why: Why = Why.ANY) {
        val label: String get() = entry.model.displayName.ifBlank { entry.model.id } + " · " + instance.label.ifBlank { instance.providerType.name }
        val modelId: String get() = entry.model.id
    }

    /**
     * Every enabled model that declares image input, for the picker — of providers whose
     * vendor has vision models (contract C11, [io.github.nanomuse.cloud.Capabilities]; a
     * provider the catalogue does not know is taken at its models' word).
     */
    fun visionEntries(context: Context): List<Pair<ProviderInstance, ModelEntry>> {
        val repo = repo(context) ?: return emptyList()
        val cfg = repo.config.value
        return cfg.modelEntries.filter { !it.isHidden && it.model.hasImageInput }.mapNotNull { e ->
            cfg.instances.firstOrNull { it.id == e.providerInstanceId && it.isEnabled && sees(context, it) }?.let { it to e }
        }
    }

    /** The vendor of [inst] has models that see (C11); true for an endpoint the catalogue does not know. */
    fun sees(context: Context, inst: ProviderInstance): Boolean =
        io.github.nanomuse.cloud.Capabilities.allows(context, inst, io.github.nanomuse.cloud.ProviderCatalogue.VISION)

    /** No configured provider has a model that sees the screen: the one sentence that says so (C11), or null when one has. */
    fun unavailableLine(context: Context): String? =
        if (visionEntries(context).isEmpty()) io.github.nanomuse.cloud.Capabilities.unavailableLine(context, io.github.nanomuse.cloud.ProviderCatalogue.VISION) else null

    /**
     * The model that looks at the screen — the *hands model*, a setting of its own beside the
     * chat model (contract C4) — in the order of the Models page (0.1.41, [io.github.nanomuse.models.SlotOrder]):
     * the one chosen in Settings → Models (or → Hands); the chat provider's own model for the
     * screen (the catalogue's `defaults.hands`, else its first model that sees) when the chat
     * provider is the person's own and sees — the relay never jumps ahead of a provider the
     * person chose; nanoMuse Cloud's model for the screen (what the relay recommends
     * `for: gui`), when signed in; the own-key default (`qwen3.8-27b`
     * on 百炼, `qwen/qwen3.8-27b` on OpenRouter); then, for a set-up with none of those, the
     * chat model the person last picked when it sees, the first sighted member of the default
     * group, the Vision Group, and last any enabled vision model, preferring names that say so
     * (`vl`, `vision`) — but never one of the Cloud's catalog models the person did not pick,
     * so a member is not quietly billed for `qwen-vl-max` because its name has `vl` in it.
     * Null when none of the user's models sees. [automatic] leaves the choice aside and answers
     * what the rest of the order gives now, for the picker's *Automatic* row.
     */
    fun screenModel(context: Context, automatic: Boolean = false): ScreenModel? {
        val repo = repo(context) ?: return null
        val cfg = repo.config.value
        fun usable(inst: ProviderInstance?, entry: ModelEntry?, why: Why): ScreenModel? {
            if (inst == null || entry == null || !inst.isEnabled || !entry.model.hasImageInput || !sees(context, inst)) return null
            val key = repo.usableApiKey(inst) ?: return null
            return ScreenModel(inst, entry, key, why)
        }
        fun byEntry(entry: ModelEntry?, why: Why): ScreenModel? =
            entry?.let { e -> usable(cfg.instances.firstOrNull { it.id == e.providerInstanceId }, e, why) }
        if (!automatic) modelEntryId(context)?.let { id -> byEntry(cfg.modelEntries.firstOrNull { it.id == id }, Why.CHOSEN) }?.let { return it }
        val cloud = NanoMuseCloud.instance(context)
        // the chat provider's own model for the screen, when the chat provider is the
        // person's own and sees: `defaults.hands` of the catalogue, else its first that sees
        io.github.nanomuse.models.ModelSlots.ownChatInstance(context)?.takeIf { sees(context, it) }?.let { own ->
            val wanted = io.github.nanomuse.models.ModelSlots.defaultOf(context, own, io.github.nanomuse.models.ModelSlots.Slot.HANDS)
            val sighted = cfg.modelEntries.filter { it.providerInstanceId == own.id && !it.isHidden && it.model.hasImageInput }
            (sighted.firstOrNull { wanted != null && it.model.id.equals(wanted, ignoreCase = true) } ?: sighted.firstOrNull())
                ?.let { byEntry(it, Why.CHAT_PROVIDER) }
        }?.let { return it }
        if (cloud != null) {
            NanoMuseCloud.sightedModelId(context)?.let { sighted ->
                byEntry(cfg.modelEntries.firstOrNull { it.providerInstanceId == cloud.id && it.model.id == sighted && !it.isHidden }, Why.MENU)
            }?.let { return it }
        }
        // the hands' default under a key of the person's own (Bailian, OpenRouter, a relay of
        // their own): the entry has to be there already — nothing is added behind their back
        DEFAULT_MODEL_IDS.firstNotNullOfOrNull { wanted ->
            cfg.modelEntries.filter { !it.isHidden && it.model.id.equals(wanted, ignoreCase = true) }
                .firstNotNullOfOrNull { byEntry(it, Why.DEFAULT) }
        }?.let { return it }
        byEntry(repo.lastUsedVisibleEntry(), Why.CHAT)?.let { return it }
        val defaultGroup = cfg.modelGroups.firstOrNull { it.id == cfg.defaultPrimaryGroupId } ?: cfg.modelGroups.firstOrNull()
        defaultGroup?.memberEntryIds?.firstNotNullOfOrNull { id ->
            byEntry(cfg.modelEntries.firstOrNull { it.id == id }, Why.GROUP)
        }?.let { return it }
        repo.resolveVisionCandidates().firstNotNullOfOrNull { (inst, e) -> usable(inst, e, Why.VISION_GROUP) }?.let { return it }
        val all = visionEntries(context)
            .filter { (inst, e) -> inst.id != cloud?.id || !NanoMuseCloud.isCatalogModel(context, e.model.id) }
            .mapNotNull { (inst, e) -> usable(inst, e, Why.ANY) }
        return all.firstOrNull { Regex("vl|vision", RegexOption.IGNORE_CASE).containsMatchIn(it.modelId) } ?: all.firstOrNull()
    }

    private fun repo(context: Context): ProviderRepository? = (context.applicationContext as? MinisApp)?.providerRepositoryOrNull

    // ── a run in progress ──────────────────────────────────────────────────

    /** True while the hands are working; the settings page and the overlay observer read it. */
    private val _active = MutableStateFlow(false)
    val active: StateFlow<Boolean> = _active.asStateFlow()
    internal fun setActive(on: Boolean) { _active.value = on }

    /**
     * Takes the hands for a run: true when they were free, false when another run holds them.
     * One atomic step, so two `nanomuse-hands run` arriving together cannot both start; the
     * native handler releases them after validation, execution and cleanup.
     */
    @Synchronized internal fun claim(): Boolean = _active.compareAndSet(expect = false, update = true)

    private data class CurrentRun(
        val target: HandsStopTarget,
        val sessionId: String?,
        val runId: String,
    )

    /** The owner is attached immediately after [claim], before validation or model work begins. */
    @Volatile private var current: CurrentRun? = null

    @Synchronized
    internal fun attachCurrent(target: HandsStopTarget, sessionId: String?, runId: String) {
        check(active.value) { "Attach a screen run only after claiming the hands." }
        current = CurrentRun(target, sessionId, runId)
    }

    /** An old run finishing cannot detach a newer owner. */
    @Synchronized
    internal fun releaseCurrent(target: HandsStopTarget) {
        if (current?.target === target) current = null
    }

    /** Ends whichever run owns the screen; used by the overlay and the settings page. */
    fun stopCurrent(reason: String = "stopped from the app") {
        current?.target?.requestStop(reason)
    }

    /** Chat Stop is scoped to that chat and cannot stop another session's screen run. */
    fun stopCurrentForSession(sessionId: String, reason: String = "stopped from this chat"): Boolean {
        val run = current?.takeIf { it.sessionId == sessionId } ?: return false
        run.target.requestStop(reason)
        return true
    }

    // ── what the agent is told ─────────────────────────────────────────────

    /**
     * The system-prompt paragraph: the ladder, and the CLI when the hands are usable. English,
     * like the rest of the prompt; honest about what is off so the agent explains and links the
     * setting instead of pretending to tap.
     */
    fun promptParagraph(context: Context): String {
        val on = enabled(context)
        val r = readiness(context)
        return buildString {
            append("## Apps without an API — the ladder (nanoMuse)\n")
            append("Most everyday apps here (12306, 微信, 支付宝, 美团, 淘宝, 京东…) have no API. Climb in this order and say which rung you are on before you start: ")
            append("(1) a skill, a CLI or an MCP server; (2) the page fetched with the user's login or `browser_use`; (3) the phone's own screen, last. ")
            append("A task is rarely all screen. Find the number with a command and the button with the screen. The app checks permission before acting.\n")
            if (on && r.canStart) {
                val appArgument = if (r.backgroundScreen) "--app \"<app name or package>\"" else "[--app \"<app name>\"]"
                append("Use `hands_run` when it is available. Give it one clear task and the app name or package for a background screen run. ")
                append("The equivalent CLI is `nanomuse-hands run --task \"<one clear task>\" $appArgument` ")
                append("(screen model: ${r.model?.label}). It looks at screenshots, never the accessibility tree, and taps, types and swipes. ")
                if (r.backgroundScreen) {
                    append("A secure floating screen opens automatically with Stop, pause and phone handover; the originating chat shows safe live progress. ")
                    append("Background screen is selected. Use an exact package name or a unique installed app label from `nanomuse-hands apps`. Stay in that app and never go Home. If the user needs to act in the app, they can take over the open task using the floating screen. Relay the needs_user result and wait. Never switch to the main screen or ask for a password, code or card number. ")
                } else {
                    append("A capsule with Stop shows the user what it does. ")
                    append("It never types passwords, codes or card numbers: for a login or a code it hands the phone to the user and waits. ")
                }
                append("Hands uses the Safety level under Settings → Permissions. Background screen controls where Hands operates. ")
                append("It returns JSON: `outcome` is done (with `answer`), stopped (the user tapped Stop — do not restart it), needs_user (`question` — relay it and wait), infeasible or failed (with `message`); `last_screen` is a picture you can show with `![screen](<last_screen>)`. ")
                append("CLI exit 4 means the run stopped, could not finish, or needs the user. Read the JSON for the reason. Report verified changes and any outstanding or unverified steps. Count a send only when the app confirms it. Do not retry a stopped or unverified send. ")
                append("Keep the complete JSON result: do not pipe nanomuse-hands run through head or tail. Save it to a file or parse named fields with jq, preserving ok, outcome, steps, last_screen and the answer, message or question. ")
                append("Tell the user in one line that you are about to use the screen and which app, then run it; give one task per run, and never a payment as the task. `nanomuse-hands apps` lists the installed apps; `nanomuse-hands status` says what is set up.")
            } else if (on) {
                val missing = r.missing().joinToString(", ")
                val selectedScreen = if (r.backgroundScreen) "The background screen" else "The screen"
                append("$selectedScreen is switched on but not usable yet ($missing). If a task needs it, say so in one line and give the link [Hands]($DEEP_LINK) — it opens the setting; do not try android-a11y-cli instead.")
            } else {
                append("Operating the phone's screen is switched off (the default). If a task can only be done on the screen, say so in one line and give the link [Hands]($DEEP_LINK) so the user can switch it on; do not try android-a11y-cli instead, and do not pretend.")
            }
        }
    }
}
