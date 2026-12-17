package io.github.nanomuse.solina

import android.content.Context
import com.openminis.app.offload.MinisNotificationListenerService

/**
 * Messengers and invisible reading (items 3 and 10).
 *
 * Each messenger is enabled separately by the user. Reading defaults to invisible:
 * messages are read from notifications, which sends no read receipt and leaves the
 * chat unread on the phone. Opening a chat (which can mark messages read) needs the
 * user's permission, once or always for that app, and is revocable here.
 *
 * Honest limits: notification text can be truncated or hidden by the messenger's own
 * privacy settings, and WhatsApp/Bale/Eitaa/Rubika offer no complete invisible-read
 * API. Telegram has the best official route. Where invisible reading cannot see the
 * full message, the agent must say so and ask before opening anything.
 */
object Messengers {

    data class App(
        val id: String,
        val label: String,
        val packages: List<String>,
    )

    val apps = listOf(
        App("telegram", "Telegram", listOf("org.telegram.messenger", "org.telegram.messenger.web", "org.thunderdog.challegram")),
        App("bale", "Bale", listOf("ir.nasim")),
        App("eitaa", "Eitaa", listOf("ir.eitaa.messenger")),
        App("rubika", "Rubika", listOf("app.rbmain.a")),
        App("whatsapp", "WhatsApp", listOf("com.whatsapp", "com.whatsapp.w4b")),
        App("instagram", "Instagram", listOf("com.instagram.android")),
        App("signal", "Signal", listOf("org.thoughtcrime.securesms")),
    )

    fun appForPackage(pkg: String): App? = apps.firstOrNull { pkg in it.packages }

    // Per-app switches live in the same prefs file as the other Solina settings.
    private fun prefs(context: Context) =
        context.getSharedPreferences(SolinaPrefs.PREFS_NAME, Context.MODE_PRIVATE)

    fun isEnabled(context: Context, app: App): Boolean =
        prefs(context).getBoolean("messenger.${app.id}", false)

    fun setEnabled(context: Context, app: App, on: Boolean) {
        prefs(context).edit().putBoolean("messenger.${app.id}", on).apply()
        AuditLog.record("messenger", "${app.label} ${if (on) "enabled" else "disabled"}", "done")
    }

    /** Always-open permission for one app. Default false: invisible reading only. */
    fun mayOpen(context: Context, app: App): Boolean =
        prefs(context).getBoolean("messenger.open.${app.id}", false)

    fun setMayOpen(context: Context, app: App, on: Boolean) {
        prefs(context).edit().putBoolean("messenger.open.${app.id}", on).apply()
        AuditLog.record("messenger-open", "${app.label} ${if (on) "always" else "ask"}", "done")
    }

    fun enabledApps(context: Context): List<App> = apps.filter { isEnabled(context, it) }

    data class InvisibleMessage(
        val appLabel: String,
        val chat: String,
        val text: String,
        val atMillis: Long,
    )

    /**
     * Reads currently posted notifications from enabled messengers without opening
     * anything: no read receipt, the chats stay unread in their apps.
     */
    fun readInvisible(context: Context): List<InvisibleMessage> {
        val active = MinisNotificationListenerService.getActiveNotifications()
            ?: return emptyList()
        val enabled = enabledApps(context).map { it.id }.toSet()
        if (enabled.isEmpty()) return emptyList()
        val out = mutableListOf<InvisibleMessage>()
        for (sbn in active) {
            val app = appForPackage(sbn.packageName) ?: continue
            if (app.id !in enabled) continue
            val extras = sbn.notification.extras
            val title = extras.getCharSequence("android.title")?.toString().orEmpty()
            val text = listOf("android.bigText", "android.text", "android.subText")
                .firstNotNullOfOrNull { key ->
                    extras.getCharSequence(key)?.toString()?.takeIf { it.isNotBlank() }
                } ?: continue
            out += InvisibleMessage(app.label, title, text, sbn.postTime)
        }
        return out.distinctBy { Triple(it.appLabel, it.chat, it.text) }
            .sortedByDescending { it.atMillis }
    }

    /** Words that make a message worth reading aloud in hands-free mode (item 20). */
    private val importantWords = listOf(
        "فوری", "مهم", "امروز", "فردا", "ساعت", "جلسه", "پرداخت", "رمز", "کد",
        "urgent", "important", "meeting", "payment", "code",
    )

    private var speaker: com.openminis.app.speech.TextToSpeechManager? = null

    /** Hands-free read-aloud (item 20), one shared on-device voice. */
    fun speakAloud(context: Context, text: String) {
        val tts = speaker ?: com.openminis.app.speech.TextToSpeechManager()
            .also { it.init(context.applicationContext) }
            .also { speaker = it }
        tts.speakQueued(text)
    }

    fun looksImportant(text: String): Boolean {
        val lower = text.lowercase()
        return importantWords.any { it in lower }
    }
}
