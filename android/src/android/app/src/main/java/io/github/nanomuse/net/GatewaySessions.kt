package io.github.nanomuse.net

import android.content.Context
import android.content.SharedPreferences
import com.openminis.app.data.model.ProviderCredential
import com.openminis.app.data.model.ProviderInstance
import com.openminis.app.data.model.ProviderType
import io.github.nanomuse.cloud.Provenance
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.Interceptor
import okhttp3.Request
import okhttp3.Response
import okio.ByteString.Companion.encodeUtf8
import java.util.UUID
import kotlin.coroutines.CoroutineContext

/** Device-only opt-in. Exporting or syncing provider settings never opts another phone in. */
internal class GatewaySessions private constructor(
    private val prefs: SharedPreferences,
    private val id: String,
    base: HttpUrl,
) {
    private val scope = "$id\n$base".encodeUtf8().sha256().hex() + ":"
    private val chat = base.newBuilder().addPathSegments("chat/completions").build()
    private val responses = base.newBuilder().addPathSegment("responses").build()
    private val seed: String?
        get() = prefs.getString(id, null)?.takeIf { it.startsWith(scope) }

    var enabled: Boolean
        get() = seed != null
        set(value) {
            if (!value) prefs.edit().remove(id).apply()
            else if (!enabled) prefs.edit().putString(id, scope + UUID.randomUUID()).apply()
        }

    fun tag(request: Request, context: CoroutineContext): Request {
        val salt = seed ?: return request
        val session = context[Provenance.Session] ?: return request
        val sid = session.cacheSessionId
        // Only chat view models install a turn counter. Exclude screen tasks and unsaved drafts.
        if (session.turns == null || context[Provenance.Hands] != null ||
            sid.isBlank() || sid.startsWith("__new__") || request.header(HEADER) != null ||
            (request.url != chat && request.url != responses)
        ) return request
        val label = "$salt\n$sid".encodeUtf8().sha256().hex().take(32)
        return request.newBuilder()
            .tag(Target::class.java, Target(request.url, label) { seed == salt }).build()
    }

    private class Target(val url: HttpUrl, val label: String, val active: () -> Boolean)

    companion object : Interceptor {
        private const val PREFS = "nanomuse_gateway_sessions"
        private const val HEADER = "X-Session-Id"

        fun forProvider(context: Context?, instance: ProviderInstance): GatewaySessions? {
            if (context == null || instance.credentialType != ProviderCredential.apiKey ||
                instance.azureMode || instance.customBaseURL.isNullOrBlank() ||
                (instance.providerType != ProviderType.openAI && instance.providerType != ProviderType.openAIResponses)
            ) return null
            val base = instance.effectiveBaseURL?.toHttpUrlOrNull() ?: return null
            if (base.username.isNotEmpty() || base.password.isNotEmpty() ||
                base.query != null || base.fragment != null ||
                base.host == "api.openai.com" || base.host == "chatgpt.com" ||
                OwnProviderProxy.isRelay(base.toString()) ||
                (!base.isHttps && !LanOnly.isLocal(base.host))
            ) return null
            return GatewaySessions(context.getSharedPreferences(PREFS, Context.MODE_PRIVATE), instance.id, base)
        }

        fun forget(context: Context, id: String) {
            context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().remove(id).apply()
        }

        // Network interceptors run again on redirects. Never forward a label to a different URL.
        override fun intercept(chain: Interceptor.Chain): Response {
            val request = chain.request()
            val target = request.tag(Target::class.java) ?: return chain.proceed(request)
            val builder = request.newBuilder().removeHeader(HEADER)
            if (request.method == "POST" && request.url == target.url && target.active()) {
                builder.header(HEADER, target.label)
            }
            return chain.proceed(builder.build())
        }
    }
}
