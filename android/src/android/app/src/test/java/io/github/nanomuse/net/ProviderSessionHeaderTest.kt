package io.github.nanomuse.net

import com.openminis.app.data.model.ProviderCredential
import com.openminis.app.data.model.ProviderInstance
import com.openminis.app.data.model.ProviderType
import io.github.nanomuse.cloud.Provenance
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import kotlin.coroutines.EmptyCoroutineContext

/**
 * Unit tests for [ProviderSessionHeaderStore] and [ProviderSessionHeader] policy rules:
 * default-off opt-in, persisted opaque UUIDv4 tokens scoped per `(chat, provider)`, draft
 * exclusion, cleanup on chat/provider deletion, and provider-eligibility gating (Issue #1066).
 */
class ProviderSessionHeaderTest {
    private val uuidV4Rx = Regex("^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")

    internal class InMemoryKeyValueStore : SessionHeaderKeyValueStore {
        private val booleans = LinkedHashMap<String, Boolean>()
        private val strings = LinkedHashMap<String, String>()

        override fun getBoolean(key: String, defaultValue: Boolean): Boolean =
            booleans[key] ?: defaultValue

        override fun putBoolean(key: String, value: Boolean) {
            booleans[key] = value
        }

        override fun getString(key: String): String? = strings[key]

        override fun putString(key: String, value: String) {
            strings[key] = value
        }

        override fun keys(): Set<String> = booleans.keys + strings.keys

        override fun removeAll(keys: Collection<String>) {
            for (k in keys) {
                booleans.remove(k)
                strings.remove(k)
            }
        }
    }

    private lateinit var backing: InMemoryKeyValueStore
    private lateinit var store: ProviderSessionHeaderStore

    @Before
    fun setUp() {
        backing = InMemoryKeyValueStore()
        store = ProviderSessionHeaderStore(backing)
        ProviderSessionHeader.setStoreForTests(store)
    }

    @After
    fun tearDown() {
        ProviderSessionHeader.setStoreForTests(null)
    }

    @Test
    fun `disabled by default and writes nothing until opted in`() {
        assertFalse(store.isEnabled("p1"))
        assertNull(store.tokenFor("p1", "chat-1"))
        assertTrue(backing.keys().isEmpty())
    }

    @Test
    fun `enabled provider mints a stable opaque UUIDv4 that survives restart`() {
        store.setEnabled("p1", true)
        assertTrue(store.isEnabled("p1"))

        val first = store.tokenFor("p1", "chat-1")
        assertNotNull(first)
        assertTrue("expected canonical UUIDv4, got $first", uuidV4Rx.matches(first!!))
        assertEquals(first, store.tokenFor("p1", "chat-1"))

        // Simulate an app restart by constructing a new store over the same backing persistence.
        val afterRestart = ProviderSessionHeaderStore(backing)
        assertTrue(afterRestart.isEnabled("p1"))
        assertEquals(first, afterRestart.tokenFor("p1", "chat-1"))
    }

    @Test
    fun `tokens are isolated per chat and per provider`() {
        store.setEnabled("p1", true)
        store.setEnabled("p2", true)

        val chat1P1 = store.tokenFor("p1", "chat-1")!!
        val chat2P1 = store.tokenFor("p1", "chat-2")!!
        val chat1P2 = store.tokenFor("p2", "chat-1")!!

        assertNotEquals("different chats on the same provider must differ", chat1P1, chat2P1)
        assertNotEquals("the same chat on different providers must differ", chat1P1, chat1P2)
        assertNotEquals(chat2P1, chat1P2)
        assertNull("provider without opt-in gets nothing", store.tokenFor("p3", "chat-1"))
    }

    @Test
    fun `toggling off suppresses emission and re-enabling keeps the chat token`() {
        store.setEnabled("p1", true)
        val token = store.tokenFor("p1", "chat-1")!!

        store.setEnabled("p1", false)
        assertNull(store.tokenFor("p1", "chat-1"))

        store.setEnabled("p1", true)
        assertEquals(token, store.tokenFor("p1", "chat-1"))
    }

    @Test
    fun `draft and blank ids never mint or persist tokens`() {
        store.setEnabled("p1", true)
        assertNull(store.tokenFor("p1", ""))
        assertNull(store.tokenFor("p1", "   "))
        assertNull(store.tokenFor("p1", "__new__draft-123"))
        assertNull(store.tokenFor("", "chat-1"))
        assertEquals(setOf("enabled:p1"), backing.keys())
    }

    @Test
    fun `headerValue requires a Provenance Session in the coroutine context`() {
        store.setEnabled("p1", true)
        assertNull(ProviderSessionHeader.headerValue("p1", EmptyCoroutineContext))
        assertNull(ProviderSessionHeader.headerValue(null, Provenance.Session("chat-1")))

        val value = ProviderSessionHeader.headerValue("p1", Provenance.Session("chat-1"))
        assertNotNull(value)
        assertEquals(value, ProviderSessionHeader.headerValue("p1", Provenance.Session("chat-1")))
    }

