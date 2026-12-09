package io.github.nanomuse.sync

import com.openminis.app.data.model.ProviderType
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ProviderSyncTest {
    @Test
    fun detectsLoopbackAndAllowsRemoteOrLanUrls() {
        assertTrue(ProviderSync.isLoopbackUrl("http://localhost:11434/v1"))
        assertTrue(ProviderSync.isLoopbackUrl("http://127.0.0.1:8080/v1"))
        assertTrue(ProviderSync.isLoopbackUrl("http://127.0.1.1:8000/v1"))
        assertTrue(ProviderSync.isLoopbackUrl("http://[::1]:11434/v1"))
        assertTrue(ProviderSync.isLoopbackUrl("http://0.0.0.0:11434/v1"))
        assertTrue(ProviderSync.isLoopbackUrl("http://ollama.localhost:11434/v1"))
        assertTrue(ProviderSync.isLoopbackUrl(""))
        assertFalse(ProviderSync.isLoopbackUrl("https://api.openai.com/v1"))
        assertFalse(ProviderSync.isLoopbackUrl("https://relay.example.com/v1"))
        assertFalse(ProviderSync.isLoopbackUrl("http://192.168.1.20:11434/v1"))
    }

    @Test
    fun canonicalSyncIdMatchesAcrossDesktopAndMobileConventions() {
        assertEquals(
            "bailian",
            ProviderSync.canonicalSyncId(
                provider = "bailian",
                protocol = "openai",
                baseUrl = "https://dashscope.aliyuncs.com/compatible-mode/v1",
                officialUrls = listOf("https://dashscope.aliyuncs.com/compatible-mode/v1"),
            ),
        )
        assertEquals(
            "gemini",
            ProviderSync.canonicalSyncId(
                provider = "gemini",
                protocol = "gemini",
                baseUrl = "https://generativelanguage.googleapis.com/v1beta/openai",
                officialUrls = listOf("https://generativelanguage.googleapis.com/v1beta"),
            ),
        )
        val a = ProviderSync.canonicalSyncId("custom", "openai", "https://relay.example.com/v1")
        val b = ProviderSync.canonicalSyncId("custom", "openai", "https://RELAY.EXAMPLE.COM")
        assertEquals(a, b)
        assertTrue(Regex("^custom-[0-9a-f]{12}$").matches(a))
        val proxy = ProviderSync.canonicalSyncId(
            provider = "openai",
            protocol = "openai",
            baseUrl = "https://proxy.example.com/v1",
            officialUrls = listOf("https://api.openai.com/v1"),
        )
        assertTrue(Regex("^custom-[0-9a-f]{12}$").matches(proxy))
    }

    @Test
    fun resolvesTargetProviderMappingCleanly() {
        val or = ProviderSync.resolveTargetMapping("openrouter", "openai", "https://openrouter.ai/api/v1", true)
        assertEquals(ProviderType.openRouter, or.providerType)
        assertNull(or.customBaseURL)

        val bailian = ProviderSync.resolveTargetMapping(
            "bailian",
            "openai",
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
            true,
        )
        assertEquals(ProviderType.openAI, bailian.providerType)
        assertFalse(bailian.useResponsesAPI)
        assertEquals("https://dashscope.aliyuncs.com/compatible-mode/v1", bailian.customBaseURL)

        val responses = ProviderSync.resolveTargetMapping("custom", "openai-responses", "https://relay.example.com/v1", true)
        assertEquals(ProviderType.openAI, responses.providerType)
        assertTrue(responses.useResponsesAPI)

        val claudeProxy = ProviderSync.resolveTargetMapping("custom", "anthropic", "https://claude-proxy.example.com", false)
        assertEquals(ProviderType.anthropic, claudeProxy.providerType)
        assertFalse(claudeProxy.appendV1Suffix)
    }
}
