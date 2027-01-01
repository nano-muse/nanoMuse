package io.github.nanomuse.cloud

import android.content.Context
import android.content.SharedPreferences
import com.openminis.app.data.model.ImageEndpointMode
import com.openminis.app.data.model.LLMMessage
import com.openminis.app.data.model.LLMModel
import com.openminis.app.data.model.ModelEntry
import com.openminis.app.data.model.ProviderConfig
import com.openminis.app.data.model.ProviderCredential
import com.openminis.app.data.model.ProviderInstance
import com.openminis.app.data.model.ProviderType
import com.openminis.app.provider.ProviderFactory
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import org.mockito.Mockito

class CloudProviderRouteTest {
    private fun preferences(id: String?, base: String?): Context {
        val prefs = Mockito.mock(SharedPreferences::class.java)
        Mockito.`when`(prefs.getString("cloud.instance_id", null)).thenReturn(id)
        Mockito.`when`(prefs.getString("cloud.base", null)).thenReturn(base)
        val context = Mockito.mock(Context::class.java)
        Mockito.`when`(context.getSharedPreferences("nanomuse", Context.MODE_PRIVATE)).thenReturn(prefs)
        return context
    }

    private fun account(base: String) = ProviderInstance(
        id = "account",
        label = NanoMuseCloud.LABEL,
        providerType = ProviderType.openAI,
        credentialType = ProviderCredential.apiKey,
        customBaseURL = base,
    )

    @Test fun `old route settings still reach the signed-in relay's chat endpoint`() = runBlocking {
        MockWebServer().use { relay ->
            relay.dispatcher = object : Dispatcher() {
                override fun dispatch(request: RecordedRequest): MockResponse {
                    if (request.method != "POST" || request.path != "/prefix/v1/chat/completions") {
                        return MockResponse().setResponseCode(404).setBody("""{"detail":"Not Found"}""")
                    }
                    return MockResponse().setHeader("Content-Type", "text/event-stream").setBody(
                        """
                        data: {"choices":[{"delta":{"role":"assistant","content":"ok"}}]}

                        data: {"choices":[{"delta":{},"finish_reason":"stop"}]}

                        data: [DONE]

                        """.trimIndent() + "\n",
                    )
                }
            }
            val base = relay.url("/prefix").toString()
            val original = account(base)
            val route = NanoMuseCloud.providerRoute(preferences(original.id, "$base/"))!!
            for (saved in listOf(
                original,
                original.copy(appendV1Suffix = false),
                original.copy(useResponsesAPI = true),
                original.copy(azureMode = true),
                original.copy(providerType = ProviderType.openAIResponses, credentialType = ProviderCredential.oauth),
                original.copy(customBaseURL = relay.url("/old").toString()),
            )) {
                val config = ProviderConfig(instances = mutableListOf(saved))
                val instance = route.restore(config).instances.single()
                val provider = ProviderFactory.create(instance, "", LLMModel.gpt4oMini, record = false)
                val reply = provider.sendMessage(listOf(LLMMessage(LLMMessage.Role.USER, "Hi")), null, 100)
                assertEquals("ok", reply.text)
                assertEquals("/prefix/v1/chat/completions", relay.takeRequest().path)
                assertEquals(ProviderCredential.apiKey, instance.credentialType)
            }
        }
    }

    @Test fun `repair keeps a disabled account and leaves an identical own-key provider alone`() {
        val cloud = account(NanoMuseCloud.DEFAULT_BASE).copy(isEnabled = false, useResponsesAPI = true)
        val own = cloud.copy(id = "own")
        val entry = ModelEntry(cloud.id, LLMModel.gpt4oMini)
        val config = ProviderConfig(instances = mutableListOf(own, cloud), modelEntries = mutableListOf(entry))
        val route = NanoMuseCloud.providerRoute(preferences(cloud.id, null))!!
        val restored = route.restore(config)
        assertSame(own, restored.instances.first())
        assertTrue(own.useResponsesAPI)
        assertEquals(cloud.copy(useResponsesAPI = false), restored.instances.last())
        assertSame(entry, restored.modelEntries.single())
        assertTrue(config.instances.last().useResponsesAPI)
        assertSame(restored, route.restore(restored))
        assertSame(own, route.restore(own))
        assertSame(config, CloudProviderRoute("missing", NanoMuseCloud.DEFAULT_BASE).restore(config))
        assertNull(NanoMuseCloud.providerRoute(preferences(null, NanoMuseCloud.DEFAULT_BASE)))
    }

    @Test fun `only a changed API address invalidates an image probe and keeps the chosen mode`() {
        val cached = account(NanoMuseCloud.DEFAULT_BASE).copy(
            useResponsesAPI = true,
            imageEndpointResolved = ImageEndpointMode.chatCompletions,
        )
        val route = CloudProviderRoute(cached.id, NanoMuseCloud.DEFAULT_BASE)
        assertEquals(cached.imageEndpointResolved, route.restore(cached).imageEndpointResolved)
        val old = cached.copy(appendV1Suffix = false)
        assertNull(route.restore(old).imageEndpointResolved)
        assertEquals(ImageEndpointMode.chatCompletions, old.imageEndpointResolved)
        val manual = old.copy(imageEndpointMode = ImageEndpointMode.imagesGenerations, imageEndpointResolved = null)
        assertEquals(ImageEndpointMode.imagesGenerations, route.restore(manual).imageEndpointMode)
    }

    @Test fun `a versioned deployment root keeps its prefix on sign-in`() {
        val root = "https://relay.example/prefix/v1"
        val row = account(root).copy(customBaseURL = null, label = "My relay")
        val route = CloudProviderRoute(row.id, root)
        val restored = route.restore(row)
        assertEquals("$root/v1", restored.effectiveBaseURL)
        assertEquals(row.label, restored.label)
        assertSame(restored, route.restore(restored))
    }
}
