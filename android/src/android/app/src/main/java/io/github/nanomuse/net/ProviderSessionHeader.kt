package io.github.nanomuse.net

import android.content.Context
import android.content.SharedPreferences
import com.openminis.app.data.model.ProviderCredential
import com.openminis.app.data.model.ProviderInstance
import com.openminis.app.data.model.ProviderType
import com.openminis.app.provider.LLMProvider
import com.openminis.app.provider.anthropic.AnthropicProvider
import com.openminis.app.provider.gemini.GeminiProvider
import com.openminis.app.provider.openai.OpenAIProvider
import io.github.nanomuse.cloud.NanoMuseCloud
import io.github.nanomuse.cloud.Provenance
import okhttp3.Request
import java.util.UUID
import kotlin.coroutines.CoroutineContext

/**
 * Minimal persistence abstraction for [ProviderSessionHeaderStore], allowing pure-JVM unit tests
 * without an Android [Context].
 */
interface SessionHeaderKeyValueStore {
    fun getBoolean(key: String, defaultValue: Boolean): Boolean
    fun putBoolean(key: String, value: Boolean)
    fun getString(key: String): String?
    fun putString(key: String, value: String)
    fun keys(): Set<String>
    fun removeAll(keys: Collection<String>)
}

internal class SharedPrefsSessionHeaderStore(
    private val prefs: SharedPreferences,
) : SessionHeaderKeyValueStore {
    override fun getBoolean(key: String, defaultValue: Boolean): Boolean =
        prefs.getBoolean(key, defaultValue)

    override fun putBoolean(key: String, value: Boolean) {
        prefs.edit().putBoolean(key, value).apply()
    }

    override fun getString(key: String): String? = prefs.getString(key, null)

    override fun putString(key: String, value: String) {
        prefs.edit().putString(key, value).apply()
    }

    override fun keys(): Set<String> = prefs.all.keys.toSet()

    override fun removeAll(keys: Collection<String>) {
        if (keys.isEmpty()) return
        prefs.edit().apply { keys.forEach { remove(it) } }.apply()
    }
}

/**
 * Per-provider opt-in store for opaque, persisted per-(chat, provider) session tokens.
 *
 * Keys use length-prefixed provider ids (`token:<providerLen>:<providerId>:<chatSessionId>`) so
 * clearing a single provider or a single chat stays exact even if an identifier contains `:`.
 */
class ProviderSessionHeaderStore(
    private val storage: SessionHeaderKeyValueStore,
    private val tokenGenerator: () -> String = { UUID.randomUUID().toString() },
) {
    private val lock = Any()

    fun isEnabled(providerId: String): Boolean {
        if (providerId.isBlank()) return false
        return synchronized(lock) { storage.getBoolean(enabledKey(providerId), false) }
    }

    fun setEnabled(providerId: String, enabled: Boolean) {
        if (providerId.isBlank()) return
        synchronized(lock) { storage.putBoolean(enabledKey(providerId), enabled) }
    }

    /**
     * Returns the stable opaque token for ([providerId], [chatSessionId]) when the provider has
     * opted in, generating and persisting a fresh UUIDv4 on first use. Returns `null` when off,
     * when either id is blank, or for an unpersisted draft (`__new__*`).
     */
    fun tokenFor(providerId: String, chatSessionId: String): String? {
        if (providerId.isBlank() || chatSessionId.isBlank() || chatSessionId.startsWith(DRAFT_PREFIX)) {
            return null
        }
        synchronized(lock) {
            if (!storage.getBoolean(enabledKey(providerId), false)) return null
            val key = tokenKey(providerId, chatSessionId)
            val existing = storage.getString(key)?.takeIf { it.isNotBlank() }
            if (existing != null) return existing
            val minted = tokenGenerator()
            storage.putString(key, minted)
            return minted
        }
    }

    /** Drops all persisted tokens for a deleted chat across every provider. */
    fun clearSession(chatSessionId: String) {
        if (chatSessionId.isBlank()) return
        synchronized(lock) {
            val matching = storage.keys().filter { sessionIdOfTokenKey(it) == chatSessionId }
            if (matching.isNotEmpty()) storage.removeAll(matching)
        }
    }

    /** Drops the opt-in flag and every persisted token for a removed provider instance. */
    fun clearProvider(providerId: String) {
        if (providerId.isBlank()) return
        synchronized(lock) {
            val prefix = tokenPrefixForProvider(providerId)
            val eKey = enabledKey(providerId)
            val matching = storage.keys().filter { it == eKey || it.startsWith(prefix) }
            if (matching.isNotEmpty()) storage.removeAll(matching)
        }
    }

    companion object {
        internal const val DRAFT_PREFIX = "__new__"
        private const val ENABLED_PREFIX = "enabled:"
        private const val TOKEN_PREFIX = "token:"

        private fun enabledKey(providerId: String): String = "$ENABLED_PREFIX$providerId"

        private fun tokenPrefixForProvider(providerId: String): String =
            "$TOKEN_PREFIX${providerId.length}:$providerId:"

        private fun tokenKey(providerId: String, chatSessionId: String): String =
            "${tokenPrefixForProvider(providerId)}$chatSessionId"

        internal fun sessionIdOfTokenKey(key: String): String? {
            if (!key.startsWith(TOKEN_PREFIX)) return null
            val rest = key.substring(TOKEN_PREFIX.length)
            val sep = rest.indexOf(':')
            if (sep <= 0) return null
            val providerLen = rest.substring(0, sep).toIntOrNull() ?: return null
            if (providerLen <= 0) return null
            val afterLen = sep + 1 + providerLen
            if (afterLen >= rest.length || rest[afterLen] != ':') return null
            return rest.substring(afterLen + 1)
        }
    }
}

