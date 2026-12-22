package io.github.nanomuse.net

import com.openminis.app.data.model.LLMMessage
import com.openminis.app.data.model.LLMModel
import com.openminis.app.data.model.ProviderCredential
import com.openminis.app.data.model.ProviderInstance
import com.openminis.app.data.model.ProviderType
import com.openminis.app.provider.ProviderFactory
import com.openminis.app.provider.anthropic.AnthropicProvider
import com.openminis.app.provider.gemini.GeminiProvider
import com.openminis.app.provider.openai.OpenAIProvider
import io.github.nanomuse.cloud.CloudHeaders
import io.github.nanomuse.cloud.Provenance
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test

/**
 * End-to-end MockWebServer wire tests for [ProviderSessionHeader] across OpenAI Chat Completions,
 * OpenAI Responses API, Anthropic, and Gemini providers (Issue #1066).
 */
class ProviderSessionHeaderWireTest {
    private lateinit var server: MockWebServer
    private lateinit var backing: ProviderSessionHeaderTest.InMemoryKeyValueStore
    private lateinit var store: ProviderSessionHeaderStore

    @Before
    fun setUp() {
        server = MockWebServer()
        server.start()
        backing = ProviderSessionHeaderTest.InMemoryKeyValueStore()
        store = ProviderSessionHeaderStore(backing)
        ProviderSessionHeader.setStoreForTests(store)
        Provenance.reset()
    }

    @After
    fun tearDown() {
        ProviderSessionHeader.setStoreForTests(null)
        Provenance.reset()
        server.shutdown()
    }

    private fun openAiChatSse(): MockResponse {
        val body = buildString {
            appendLine("""data: {"choices":[{"delta":{"role":"assistant","content":"ok"}}]}""")
            appendLine()
            appendLine("""data: {"choices":[{"delta":{},"finish_reason":"stop"}],"usage":{"prompt_tokens":1,"completion_tokens":1}}""")
            appendLine()
            appendLine("data: [DONE]")
            appendLine()
        }
        return MockResponse().setHeader("Content-Type", "text/event-stream").setBody(body)
    }

    private fun openAiResponsesSse(): MockResponse {
        val body = """
            data: {"type":"response.output_text.delta","delta":"ok"}

            data: {"type":"response.completed","response":{"status":"completed"}}

        """.trimIndent() + "\n"
        return MockResponse().setHeader("Content-Type", "text/event-stream").setBody(body)
    }

    private fun anthropicJson(): MockResponse = MockResponse()
        .setHeader("Content-Type", "application/json")
        .setBody("""{"content":[{"type":"text","text":"ok"}],"stop_reason":"end_turn","usage":{"input_tokens":1,"output_tokens":1}}""")

    private fun anthropicSse(): MockResponse {
        val body = buildString {
            appendLine("""data: {"type":"message_start","message":{"usage":{"input_tokens":1}}}""")
            appendLine()
            appendLine("""data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"ok"}}""")
            appendLine()
            appendLine("""data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":1}}""")
            appendLine()
        }
        return MockResponse().setHeader("Content-Type", "text/event-stream").setBody(body)
    }

    private fun geminiJson(): MockResponse = MockResponse()
        .setHeader("Content-Type", "application/json")
        .setBody("""{"candidates":[{"content":{"parts":[{"text":"ok"}],"role":"model"},"finishReason":"STOP"}]}""")

    private fun geminiSse(): MockResponse {
        val body = """
            data: {"candidates":[{"content":{"parts":[{"text":"ok"}],"role":"model"},"finishReason":"STOP"}]}

        """.trimIndent() + "\n"
        return MockResponse().setHeader("Content-Type", "text/event-stream").setBody(body)
    }

    private fun baseUrl(): String = server.url("/v1").toString().trimEnd('/')

    private val hi = listOf(LLMMessage(LLMMessage.Role.USER, "hi"))

