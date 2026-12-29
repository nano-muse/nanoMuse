package io.github.nanomuse.speech

import com.openminis.app.data.model.LLMModel
import com.openminis.app.data.model.ModelEntry
import com.openminis.app.data.model.VoiceProviderTemplate
import com.openminis.app.data.model.hasAudioOutput
import com.openminis.app.data.model.isVoiceTemplateSeedShape
import com.openminis.app.provider.voice.ElevenLabsVoiceProvider
import com.openminis.app.provider.voice.VoiceOutputRequest
import com.openminis.app.provider.voice.VoiceProviderException
import org.junit.Assert.*
import org.junit.Test
import java.io.IOException

class ElevenLabsVoicesTest {
    private val base = "https://api.elevenlabs.io"
    private val endpoint = checkNotNull(ElevenLabsVoices.endpoint(base))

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
