package io.github.nanomuse.connectors

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

class ConnectorsCatalogueTest {
    private val connectors = ConnectorsCatalogue.parse(File("src/main/assets/nanomuse/connectors.json").readText()).second

    @Test
    fun `Asana needs an MCP app on first sign-in and when replacing its retired endpoint`() {
        val asana = connectors.single { it.id == "asana" }
        val auth = asana.auth as ConnectorAuth.OAuth
        assertTrue(auth.needsClient(null, null))
        assertTrue(auth.needsClient("fixture-app", " "))
        assertFalse(auth.needsClient("fixture-app", "fixture-secret"))
        assertEquals("https://app.asana.com", auth.issuer)
        assertEquals("https://mcp.asana.com/v2/mcp", asana.url)
        assertEquals("https://mcp.asana.com/mcp", asana.retiredUrl)
        assertFalse(asana.isCustom(asana.retiredUrl))
        assertFalse(asana.isCustom(asana.url))
        assertTrue(asana.isCustom("${asana.retiredUrl}?custom=1"))
        assertTrue(asana.isCustom(null)) // A command server can also be named asana.
    }

    @Test
    fun `other OAuth services still allow clients with no secret`() {
        val auth = connectors.single { it.id == "github" }.auth as ConnectorAuth.OAuth
        assertTrue(auth.needsClient(null, null))
        assertFalse(auth.needsClient("fixture-app", null))
    }
}
