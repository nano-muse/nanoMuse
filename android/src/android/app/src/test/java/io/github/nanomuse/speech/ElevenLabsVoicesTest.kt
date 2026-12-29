package io.github.nanomuse.speech

import com.openminis.app.data.model.LLMModel
import com.openminis.app.data.model.ModelEntry
import com.openminis.app.data.model.ModelGroup
import com.openminis.app.data.model.ModelOverrides
import com.openminis.app.data.model.ProviderConfig
import com.openminis.app.data.model.ProviderCredential
import com.openminis.app.data.model.ProviderInstance
import com.openminis.app.data.model.ProviderType
import com.openminis.app.data.model.VoiceProviderTemplate
import com.openminis.app.data.model.hasAudioOutput
import com.openminis.app.data.model.isVoiceTemplateSeedShape
import com.openminis.app.provider.voice.ElevenLabsVoiceProvider
import com.openminis.app.provider.voice.VoiceOutputRequest
import com.openminis.app.provider.voice.VoiceProviderException
import com.openminis.app.provider.voice.VoiceProviderFactory
import io.github.nanomuse.sync.ProviderSync
import org.junit.Assert.*
import org.junit.Test
import java.io.IOException

class ElevenLabsVoicesTest {
    private val base = "https://api.elevenlabs.io"
    private val endpoint = checkNotNull(ElevenLabsVoices.endpoint(base))
    private val account = ProviderInstance(
        "voice", "My voice", ProviderType.openAI, ProviderCredential.apiKey, customBaseURL = "$base/v1",
    )

    @Test fun syncRepairsOldChatRowsAndKeepsBothLocalAndRemoteCustomVoicesOnRefresh() {
        val old = ModelEntry(
            account.id, LLMModel("first", "Local name", "openAI"), isCustom = true,
            overrides = ModelOverrides(displayName = "My narrator", outputModalities = listOf("text")),
        )
        val config = ProviderConfig(modelEntries = mutableListOf(old))
        val ids = listOf("first", "second", "second")
        assertTrue(ElevenLabsVoices.reconcile(config, account, ids))
        assertFalse(ElevenLabsVoices.reconcile(config, account, ids))
        val (local, remote) = config.modelEntries
        assertEquals(old.id, local.id)
        assertEquals("Local name", local.baseModel.displayName)
        assertEquals("My narrator", local.model.displayName)
        assertEquals("second", remote.model.id)
        assertTrue(config.modelEntries.all { it.isCustom && it.model.hasAudioOutput })
        val refreshed = ElevenLabsVoices.list(endpoint) {
            """{"voices":[{"voice_id":"first"},{"voice_id":"second"},{"voice_id":"third"}],"has_more":false}"""
        }
        assertEquals(listOf("third"), ElevenLabsVoices.excludingCustom(refreshed, config.modelEntries).map { it.id })
        assertEquals(listOf("first", "second"), config.modelEntries.map { it.model.id })
    }

    @Test fun aTtsOnlyAccountCanReadWithAnImportedVoiceWithoutListAccess() {
        val config = ProviderConfig()
        ElevenLabsVoices.reconcile(config, account, listOf("personal"))
        assertThrows(IOException::class.java) {
            ElevenLabsVoices.list(endpoint) { throw IOException("HTTP 403") }
        }
        val manual = config.modelEntries.single()
        assertTrue(manual.model.hasAudioOutput)
        val provider = VoiceProviderFactory.make(account, null) as ElevenLabsVoiceProvider
        val request = provider.buildVoiceOutputRequest(VoiceOutputRequest("Read this.", model = manual.model.id))
        assertEquals("/v1/text-to-speech/personal", request.url.encodedPath)
    }

