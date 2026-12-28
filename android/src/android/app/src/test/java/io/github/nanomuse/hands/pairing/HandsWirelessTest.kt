package io.github.nanomuse.hands.pairing

import android.content.ContentResolver
import android.content.Context
import android.content.SharedPreferences
import android.net.Uri
import android.net.nsd.NsdManager
import android.provider.Settings
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.mockito.Answers
import org.mockito.ArgumentMatchers.any
import org.mockito.ArgumentMatchers.anyInt
import org.mockito.ArgumentMatchers.anyString
import org.mockito.Mockito.doAnswer
import org.mockito.Mockito.mock
import org.mockito.Mockito.mockStatic
import org.mockito.Mockito.never
import org.mockito.Mockito.verify
import org.mockito.Mockito.`when`
import java.io.File
import java.security.KeyStoreSpi
import java.security.Provider
import java.security.Security

/** Runs the real connection code on a paired phone whose wireless debugging service never answers. */
class HandsWirelessTest {
    @get:Rule val folder = TemporaryFolder()

    private val searching = CompletableDeferred<Unit>()
    private val nsd = mock(NsdManager::class.java)
    private val ports = mock(SharedPreferences.Editor::class.java, Answers.RETURNS_SELF)
    private val keys = mock(KeyStoreSpi::class.java)
    private val keyStore = FakeKeyStore(keys)
    private val context = mock(Context::class.java)
    private lateinit var marker: File

    @Before
    fun pairedPhone() {
        val preferences = mock(SharedPreferences::class.java)
        `when`(preferences.getInt(anyString(), anyInt())).thenReturn(-1)
        `when`(preferences.edit()).thenReturn(ports)
        `when`(context.applicationContext).thenReturn(context)
        `when`(context.contentResolver).thenReturn(mock(ContentResolver::class.java))
        `when`(context.noBackupFilesDir).thenReturn(folder.root)
        `when`(context.getSharedPreferences(anyString(), anyInt())).thenReturn(preferences)
        `when`(context.getSystemService(NsdManager::class.java)).thenReturn(nsd)
        doAnswer { searching.complete(Unit) }
            .`when`(nsd).discoverServices(anyString(), anyInt(), any(NsdManager.DiscoveryListener::class.java))
        Security.addProvider(keyStore)
        // The android.jar stub has no settings URIs, which DeveloperSettings reads when it is first used.
        val uri = mock(Uri::class.java)
        mockStatic(Settings.Global::class.java).use { settings ->
            settings.`when`<Uri> { Settings.Global.getUriFor(anyString()) }.thenReturn(uri)
            DeveloperSettings.developerOptionsUri
        }
        HandsWireless.refreshState(context)
        marker = folder.newFile("hands-wireless-paired")
    }

    @After
    fun removeKeyStore() = Security.removeProvider(keyStore.name)

    private suspend fun CoroutineScope.startConnecting() = launch(Dispatchers.Default) {
        HandsWireless.connectAndActivate(context)
    }.also {
        withTimeout(10_000) { searching.await() }
        assertEquals(WirelessStatus.Connecting, HandsWireless.status.value)
    }

    private fun assertPairingKept() {
        assertTrue(marker.isFile)
        verify(ports, never()).remove(anyString())
        verify(keys, never()).engineDeleteEntry(anyString())
    }

    @Test
    fun cancelledConnectionDoesNotStayConnecting() = runBlocking {
        startConnecting().cancelAndJoin()

        assertEquals(WirelessStatus.WirelessDebuggingOff, HandsWireless.status.value)
        assertPairingKept()
    }

    @Test
    fun timedOutReconnectFailsAndKeepsThePairing() = runBlocking {
        assertFalse(HandsWireless.reconnect(context, timeoutMs = 1_000))

        assertEquals(WirelessStatus.Failed(WirelessFailure.ConnectFailed), HandsWireless.status.value)
        assertPairingKept()
    }

    @Test
    fun abandonedConnectionKeepsThePairing() = runBlocking {
        val connecting = startConnecting()
        HandsWireless.cancelAttempt(context)
        assertEquals(WirelessStatus.WirelessDebuggingOff, HandsWireless.status.value)

        connecting.join()
        assertEquals(WirelessStatus.WirelessDebuggingOff, HandsWireless.status.value)
        assertPairingKept()
    }

    @Test
    fun droppedConnectionOffersARetry() {
        HandsWireless.refreshState(context)
        assertEquals(WirelessStatus.WirelessDebuggingOff, HandsWireless.status.value)

        HandsWireless.reportDropped(context)
        assertEquals(WirelessStatus.Failed(WirelessFailure.ConnectFailed), HandsWireless.status.value)
        assertPairingKept()
    }

    @Test
    fun forgetEndsTheConnectionAndClearsThePairing() = runBlocking {
        val connecting = startConnecting()
        HandsWireless.forget(context)

        assertFalse(marker.exists())
        verify(ports).remove("last_connect_port")
        verify(keys).engineDeleteEntry("nanomuse_hands_wireless_sign")
        connecting.join()
        assertEquals(WirelessStatus.NotPaired, HandsWireless.status.value)
    }

    @Suppress("DEPRECATION")
    private class FakeKeyStore(keys: KeyStoreSpi) : Provider("FakeAndroidKeyStore", 1.0, "") {
        init {
            putService(object : Service(this, "KeyStore", "AndroidKeyStore", keys.javaClass.name, null, null) {
                override fun newInstance(parameter: Any?): Any = keys
            })
        }
    }
}
