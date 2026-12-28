package io.github.nanomuse.hub

import com.openminis.app.R
import java.util.concurrent.CountDownLatch
import java.util.concurrent.LinkedBlockingQueue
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
    private fun respond(reply: (JSONObject) -> Unit = {}, block: (WebSocket) -> Unit) =
        MockResponse().withWebSocketUpgrade(object : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) {
                val frame = JSONObject(text)
                if (frame.optString("type") == "hello") block(webSocket) else reply(frame)
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }
        })

    private fun client(
        server: MockWebServer,
        timeout: Long = 5_000,
        roster: (List<Device>) -> Unit = {},
        call: (IncomingCall) -> Unit = {},
        onWelcome: () -> Unit = {},
        state: (Boolean, String) -> Unit,
    ) = HubClient(
        url = server.url("/v1/hub").toString().replaceFirst("http", "ws"),
        key = "test", hello = { JSONObject("""{"type":"hello","device":{"id":"phone"}}""") },
        onCall = call, onDevices = roster, onState = state, welcomeTimeoutMs = timeout, onWelcome = onWelcome,
    )

    private val welcome = """{"type":"welcome","device_id":"phone","devices":[]}"""
    private fun early(id: String) = """{"type":"call","id":"$id","action":"info","args":{}}"""

    @Test fun `missed changes are requested once per handshake and never for a different device`() {
        val server = MockWebServer()
        val lost = LinkedBlockingQueue<String>()
        val refreshes = LinkedBlockingQueue<Int>()
        server.enqueue(respond { it.send(welcome); it.send(welcome); it.close(1001, "switching") })
        server.enqueue(respond { it.send(welcome.replace("phone", "other")); it.close(1001, "wrong device") })
        server.enqueue(respond { it.send(welcome) })
        val client = client(server, onWelcome = { refreshes.add(server.requestCount) }) { _, detail ->
            if (detail.startsWith("closed")) lost.add(detail)
        }
        try {
            client.start()
            assertNotNull(lost.poll(5, TimeUnit.SECONDS))
            assertEquals(1, refreshes.poll())
            assertTrue(refreshes.isEmpty())
            client.retrySoon()
            assertNotNull(lost.poll(5, TimeUnit.SECONDS))
            assertTrue(refreshes.isEmpty())
            client.retrySoon()
            assertEquals(3, refreshes.poll(5, TimeUnit.SECONDS))
            assertTrue(refreshes.isEmpty())
        } finally { client.stop(); server.close() }
    }

    @Test fun `an early call waits for welcome and receives exactly one answer on that socket`() {
        val server = MockWebServer()
        val sockets = LinkedBlockingQueue<WebSocket>()
        val calls = LinkedBlockingQueue<String>()
        val replies = LinkedBlockingQueue<JSONObject>()
        server.enqueue(respond(reply = { replies.add(it) }) { socket ->
            socket.send(early("first"))
            socket.send(early("first"))
            sockets.add(socket)
        })
        val client = client(server, call = {
            calls.add(it.id)
            it.result(JSONObject().put("ready", true))
        }) { _, _ -> }
        try {
            client.start()
            val socket = checkNotNull(sockets.poll(5, TimeUnit.SECONDS))
            assertNull(calls.poll(150, TimeUnit.MILLISECONDS))
            assertTrue(socket.send(welcome))
            val result = checkNotNull(replies.poll(5, TimeUnit.SECONDS))
            assertEquals("first", result.getString("id"))
            assertTrue(result.getBoolean("ok"))
            assertTrue(result.getJSONObject("body").getBoolean("ready"))
            assertEquals("first", calls.poll())
            assertTrue(socket.send(welcome))
            assertNull(calls.poll(150, TimeUnit.MILLISECONDS))
        } finally { client.stop(); server.close() }
    }

    @Test fun `no early call survives a disconnect overflow handshake error or mismatched identity`() {
        for (scenario in listOf("close", "overflow", "error", "wrong-device")) {
            val server = MockWebServer()
            val ready = CountDownLatch(1)
            val calls = LinkedBlockingQueue<String>()
            server.enqueue(respond { socket ->
                socket.send(early("first"))
                when (scenario) {
                    "close" -> socket.close(1001, "leaving")
                    "overflow" -> repeat(32) { socket.send(early("call-$it")) }
                    "error" -> {
                        socket.send("""{"type":"error","id":"first","code":"refused"}""")
                        socket.send(welcome)
                    }
                    "wrong-device" -> socket.send(welcome.replace("phone", "other"))
                }
            })
            server.enqueue(respond { it.send(welcome) })
            val client = client(server, call = { calls.add(it.id) }) { online, _ -> if (online) ready.countDown() }
            try {
                client.start()
                assertTrue(scenario, ready.await(5, TimeUnit.SECONDS))
                assertNull(scenario, calls.poll(150, TimeUnit.MILLISECONDS))
                assertEquals(scenario, if (scenario in listOf("close", "overflow")) 2 else 1, server.requestCount)
            } finally { client.stop(); server.close() }
        }
    }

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