    @Test
    fun `clearSession drops tokens for that chat across all providers only`() {
        store.setEnabled("p1", true)
        store.setEnabled("p2", true)
        val c1p1 = store.tokenFor("p1", "chat-1")!!
        val c1p2 = store.tokenFor("p2", "chat-1")!!
        val c2p1 = store.tokenFor("p1", "chat-2")!!
        val c2p2 = store.tokenFor("p2", "chat-2")!!

        store.clearSession("chat-1")

        // Other chats keep their tokens; deleted chat would mint fresh ones if ever reused.
        assertEquals(c2p1, store.tokenFor("p1", "chat-2"))
        assertEquals(c2p2, store.tokenFor("p2", "chat-2"))
        assertNotEquals(c1p1, store.tokenFor("p1", "chat-1"))
        assertNotEquals(c1p2, store.tokenFor("p2", "chat-1"))
    }

    @Test
    fun `clearProvider drops the opt-in flag and all tokens for that provider only`() {
        store.setEnabled("p1", true)
        store.setEnabled("p2", true)
        val c1p1 = store.tokenFor("p1", "chat-1")!!
        val c1p2 = store.tokenFor("p2", "chat-1")!!

        store.clearProvider("p1")

        assertFalse(store.isEnabled("p1"))
        assertNull(store.tokenFor("p1", "chat-1"))
        assertTrue(store.isEnabled("p2"))
        assertEquals(c1p2, store.tokenFor("p2", "chat-1"))

        store.setEnabled("p1", true)
        assertNotEquals(c1p1, store.tokenFor("p1", "chat-1"))
    }

    @Test
    fun `colon-containing ids stay unambiguous across clearSession and clearProvider`() {
        store.setEnabled("p:1", true)
        store.setEnabled("p:1:extra", true)

        val a = store.tokenFor("p:1", "chat:a")!!
        val b = store.tokenFor("p:1:extra", "chat:a")!!
        val c = store.tokenFor("p:1", "chat:b")!!

        store.clearProvider("p:1")
        assertFalse(store.isEnabled("p:1"))
        assertEquals(b, store.tokenFor("p:1:extra", "chat:a"))

        store.setEnabled("p:1", true)
        assertNotEquals(a, store.tokenFor("p:1", "chat:a"))
        assertNotEquals(c, store.tokenFor("p:1", "chat:b"))

        val keep = store.tokenFor("p:1:extra", "chat:keep")!!
        store.clearSession("chat:a")
        assertEquals(keep, store.tokenFor("p:1:extra", "chat:keep"))
        assertNotEquals(b, store.tokenFor("p:1:extra", "chat:a"))
    }

    @Test
    fun `supports gates Cloud, decode-only types, and official OAuth without custom base`() {
        fun inst(
            type: ProviderType,
            cred: ProviderCredential = ProviderCredential.apiKey,
            base: String? = null,
        ) = ProviderInstance(
            id = "inst-1",
            label = "Test",
            providerType = type,
            credentialType = cred,
            customBaseURL = base,
        )

        assertTrue(ProviderSessionHeader.supports(inst(ProviderType.openAI), isCloud = false))
        assertTrue(ProviderSessionHeader.supports(inst(ProviderType.openAIResponses), isCloud = false))
        assertTrue(ProviderSessionHeader.supports(inst(ProviderType.anthropic), isCloud = false))
        assertTrue(ProviderSessionHeader.supports(inst(ProviderType.gemini), isCloud = false))
        assertTrue(ProviderSessionHeader.supports(inst(ProviderType.openRouter), isCloud = false))
        assertTrue(ProviderSessionHeader.supports(inst(ProviderType.xAI), isCloud = false))
        assertTrue(ProviderSessionHeader.supports(inst(ProviderType.kimiCode), isCloud = false))

        // nanoMuse Cloud never uses this toggle (it has CloudHeaders).
        assertFalse(ProviderSessionHeader.supports(inst(ProviderType.openAI, base = "https://relay.example"), isCloud = true))

        // Decode-only types cannot serve requests.
        assertFalse(ProviderSessionHeader.supports(inst(ProviderType.antigravity), isCloud = false))
        assertFalse(ProviderSessionHeader.supports(inst(ProviderType.unsupported), isCloud = false))

        // Official vendor OAuth paths without a custom base URL stay untouched.
        assertFalse(ProviderSessionHeader.supports(inst(ProviderType.openAI, ProviderCredential.oauth, base = null), isCloud = false))
        assertFalse(ProviderSessionHeader.supports(inst(ProviderType.anthropic, ProviderCredential.oauth, base = null), isCloud = false))
        assertFalse(ProviderSessionHeader.supports(inst(ProviderType.gemini, ProviderCredential.oauth, base = null), isCloud = false))

        // OAuth instances pointed at a custom gateway/base URL or OpenAI-compat xAI/Kimi OAuth are supported.
        assertTrue(ProviderSessionHeader.supports(inst(ProviderType.openAI, ProviderCredential.oauth, base = "http://127.0.0.1:8080"), isCloud = false))
        assertTrue(ProviderSessionHeader.supports(inst(ProviderType.anthropic, ProviderCredential.oauth, base = "http://127.0.0.1:8080"), isCloud = false))
        assertTrue(ProviderSessionHeader.supports(inst(ProviderType.gemini, ProviderCredential.oauth, base = "http://127.0.0.1:8080"), isCloud = false))
        assertTrue(ProviderSessionHeader.supports(inst(ProviderType.xAI, ProviderCredential.oauth, base = null), isCloud = false))
        assertTrue(ProviderSessionHeader.supports(inst(ProviderType.kimiCode, ProviderCredential.oauth, base = null), isCloud = false))
    }
}
