package io.github.nanomuse.hub

import com.openminis.app.R
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicReference
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

/** Loopback sockets exercise the actual upgrade, welcome deadline, retry timer and roster. */
class HubReconnectTest {
    private fun respond(block: (WebSocket) -> Unit) =
        MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) {
                if (JSONObject(text).optString("type") == "hello") block(webSocket)
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }
        })

    private fun client(
        server: MockWebServer,
        timeout: Long = 5_000,
        roster: (List<Device>) -> Unit = {},
        state: (Boolean, String) -> Unit,
    ) = HubClient(
        url = server.url("/v1/hub").toString().replaceFirst("http", "ws"),
        key = "test", hello = { JSONObject().put("type", "hello") },
        onCall = {}, onDevices = roster, onState = state, welcomeTimeoutMs = timeout,
    )

    @Test fun `a socket that never gets welcome is replaced and cannot take its successor down`() {
        val server = MockWebServer()
        val timeout = CountDownLatch(1)
        val ready = CountDownLatch(1)
        val roster = AtomicReference(emptyList<Device>())
        server.enqueue(respond { it.send("""{"type":"devices","devices":[{"id":"early","online":true}]}""") })
        server.enqueue(respond { it.send("""{"type":"welcome","devices":[{"id":"live","online":true}]}""") })
        val client = client(server, timeout = 500, roster = {
            roster.set(it)
            if (it.any { d -> d.id == "live" }) ready.countDown()
        }) { _, detail -> if (detail == "welcome_timeout") timeout.countDown() }
        try {
            client.start()
            assertTrue(timeout.await(5, TimeUnit.SECONDS))
            assertTrue(roster.get().isEmpty())
            assertTrue(ready.await(5, TimeUnit.SECONDS))
            assertTrue(client.connected)
            assertEquals("live", roster.get().single().id)
            client.retrySoon()
            client.start()
            assertEquals(2, server.requestCount)
        } finally { client.stop(); server.close() }
    }

    @Test fun `disconnect withdraws the old roster and foreground recovers the next roster`() {
        val server = MockWebServer()
        val lost = CountDownLatch(1)
        val ready = CountDownLatch(1)
        val roster = AtomicReference(emptyList<Device>())
        server.enqueue(respond {
            it.send("""{"type":"welcome","devices":[{"id":"old","online":true}]}""")
            it.close(1001, "leaving")
        })
        server.enqueue(respond { it.send("""{"type":"welcome","devices":[{"id":"next","online":true}]}""") })
        val client = client(server, roster = {
            roster.set(it)
            if (it.any { d -> d.id == "next" }) ready.countDown()
        }) { _, detail -> if (detail.startsWith("closed")) lost.countDown() }
        try {
            client.start()
            assertTrue(lost.await(5, TimeUnit.SECONDS))
            assertFalse(client.connected)
            assertTrue(client.devices.isEmpty())
            assertTrue(roster.get().isEmpty())
            client.retrySoon()
            assertTrue(ready.await(5, TimeUnit.SECONDS))
            assertTrue(client.connected)
            assertEquals("next", client.devices.single().id)
            assertEquals(2, server.requestCount)
        } finally { client.stop(); server.close() }
    }

    @Test fun `a foreground event cannot override a pause replacement refusal or stop`() {
        for ((code, reason) in listOf(4003 to "hub_paused", 4003 to "replaced", 4001 to "bad_key", 4002 to "bad_device")) {
            val server = MockWebServer()
            val lost = CountDownLatch(1)
            server.enqueue(respond { it.close(code, reason) })
            val client = client(server) { online, detail -> if (!online && detail != "connecting") lost.countDown() }
            try {
                client.start()
                assertTrue(lost.await(5, TimeUnit.SECONDS))
                assertNotNull(server.takeRequest(1, TimeUnit.SECONDS))
                client.retrySoon()
                assertNull(server.takeRequest(150, TimeUnit.MILLISECONDS))
                client.stop()
                client.retrySoon()
                assertFalse(client.connected)
                assertEquals(1, server.requestCount)
            } finally { client.stop(); server.close() }
        }
    }

    @Test fun `a local connection problem does not mean the switch is off or the peer is offline`() {
        assertEquals(HubStatus.CONNECTING, HubStatus.socket(false, "connecting"))
        assertEquals(HubStatus.PAUSED, HubStatus.socket(false, "hub_paused"))
        assertEquals(HubStatus.REFUSED, HubStatus.socket(false, "bad_key"))
        assertEquals(HubStatus.REFUSED, HubStatus.socket(false, "bad_device"))
        assertEquals(HubStatus.RETRYING, HubStatus.socket(false, "welcome_timeout"))
        for (state in HubStatus.entries) {
            if (state != HubStatus.DISABLED) assertNotEquals(R.string.nm_devices_off, state.label)
            if (state != HubStatus.CONNECTED) {
                assertEquals(state.label, state.peerLabel(false))
                assertEquals(state.label, state.peerLabel(true))
            }
        }
        assertEquals(R.string.nm_devices_online, HubStatus.socket(true, "local-id").peerLabel(true))
        assertEquals(R.string.nm_devices_offline, HubStatus.CONNECTED.peerLabel(false))
    }
}
