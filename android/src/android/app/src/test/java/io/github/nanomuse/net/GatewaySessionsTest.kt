package io.github.nanomuse.net

import android.content.Context
import android.content.SharedPreferences
import com.openminis.app.data.model.LLMMessage
import com.openminis.app.data.model.ProviderCredential
import com.openminis.app.data.model.ProviderInstance
import com.openminis.app.data.model.ProviderType
import com.openminis.app.provider.openai.OpenAIProvider
import io.github.nanomuse.cloud.Provenance
import kotlinx.coroutines.runBlocking
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Test
import org.mockito.Mockito.*
import kotlin.coroutines.CoroutineContext

class GatewaySessionsTest {
    private val context = mock(Context::class.java)
    private val server = MockWebServer()
    private val client = OkHttpClient.Builder().addNetworkInterceptor(GatewaySessions).build()
    private lateinit var instance: ProviderInstance

    @Before fun setUp() {
        server.start()
        instance = ProviderInstance(
            "custom", "Test", ProviderType.openAI, ProviderCredential.apiKey,
            customBaseURL = server.url("/").toString(),
        )
        val saved = mutableMapOf<String, String>()
        val prefs = mock(SharedPreferences::class.java)
        val editor = mock(SharedPreferences.Editor::class.java)
        `when`(context.getSharedPreferences(anyString(), anyInt())).thenReturn(prefs)
        `when`(prefs.getString(anyString(), isNull())).thenAnswer { saved[it.getArgument<String>(0)] }
        `when`(prefs.edit()).thenReturn(editor)
        `when`(editor.putString(anyString(), anyString())).thenAnswer {
            saved[it.getArgument<String>(0)] = it.getArgument<String>(1)
            editor
        }
        `when`(editor.remove(anyString())).thenAnswer { saved.remove(it.getArgument<String>(0)); editor }
    }

    @After fun tearDown() = server.shutdown()

    private fun gateway(row: ProviderInstance = instance) = requireNotNull(GatewaySessions.forProvider(context, row))
    private fun chat(id: String) = Provenance.Session(id).apply { turns = { 1 } }

    private fun send(
        gateway: GatewaySessions,
        chat: CoroutineContext,
        path: String = "/v1/chat/completions",
    ): String? {
        val request = Request.Builder().url(server.url(path)).post("{}".toRequestBody()).build()
        server.enqueue(MockResponse().setBody("ok"))
        client.newCall(gateway.tag(request, chat)).execute().close()
        return server.takeRequest().getHeader("X-Session-Id")
    }

    @Test fun onlyOptedInChatsOnTheSavedEndpointGetAStableLabel() {
        val session = chat("first-chat")
        val gateway = gateway()
        assertNull(send(gateway, session))
        gateway.enabled = true
        val first = requireNotNull(send(gateway, session))
        assertFalse(first.contains("first-chat"))
        assertEquals(first, send(gateway(), chat("first-chat"), "/v1/responses"))
        assertNotEquals(first, send(gateway, chat("second-chat")))
        val other = gateway(instance.copy(id = "another"))
        assertNull(send(other, session))
        other.enabled = true
        assertNotEquals(first, send(other, session))
        assertFalse(gateway(instance.copy(customBaseURL = server.url("/other").toString())).enabled)
        assertNull(send(gateway, session, "/v1/images/generations"))
        assertNull(send(gateway, session + Provenance.Hands("screen")))
        assertNull(send(gateway, Provenance.Session("not-a-chat")))
        assertNull(send(gateway, chat("__new__draft")))
        gateway().enabled = false
        assertNull(send(gateway, session))
        assertNull(GatewaySessions.forProvider(context, instance.copy(credentialType = ProviderCredential.oauth)))
        assertNull(GatewaySessions.forProvider(context, instance.copy(azureMode = true)))
    }

    @Test fun redirectsDoNotCarryTheOriginalLabel() {
        MockWebServer().use { next ->
            next.start()
            next.enqueue(MockResponse().setBody("ok"))
            server.enqueue(MockResponse().setResponseCode(302).setHeader("Location", next.url("/other")))
            val gateway = gateway().apply { enabled = true }
            val request = Request.Builder().url(server.url("/v1/responses")).post("{}".toRequestBody()).build()
            client.newCall(gateway.tag(request, chat("chat"))).execute().close()
            assertNotNull(server.takeRequest().getHeader("X-Session-Id"))
            assertNull(next.takeRequest().getHeader("X-Session-Id"))
        }
    }

    @Test fun providerUsesThePromotedDraftIdAndHonorsOptOutOnAnExistingClient() {
        val gateway = gateway().apply { enabled = true }
        val provider = OpenAIProvider(apiKey = "", basePath = instance.effectiveBaseURL!!).also {
            it.gatewaySessions = gateway
        }
        fun turn(session: Provenance.Session): String? {
            server.enqueue(MockResponse().setHeader("Content-Type", "text/event-stream").setBody(
                "data: {\"choices\":[{\"delta\":{\"content\":\"ok\"}}]}\n\n" +
                    "data: {\"choices\":[{\"delta\":{},\"finish_reason\":\"stop\"}]}\n\ndata: [DONE]\n\n",
            ))
            runBlocking(session) {
                provider.sendMessage(listOf(LLMMessage(LLMMessage.Role.USER, "Hi")), null, 64)
            }
            return server.takeRequest().getHeader("X-Session-Id")
        }
        val first = turn(chat("__new__draft").apply { cacheSessionId = "saved-chat" })
        assertNotNull(first)
        assertEquals(first, turn(chat("saved-chat")))
        gateway.enabled = false
        assertNull(turn(chat("saved-chat")))
    }
}
