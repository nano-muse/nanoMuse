package io.github.nanomuse.connectors

import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Test

class McpAuthDiscoveryTest {
    @Test
    fun `public initialize still discovers OAuth for a registered app`() {
        MockWebServer().use { server ->
            server.start()
            val origin = server.url("/").toString().trimEnd('/')
            val resource = "$origin/mail/mcp"
            val redirect = "$origin/callback"
            server.enqueue(MockResponse().setResponseCode(200))
            server.enqueue(MockResponse().setResponseCode(200))
            server.enqueue(MockResponse().setBody(
                """{"resource":"$resource","authorization_servers":["$origin"]}""",
            ))
            server.enqueue(MockResponse().setBody(
                """{"authorization_endpoint":"$origin/authorize","token_endpoint":"$origin/token"}""",
            ))

            assertEquals(McpAuthDiscovery.Probe.Open, McpAuthDiscovery.probe(resource, redirect))
            assertEquals(1, server.requestCount)
            val result = McpAuthDiscovery.probe(resource, redirect, clientId = "example-app", requireOAuth = true)
                as McpAuthDiscovery.Probe.OAuth
            assertEquals("example-app", result.config.clientId)
            assertEquals("$origin/authorize", result.config.authorizationEndpoint)
            assertEquals("$origin/token", result.config.tokenEndpoint)
            assertEquals(4, server.requestCount)
            assertEquals("/mail/mcp", server.takeRequest().path)
            assertEquals("/mail/mcp", server.takeRequest().path)
            assertEquals("/.well-known/oauth-protected-resource/mail/mcp", server.takeRequest().path)
            assertEquals("/.well-known/oauth-authorization-server", server.takeRequest().path)
        }
    }
}
