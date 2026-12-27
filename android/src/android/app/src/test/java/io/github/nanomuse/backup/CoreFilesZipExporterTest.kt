package io.github.nanomuse.backup

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class CoreFilesZipExporterTest {
    @Test
    fun `sanitizeJsonText redacts headers env and secret keys while keeping structure`() {
        val raw = """
            {
              "servers": [
                {
                  "name": "github",
                  "url": "https://api.github.com/mcp",
                  "headers": {
                    "Authorization": "Bearer ghp_supersecret123"
                  },
                  "env": {
                    "OPENAI_API_KEY": "sk-secret-456"
                  },
                  "apiKey": "top-secret"
                }
              ]
            }
        """.trimIndent()
        val sanitized = CoreFilesZipExporter.sanitizeJsonText(raw)
        assertTrue(sanitized.contains("github"))
        assertTrue(sanitized.contains("https://api.github.com/mcp"))
        assertTrue(sanitized.contains("[REDACTED]"))
        assertFalse(sanitized.contains("ghp_supersecret123"))
        assertFalse(sanitized.contains("sk-secret-456"))
        assertFalse(sanitized.contains("top-secret"))
    }
}
