package io.github.nanomuse.cloud

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.first

/** Process-local account state. An unloaded provider store cannot answer "signed out". */
internal class CloudSession {
    private val state = MutableStateFlow<Boolean?>(null)
    val signedIn: StateFlow<Boolean?> = state.asStateFlow()

    @Volatile var needsRestore = true
        private set

    suspend fun restore(configLoaded: StateFlow<Boolean>, read: () -> Boolean) {
        // The initial disk read can fail. A later successful retry also wakes this waiter.
        configLoaded.first { it }
        // Sign-in or sign-out may have completed while waiting or while reading the key.
        if (!needsRestore) return
        val present = read()
        synchronized(this) {
            if (needsRestore) changed(present)
        }
    }

    /** Fail closed on a keystore error, but allow a later foreground retry. */
    @Synchronized
    fun readFailed() {
        if (needsRestore) state.value = false
    }

    @Synchronized
    fun changed(signedIn: Boolean) {
        needsRestore = false
        state.value = signedIn
    }

    /** The ON_START pull can wait for the cold read, and ON_STOP can cancel that wait. */
    suspend fun awaitSignedIn(): Boolean = signedIn.first { it != null } == true

    /** Checked again under the hub lock, immediately before reading a key for a new socket. */
    fun canJoin(enabled: Boolean): Boolean = enabled && state.value == true
}
