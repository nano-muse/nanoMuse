package io.github.nanomuse.speech

import com.openminis.app.data.model.LLMModel
import com.openminis.app.data.model.ModelEntry
import com.openminis.app.data.model.ProviderConfig
import com.openminis.app.data.model.ProviderCredential
import com.openminis.app.data.model.ProviderInstance
import com.openminis.app.data.model.ProviderType
import com.openminis.app.provider.voice.VoiceProvider
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.Request
import org.json.JSONObject
import java.io.IOException

/** ElevenLabs /v2/voices lists account voices, not synthesis models or the public library. */
internal object ElevenLabsVoices {
    private val hosts = setOf(
        "api.elevenlabs.io", "api.us.elevenlabs.io", "api.eu.residency.elevenlabs.io",
        "api.in.residency.elevenlabs.io", "api.sg.residency.elevenlabs.io",
    )
    private val retired = setOf(
        "21m00Tcm4TlvDq8ikWAM", "pNInz6obpgDQGcFmaJgB", "EXAVITQu4vr4xnSDxMaL", "ErXwobaYiN019PkySvjV",
    )

    fun retiredSeed(entry: ModelEntry): Boolean =
        !entry.isCustom && entry.baseModel.provider == "elevenlabs" && entry.baseModel.id in retired

    fun voice(id: String, name: String) = LLMModel(
        id = id, displayName = name, provider = "elevenlabs",
        inputModalities = listOf("text"), outputModalities = listOf("audio"),
    )

    fun isAccount(instance: ProviderInstance?): Boolean =
        instance?.providerType == ProviderType.openAI && instance.credentialType == ProviderCredential.apiKey &&
            endpoint(instance.customBaseURL) != null

    /** Older sync clients saved bare voice IDs as generic chat models. Keep local labels and pins. */
    fun asVoice(entry: ModelEntry): ModelEntry {
        val base = entry.baseModel
        val canonical = voice(base.id, base.displayName)
        return entry.copy(
            baseModel = base.copy(
                provider = canonical.provider,
                inputModalities = canonical.inputModalities,
                outputModalities = canonical.outputModalities,
            ),
            overrides = entry.overrides.copy(inputModalities = null, outputModalities = null),
        )
    }

    /** Called on a private working copy at startup and for synced IDs, even without Voices (read). */
    fun reconcile(
        config: ProviderConfig,
        instance: ProviderInstance,
        manualIds: List<String> = emptyList(),
        discardFetched: Boolean = false,
    ): Boolean {
        if (!isAccount(instance)) return false
        val pending = manualIds.toMutableSet()
        val removed = mutableSetOf<String>()
        var changed = false
        val entries = config.modelEntries.listIterator()
        while (entries.hasNext()) {
            val entry = entries.next()
            if (entry.providerInstanceId != instance.id) continue
            val custom = pending.remove(entry.baseModel.id) || entry.isCustom
            if (!custom && (discardFetched || entry.baseModel.id in retired)) {
                removed.add(entry.id)
                entries.remove()
                changed = true
                continue
            }
            val restored = asVoice(entry).copy(isCustom = custom)
            if (restored != entry) {
                entries.set(restored)
                changed = true
            }
        }
        if (removed.isNotEmpty()) {
            config.modelGroups.forEach { group -> group.memberEntryIds.removeAll { it in removed } }
            config.agentLoopModelEntryIds.removeAll { it in removed }
        }
        for (id in pending) {
            if (id.isBlank()) continue
            config.modelEntries.add(ModelEntry(instance.id, voice(id, id), isCustom = true))
            changed = true
        }
        return changed
    }

    /** A user may have named a voice locally before granting Voices (read). */
    fun excludingCustom(voices: List<LLMModel>, existing: List<ModelEntry>): List<LLMModel> {
        val custom = existing.filter { it.isCustom }.mapTo(mutableSetOf()) { it.baseModel.id }
        return voices.filterNot { it.id in custom }
    }

    fun endpoint(baseURL: String?): HttpUrl? {
        val base = baseURL?.trim()?.trimEnd('/')?.removeSuffix("/v1")?.lowercase() ?: return null
        if (hosts.none { base == "https://$it" }) return null
        return "$base/v2/voices".toHttpUrl().newBuilder()
            .addQueryParameter("voice_type", "non-default")
            .addQueryParameter("include_custom_rates", "false")
            .addQueryParameter("include_total_count", "false")
            .addQueryParameter("page_size", "100")
            .build()
    }

    private val client by lazy {
        VoiceProvider.httpClient.newBuilder().followRedirects(false).followSslRedirects(false).build()
    }

    /** Blocking, like the other vendor list clients. Never publish a partial refresh. */
    fun fetch(endpoint: HttpUrl, apiKey: String): List<LLMModel> = list(endpoint) { url ->
        val request = Request.Builder().url(url).header("xi-api-key", apiKey).build()
        client.newCall(request).execute().use { response ->
            if (!response.isSuccessful) throw IOException("ElevenLabs HTTP ${response.code}")
            response.body?.string().orEmpty()
        }
    }

    internal fun list(endpoint: HttpUrl, get: (HttpUrl) -> String): List<LLMModel> {
        val result = linkedMapOf<String, LLMModel>()
        val seen = mutableSetOf<String>()
        var url = endpoint
        while (true) {
            val page = JSONObject(get(url))
            val voices = page.getJSONArray("voices")
            for (i in 0 until voices.length()) {
                val item = voices.getJSONObject(i)
                val id = (item.opt("voice_id") as? String)?.trim() ?: throw IOException("Missing voice ID")
                if (id.isEmpty() || id in result || id in retired || item.optString("category") == "premade") continue
                val name = (item.opt("name") as? String)?.trim().orEmpty().ifBlank { id }
                result[id] = voice(id, name)
            }
            if (!page.getBoolean("has_more")) return result.values.toList()
            val next = page.opt("next_page_token") as? String
            if (next.isNullOrBlank() || !seen.add(next) || seen.size >= 50) {
                throw IOException("Incomplete ElevenLabs voice list")
            }
            url = endpoint.newBuilder().addQueryParameter("next_page_token", next).build()
        }
    }
}
