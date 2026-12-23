package io.github.nanomuse.cloud

import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class CloudSessionTest {
    @Test fun slowColdStartDoesNotCacheTheEmptyProviderPlaceholder() = runBlocking {
        val session = CloudSession()
        val loaded = MutableStateFlow(false)
        var reads = 0
        val restore = launch(start = CoroutineStart.UNDISPATCHED) {
            session.restore(loaded) { reads++; true }
        }
        // The activity already started, or the first load failed and a retry is pending.
        assertNull(session.signedIn.value)
        assertFalse(session.canJoin(enabled = true))
        assertEquals(0, reads)
        loaded.value = true
        withTimeout(2_000L) { restore.join() }
        assertEquals(1, reads)
        assertEquals(true, session.signedIn.value)
        assertTrue(session.canJoin(enabled = true))
        assertFalse(session.canJoin(enabled = false))
    }

    @Test fun explicitSignOutWinsEvenIfTheOldKeyCanStillBeRead() = runBlocking {
        val session = CloudSession()
        session.restore(MutableStateFlow(true)) {
            session.changed(false)
            true // stale read, account data is still being put aside
        }
        assertEquals(false, session.signedIn.value)
        assertFalse(session.canJoin(enabled = true))
    }

    @Test fun aLaterSignInWinsOverAQueuedRestoreAndRespectsTheDeviceSwitch() = runBlocking {
        val session = CloudSession()
        val loaded = MutableStateFlow(false)
        val restore = launch(start = CoroutineStart.UNDISPATCHED) {
            session.restore(loaded) { error("must not re-read an explicitly changed account") }
        }
        session.changed(true)
        loaded.value = true
        withTimeout(2_000L) { restore.join() }
        assertTrue(session.canJoin(enabled = true))
        assertFalse(session.canJoin(enabled = false))
        session.changed(false)
        assertFalse(session.canJoin(enabled = true))
        session.changed(true)
        assertTrue(session.canJoin(enabled = true))
    }

    @Test fun aLoadedStoreWithoutAnAccountReallyIsSignedOut() = runBlocking {
        val session = CloudSession()
        session.restore(MutableStateFlow(true)) { false }
        assertEquals(false, session.signedIn.value)
        assertFalse(session.canJoin(enabled = true))
    }

    @Test fun aTransientReadFailureCanRetryButAnExplicitSignOutCannot() = runBlocking {
        val session = CloudSession()
        session.readFailed()
        assertFalse(session.canJoin(enabled = true))
        assertTrue(session.needsRestore)
        session.restore(MutableStateFlow(true)) { true }
        assertTrue(session.canJoin(enabled = true))
        session.changed(false)
        session.readFailed()
        session.restore(MutableStateFlow(true)) { error("old key must not be used") }
        assertFalse(session.needsRestore)
        assertFalse(session.canJoin(enabled = true))
    }

    @Test fun onlyTheStillForegroundedWaiterPullsWhenConfigurationArrives() = runBlocking {
        val session = CloudSession()
        var pulls = 0
        fun foreground() = launch(start = CoroutineStart.UNDISPATCHED) {
            if (session.awaitSignedIn()) pulls++
        }
        foreground().cancelAndJoin()
        val active = foreground()
        assertEquals(0, pulls)
        session.restore(MutableStateFlow(true)) { true }
        withTimeout(2_000L) { active.join() }
        assertEquals(1, pulls)
        session.changed(false)
        foreground().join()
        assertEquals(1, pulls)
    }
}