/**
 * Opt-in per-provider `X-Session-Id` header for gateway request logging (Issue #1066).
 *
 * Off by default. When enabled on a provider instance, each chat request running under a
 * [Provenance.Session] carries a persisted random UUIDv4 scoped to `(chatSessionId, providerId)`
 * so a gateway can group requests per conversation without correlating chats across providers.
 * Local-only: kept in its own [SharedPreferences] file, never synced or exported.
 */
object ProviderSessionHeader {
    const val HEADER = "X-Session-Id"
    private const val PREFS = "nanomuse_provider_session_header"

    /**
     * OAuth provider types whose official endpoints validate strict client header fingerprints
     * (Codex OAuth, Claude Code OAuth, Gemini Cloud Code Assist) unless redirected to a custom
     * base URL.
     */
    private val OFFICIAL_OAUTH_FINGERPRINT_TYPES = setOf(
        ProviderType.openAI,
        ProviderType.openAIResponses,
        ProviderType.anthropic,
        ProviderType.gemini,
    )

    @Volatile
    private var store: ProviderSessionHeaderStore? = null

    fun initialize(context: Context) {
        if (store != null) return
        synchronized(this) {
            if (store != null) return
            val prefs = context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            store = ProviderSessionHeaderStore(SharedPrefsSessionHeaderStore(prefs))
        }
    }

    internal fun setStoreForTests(testStore: ProviderSessionHeaderStore?) {
        synchronized(this) {
            store = testStore
        }
    }

    /** Whether the opt-in session header applies to [instance]. */
    fun supports(context: Context?, instance: ProviderInstance): Boolean =
        supports(instance, isCloud = context != null && NanoMuseCloud.instance(context)?.id == instance.id)

    internal fun supports(instance: ProviderInstance, isCloud: Boolean): Boolean {
        if (isCloud || !instance.providerType.isUsable) return false
        if (instance.credentialType == ProviderCredential.oauth &&
            instance.customBaseURL.isNullOrBlank() &&
            instance.providerType in OFFICIAL_OAUTH_FINGERPRINT_TYPES
        ) {
            return false
        }
        return true
    }

    fun isEnabled(context: Context, providerId: String): Boolean {
        initialize(context)
        return store?.isEnabled(providerId) == true
    }

    fun setEnabled(context: Context, providerId: String, enabled: Boolean) {
        initialize(context)
        store?.setEnabled(providerId, enabled)
    }

    /** Tags a freshly built provider with its owning instance id so request builders can consult the toggle live. */
    fun bind(context: Context?, instance: ProviderInstance, provider: LLMProvider) {
        if (context != null) initialize(context)
        if (!supports(context, instance)) return
        when (provider) {
            is OpenAIProvider -> provider.sessionHeaderInstanceId = instance.id
            is AnthropicProvider -> provider.sessionHeaderInstanceId = instance.id
            is GeminiProvider -> provider.sessionHeaderInstanceId = instance.id
        }
    }

    /** Resolves the `X-Session-Id` value for [providerId] in the current coroutine [context], or `null`. */
    fun headerValue(providerId: String?, context: CoroutineContext): String? {
        val pid = providerId?.takeIf { it.isNotBlank() } ?: return null
        val sessionId = Provenance.sessionIn(context) ?: return null
        return store?.tokenFor(pid, sessionId)
    }

    /** Attaches `X-Session-Id` to [builder] when [providerId] opted in and [context] carries a persisted chat session. */
    fun apply(builder: Request.Builder, providerId: String?, context: CoroutineContext) {
        headerValue(providerId, context)?.let { builder.header(HEADER, it) }
    }

    fun clearSession(chatSessionId: String) {
        store?.clearSession(chatSessionId)
    }

    fun clearProvider(providerId: String) {
        store?.clearProvider(providerId)
    }
}
