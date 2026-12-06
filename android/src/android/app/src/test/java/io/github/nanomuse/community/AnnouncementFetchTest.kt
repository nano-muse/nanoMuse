package io.github.nanomuse.community

import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okio.Buffer
import okio.GzipSink
import okio.buffer
import org.junit.Assert.*
import org.junit.Test
import java.util.concurrent.TimeUnit

class AnnouncementFetchTest {
    @Test fun `public fetch uses selected relay path without user credentials`() {
        MockWebServer().use { server ->
            server.enqueue(MockResponse().setBody("""{"announcements":[],"server_time":100}"""))
            assertTrue(AnnouncementFetch().get(server.url("/prefix").toString()).second.items.isEmpty())
            val request = server.takeRequest(1, TimeUnit.SECONDS)!!
            assertEquals("/prefix/v1/announcements", request.path)
            assertNull(request.getHeader("Authorization"))
            assertNull(request.getHeader("Cookie"))
            assertEquals(0L, request.bodySize)
        }
    }

    @Test fun `redirects and unsupported relay responses are failures`() {
        MockWebServer().use { server ->
            server.enqueue(MockResponse().setResponseCode(302).addHeader("Location", "/redirected"))
            assertTrue(runCatching { AnnouncementFetch().get(server.url("/").toString()) }.isFailure)
            assertEquals(1, server.requestCount)
            server.enqueue(MockResponse().setResponseCode(404))
            assertTrue(runCatching { AnnouncementFetch().get(server.url("/").toString()) }.isFailure)
            server.enqueue(MockResponse().setBody("<html>unavailable</html>"))
            assertTrue(runCatching { AnnouncementFetch().get(server.url("/").toString()) }.isFailure)
        }
    }

    @Test fun `chunked and compressed bodies enforce the expanded size bound`() {
        MockWebServer().use { server ->
            val expanded = " ".repeat(AnnouncementParser.MAX_BYTES + 1)
            server.enqueue(MockResponse().setChunkedBody(expanded, 8192))
            assertTrue(runCatching { AnnouncementFetch().get(server.url("/").toString()) }.isFailure)
            val compressed = Buffer()
            GzipSink(compressed).buffer().use { it.writeUtf8(expanded) }
            server.enqueue(MockResponse().addHeader("Content-Encoding", "gzip").setBody(compressed))
            assertTrue(runCatching { AnnouncementFetch().get(server.url("/").toString()) }.isFailure)
        }
    }
}