    @Test fun accountChangesClearOnlyTheFetchedListAndDontPromoteCacheEntriesDuringSync() {
        val manual = ModelEntry(account.id, ElevenLabsVoices.voice("mine", "My name"), isCustom = true)
        val other = ModelEntry("other", ElevenLabsVoices.voice("another", "Other account"))
        val cached = ModelEntry(account.id, ElevenLabsVoices.voice("fetched", "My library"))
        val preset = ModelEntry(account.id, ElevenLabsVoices.voice("EXAVITQu4vr4xnSDxMaL", "Bella"))
        val config = ProviderConfig(modelEntries = mutableListOf(manual, other, cached, preset))
        assertTrue(ElevenLabsVoices.reconcile(config, account))
        val own = config.modelEntries.filter { it.providerInstanceId == account.id }
        val fetched = own.single { !it.isCustom }
        assertEquals("fetched", fetched.model.id)
        assertTrue(fetched.model.hasAudioOutput)
        assertEquals(listOf(manual), ProviderSync.syncableEntries(account, own))
        val proxy = account.copy(customBaseURL = "$base.example")
        assertEquals(own, ProviderSync.syncableEntries(proxy, own))
        assertFalse(ElevenLabsVoices.reconcile(config, proxy, discardFetched = true))
        config.modelGroups.add(ModelGroup(name = "Output", memberEntryIds = mutableListOf(manual.id, fetched.id)))
        config.agentLoopModelEntryIds.addAll(listOf(other.id, fetched.id))
        assertTrue(ElevenLabsVoices.reconcile(config, account, discardFetched = true))
        assertEquals(listOf(manual, other), config.modelEntries)
        assertEquals(listOf(manual.id), config.modelGroups.single().memberEntryIds)
        assertEquals(listOf(other.id), config.agentLoopModelEntryIds)
    }

    @Test fun accountVoicesUseTheirActualNamesAndStayInTheSpeechPickerAfterRestart() {
        assertTrue(VoiceProviderTemplate.template(base)!!.mockModels.isEmpty())
        assertEquals(endpoint, ElevenLabsVoices.endpoint("$base/v1/"))
        assertNull(ElevenLabsVoices.endpoint("https://api.elevenlabs.io.example"))
        assertNull(ElevenLabsVoices.endpoint("http://api.elevenlabs.io"))
        var pages = 0
        val voices = ElevenLabsVoices.list(endpoint) { url ->
            assertEquals("/v2/voices", url.encodedPath)
            assertEquals("non-default", url.queryParameter("voice_type"))
            assertEquals("false", url.queryParameter("include_custom_rates"))
            if (++pages == 1) {
                """{"voices":[{"voice_id":"EXAVITQu4vr4xnSDxMaL","name":"Sarah"},
                  {"voice_id":"old","name":"Default","category":"premade"},
                  {"voice_id":"spoken","name":"My narrator"}],"has_more":true,"next_page_token":"A+B/="}"""
            } else {
                assertEquals("A+B/=", url.queryParameter("next_page_token"))
                """{"voices":[{"voice_id":"spoken","name":"My narrator"},
                  {"voice_id":"second","name":"Other narrator"}],"has_more":false}"""
            }
        }
        assertEquals(2, pages)
        assertEquals(listOf("spoken", "second"), voices.map { it.id })
        assertEquals("My narrator", voices.first().displayName)
        assertTrue(voices.all { it.hasAudioOutput && !it.isVoiceTemplateSeedShape })
        val custom = ModelEntry("voice", ElevenLabsVoices.voice("spoken", "My own name"), isCustom = true)
        assertTrue(custom.model.hasAudioOutput)
        assertEquals(listOf("second"), ElevenLabsVoices.excludingCustom(voices, listOf(custom)).map { it.id })
    }

    @Test fun incompletePaginationDoesNotReplaceTheSavedListWithOnePage() {
        val error = runCatching {
            ElevenLabsVoices.list(endpoint) {
                """{"voices":[{"voice_id":"one","name":"One"}],"has_more":true,"next_page_token":"same"}"""
            }
        }.exceptionOrNull()
        assertTrue(error is IOException)
    }

    @Test fun onlyOldSeedsAreRetiredAndCustomIdsStillDriveSynthesis() {
        val provider = ElevenLabsVoiceProvider("voice", base, null)
        for (id in listOf("21m00Tcm4TlvDq8ikWAM", "pNInz6obpgDQGcFmaJgB", "EXAVITQu4vr4xnSDxMaL", "ErXwobaYiN019PkySvjV")) {
            val model = LLMModel(id = id, displayName = "Old", provider = "elevenlabs", outputModalities = listOf("audio"))
            val seed = ModelEntry(providerInstanceId = "voice", baseModel = model)
            assertTrue(ElevenLabsVoices.retiredSeed(seed))
            assertFalse(ElevenLabsVoices.retiredSeed(seed.copy(isCustom = true)))
        }
        val request = VoiceOutputRequest("Read this.", model = "custom", voice = "other")
        assertEquals("/v1/text-to-speech/custom", provider.buildVoiceOutputRequest(request).url.encodedPath)
        assertEquals("/v1/text-to-speech/other", provider.buildVoiceOutputRequest(request.copy(model = null)).url.encodedPath)
        assertTrue(runCatching {
            provider.buildVoiceOutputRequest(VoiceOutputRequest("No selection"))
        }.exceptionOrNull() is VoiceProviderException.NoAudioData)
    }
}