    @Test
    fun `OpenAI Chat Completions omits header by default and sends stable per-(chat, provider) id when enabled`() = runBlocking {
        val inst1 = ProviderInstance(
            id = "gw-1",
            label = "Gateway 1",
            providerType = ProviderType.openAI,
            credentialType = ProviderCredential.apiKey,
            customBaseURL = baseUrl(),
            appendV1Suffix = false,
        )
        val inst2 = inst1.copy(id = "gw-2", label = "Gateway 2")
        val p1 = ProviderFactory.create(inst1, "k1", LLMModel.gpt4oMini, context = null, record = false)
        val p2 = ProviderFactory.create(inst2, "k2", LLMModel.gpt4oMini, context = null, record = false)

        // Default off: no X-Session-Id even inside a chat Provenance.Session.
        server.enqueue(openAiChatSse())
        withContext(Provenance.Session("chat-a")) { p1.sendMessage(hi, null, 64) }
        assertNull(server.takeRequest().getHeader(ProviderSessionHeader.HEADER))

        // Turn on for gw-1 (live: existing provider instance picks up the toggle immediately).
        store.setEnabled("gw-1", true)
        store.setEnabled("gw-2", true)

        // Non-chat call (no Provenance.Session) still sends no header.
        server.enqueue(openAiChatSse())
        p1.sendMessage(hi, null, 64)
        assertNull(server.takeRequest().getHeader(ProviderSessionHeader.HEADER))

        // Same chat on gw-1 across two requests -> same header value.
        server.enqueue(openAiChatSse())
        server.enqueue(openAiChatSse())
        withContext(Provenance.Session("chat-a")) {
            p1.sendMessage(hi, null, 64)
            p1.sendMessage(hi, null, 64)
        }
        val chatAGw1Turn1 = server.takeRequest().getHeader(ProviderSessionHeader.HEADER)
        val chatAGw1Turn2 = server.takeRequest().getHeader(ProviderSessionHeader.HEADER)
        assertNotNull(chatAGw1Turn1)
        assertEquals(chatAGw1Turn1, chatAGw1Turn2)

        // Different chat on gw-1 -> different header value.
        server.enqueue(openAiChatSse())
        withContext(Provenance.Session("chat-b")) { p1.sendMessage(hi, null, 64) }
        val chatBGw1 = server.takeRequest().getHeader(ProviderSessionHeader.HEADER)
        assertNotNull(chatBGw1)
        assertNotEquals(chatAGw1Turn1, chatBGw1)

        // Same chat on gw-2 -> different header value (no cross-provider correlation).
        server.enqueue(openAiChatSse())
        withContext(Provenance.Session("chat-a")) { p2.sendMessage(hi, null, 64) }
        val chatAGw2 = server.takeRequest().getHeader(ProviderSessionHeader.HEADER)
        assertNotNull(chatAGw2)
        assertNotEquals(chatAGw1Turn1, chatAGw2)
    }

    @Test
    fun `draft promotion rebind carries the persisted session token on Turn 1 and after restart`() = runBlocking {
        store.setEnabled("gw-1", true)
        val p1 = OpenAIProvider(apiKey = "k", model = LLMModel.gpt4oMini, basePath = baseUrl()).apply {
            sessionHeaderInstanceId = "gw-1"
        }

        val draftSession = Provenance.Session("__new__draft-42")
        // Before promotion, a draft session sends nothing.
        server.enqueue(openAiChatSse())
        withContext(draftSession) { p1.sendMessage(hi, null, 64) }
        assertNull(server.takeRequest().getHeader(ProviderSessionHeader.HEADER))

        // ChatViewModel.ensureSession() promotes the draft to a real persisted id.
        Provenance.rebind(draftSession, "__new__draft-42", "session-real-42")
        server.enqueue(openAiChatSse())
        withContext(draftSession) { p1.sendMessage(hi, null, 64) }
        val turn1 = server.takeRequest().getHeader(ProviderSessionHeader.HEADER)
        assertNotNull(turn1)

        // After app restart, the chat reopens directly with "session-real-42".
        ProviderSessionHeader.setStoreForTests(ProviderSessionHeaderStore(backing))
        server.enqueue(openAiChatSse())
        withContext(Provenance.Session("session-real-42")) { p1.sendMessage(hi, null, 64) }
        val afterRestart = server.takeRequest().getHeader(ProviderSessionHeader.HEADER)
        assertEquals(turn1, afterRestart)
    }

    @Test
    fun `OpenAI Responses API attaches X-Session-Id when enabled`() = runBlocking {
        store.setEnabled("gw-resp", true)
        val provider = OpenAIProvider(
            apiKey = "k",
            model = LLMModel.gpt4oMini,
            basePath = baseUrl(),
            useResponsesAPI = true,
        ).apply { sessionHeaderInstanceId = "gw-resp" }

        server.enqueue(openAiResponsesSse())
        withContext(Provenance.Session("chat-resp")) {
            provider.streamMessage(hi, null, 64).toList()
        }
        val req = server.takeRequest()
        assertEquals("/v1/responses", req.path)
        assertNotNull(req.getHeader(ProviderSessionHeader.HEADER))
    }

