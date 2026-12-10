package io.github.nanomuse.cloud

import android.content.Context
import com.openminis.app.BuildConfig
import org.json.JSONObject

/**
 * Secret-free gate and credential resolver for Google Gemini OAuth on Android.
 *
 * Google ended consumer Gemini CLI OAuth on June 18, 2026; personal Google accounts should use
 * a Google AI Studio API key instead. Builds configured at build time via
 * `app/provider-customization.properties` (`GEMINI_OAUTH_CLIENT_ID` /
 * `GEMINI_OAUTH_CLIENT_SECRET`) or users who supply their own Google Cloud OAuth Desktop
 * client via [configure] unlock OAuth sign-in for Gemini Code Assist Enterprise / GCP projects.
 * Public builds ship empty values (zero embedded secrets) and hide the OAuth tab so users never
 * hit a dead button.
 */
object GeminiSignIn {
    private const val PREFS = "nanomuse_gemini_oauth"
    private const val KEY_CLIENT_ID = "client_id"
    private const val KEY_CLIENT_SECRET = "client_secret"

    const val MISSING =
        "Gemini OAuth requires Google Cloud OAuth Desktop client credentials (Google ended consumer Gemini CLI OAuth on June 18, 2026). Add Google Gemini with an AI Studio API key instead."

    @Volatile private var appContext: Context? = null

    fun init(context: Context) {
        appContext = context.applicationContext
    }

    fun configure(context: Context, clientId: String, clientSecret: String) {
        val app = context.applicationContext
        appContext = app
        app.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
            .putString(KEY_CLIENT_ID, clientId.trim())
            .putString(KEY_CLIENT_SECRET, clientSecret.trim())
            .apply()
    }

    fun clear(context: Context) {
        val app = context.applicationContext
        appContext = app
        app.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().clear().apply()
    }

    fun clientId(context: Context? = appContext): String {
        val custom = context?.applicationContext
            ?.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            ?.getString(KEY_CLIENT_ID, "")
            ?.trim()
            .orEmpty()
        if (custom.isNotEmpty()) return custom
        return BuildConfig.GEMINI_OAUTH_CLIENT_ID.trim()
    }

    fun clientSecret(context: Context? = appContext): String {
        val custom = context?.applicationContext
            ?.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            ?.getString(KEY_CLIENT_SECRET, "")
            ?.trim()
            .orEmpty()
        if (custom.isNotEmpty()) return custom
        return BuildConfig.GEMINI_OAUTH_CLIENT_SECRET.trim()
    }

    val available: Boolean
        get() = isAvailable(appContext)

    fun isAvailable(context: Context? = appContext): Boolean =
        isConfigured(clientId(context), clientSecret(context))

    internal fun isConfigured(id: String, secret: String): Boolean {
        val cleanId = id.trim()
        val cleanSecret = secret.trim()
        if (cleanId.isEmpty() || cleanSecret.isEmpty()) return false
        if (cleanSecret.contains("xxxx", ignoreCase = true)) return false
        return true
    }

    /** Extract the GCP project id across Cloud Code Assist response shapes. */
    internal fun extractProjectId(json: JSONObject): String? {
        for (key in listOf("cloudaicompanionProject", "gcpProjectId", "projectId")) {
            val v = json.optString(key, "").trim()
            if (v.isNotEmpty()) return v
        }
        val projectStr = json.optString("project", "").trim()
        if (projectStr.isNotEmpty()) return projectStr.substringAfterLast('/')
        val projectObj = json.optJSONObject("project")
        if (projectObj != null) {
            for (key in listOf("id", "projectId", "name")) {
                val v = projectObj.optString(key, "").trim()
                if (v.isNotEmpty()) return v.substringAfterLast('/')
            }
        }
        return null
    }
}
