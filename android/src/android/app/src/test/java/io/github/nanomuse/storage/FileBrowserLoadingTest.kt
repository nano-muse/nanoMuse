package io.github.nanomuse.storage

import com.openminis.app.ui.chat.ChatViewModelStore
import com.openminis.app.ui.navigation.Routes
import com.openminis.app.ui.navigation.newDraftSessionId
import com.openminis.app.ui.sandbox.FileBrowserViewModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.resetMain
import kotlinx.coroutines.test.setMain
import kotlinx.coroutines.withTimeout
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

@OptIn(ExperimentalCoroutinesApi::class)
class FileBrowserLoadingTest {
    @get:Rule val tmp = TemporaryFolder()

    @Before fun installMain() { Dispatchers.setMain(Dispatchers.Unconfined) }
    @After fun restoreMain() { Dispatchers.resetMain() }

    @Test fun openingFilesWithoutReenteringANewChatUsesThePersistedRoute() {
        val draft = newDraftSessionId()
        val persisted = java.util.UUID.randomUUID().toString()
        try {
            ChatViewModelStore.rename(draft, persisted)
            assertEquals(Routes.chatFiles(persisted), Routes.chatFiles(draft))
        } finally {
            ChatViewModelStore.release(persisted)
        }
    }

    @Test fun unsentDraftShowsNoFilesInsteadOfFailingTheOwnershipCheck() = runBlocking {
        tmp.newFile("not-a-chat-file")
        val draft = FileBrowserViewModel(tmp.root, sessionId = "__new__draft")
        val state = withTimeout(2_000) { draft.uiState.first { !it.isLoading } }
        assertTrue(state.isEmpty)
        assertTrue(state.items.isEmpty())
        assertFalse(state.canSelect)
        assertNull(state.errorRes)
    }

    @Test fun listingThousandsOfFramesPreservesSortAndCancelsWhenGoingBack() = runBlocking {
        val frames = tmp.newFolder("frames")
        repeat(5_000) { frames.resolve("$it.png").createNewFile() }
        frames.resolve(".hidden").createNewFile()
        val browser = FileBrowserViewModel(tmp.root)
        withTimeout(20_000) {
            val root = browser.uiState.first { !it.isLoading }
            val folder = root.items.single()
            // A generic rootfs browser must not gain a recursive delete action.
            assertFalse(root.canSelect)
            browser.navigateTo(folder)
            assertTrue(browser.goBack())
            assertEquals(root.items, browser.uiState.first { !it.isLoading }.items)
            browser.navigateTo(folder)
            val contents = browser.uiState.first { !it.isLoading }
            assertEquals(5_000, contents.items.size)
            assertEquals("0.png", contents.items.first().name)
            assertEquals(frames.absolutePath, contents.currentPath)
            browser.setShowHidden(true)
            assertEquals(5_001, browser.uiState.first { !it.isLoading }.items.size)
        }
    }
}