    @Test
    fun `explicit chatExtraHeaders override X-Session-Id and Cloud requests never carry it`() = runBlocking {
        store.setEnabled("gw-cli", true)
        val cliProvider = OpenAIProvider(apiKey = "k", model = LLMModel.gpt4oMini, basePath = baseUrl()).apply {
            sessionHeaderInstanceId = "gw-cli"
            chatExtraHeaders = mapOf(ProviderSessionHeader.HEADER to "explicit-cli-session")
        }
        server.enqueue(openAiChatSse())
        withContext(Provenance.Session("chat-cli")) { cliProvider.sendMessage(hi, null, 64) }
        assertEquals("explicit-cli-session", server.takeRequest().getHeader(ProviderSessionHeader.HEADER))

        // A nanoMuse Cloud provider carries CloudHeaders.DEVICE and must never emit X-Session-Id.
        store.setEnabled("cloud-id", true)
        val cloudProvider = OpenAIProvider(
            apiKey = "k",
            model = LLMModel.gpt4oMini,
            basePath = baseUrl(),
            extraHeaders = mapOf(CloudHeaders.DEVICE to "dev-1"),
        ).apply { sessionHeaderInstanceId = "cloud-id" }
        server.enqueue(openAiChatSse())
        withContext(Provenance.Session("chat-cloud")) { cloudProvider.sendMessage(hi, null, 64) }
        val cloudReq = server.takeRequest()
        assertNull(cloudReq.getHeader(ProviderSessionHeader.HEADER))
        assertNotNull(cloudReq.getHeader(CloudHeaders.CONVERSATION))
    }

    @Test
    fun `AnthropicProvider sends stable X-Session-Id for sendMessage and streamMessage when enabled`() = runBlocking {
        val inst = ProviderInstance(
            id = "anth-1",
            label = "Anthropic GW",
            providerType = ProviderType.anthropic,
            credentialType = ProviderCredential.apiKey,
            customBaseURL = baseUrl(),
            appendV1Suffix = false,
        )
        val provider = ProviderFactory.create(inst, "k", LLMModel.claudeHaiku45, context = null, record = false) as AnthropicProvider

        server.enqueue(anthropicJson())
        withContext(Provenance.Session("chat-anth")) { provider.sendMessage(hi, null, 64) }
        assertNull(server.takeRequest().getHeader(ProviderSessionHeader.HEADER))

        store.setEnabled("anth-1", true)
        server.enqueue(anthropicJson())
        server.enqueue(anthropicSse())
        withContext(Provenance.Session("chat-anth")) {
            provider.sendMessage(hi, null, 64)
            provider.streamMessage(hi, null, 64).toList()
        }
        val first = server.takeRequest().getHeader(ProviderSessionHeader.HEADER)
        val second = server.takeRequest().getHeader(ProviderSessionHeader.HEADER)
        assertNotNull(first)
        assertEquals(first, second)
    }

    @Test
    fun `GeminiProvider sends stable X-Session-Id for sendMessage and streamMessage when enabled`() = runBlocking {
        val inst = ProviderInstance(
            id = "gem-1",
            label = "Gemini GW",
            providerType = ProviderType.gemini,
            credentialType = ProviderCredential.apiKey,
            customBaseURL = server.url("/v1beta").toString().trimEnd('/'),
            appendV1Suffix = false,
        )
        val provider = ProviderFactory.create(inst, "k", LLMModel.gemini25Flash, context = null, record = false) as GeminiProvider

        server.enqueue(geminiJson())
        withContext(Provenance.Session("chat-gem")) { provider.sendMessage(hi, null, 64) }
        assertNull(server.takeRequest().getHeader(ProviderSessionHeader.HEADER))

        store.setEnabled("gem-1", true)
        server.enqueue(geminiJson())
        server.enqueue(geminiSse())
        withContext(Provenance.Session("chat-gem")) {
            provider.sendMessage(hi, null, 64)
            provider.streamMessage(hi, null, 64).toList()
        }
        val first = server.takeRequest().getHeader(ProviderSessionHeader.HEADER)
        val second = server.takeRequest().getHeader(ProviderSessionHeader.HEADER)
        assertNotNull(first)
        assertEquals(first, second)
    }
}
