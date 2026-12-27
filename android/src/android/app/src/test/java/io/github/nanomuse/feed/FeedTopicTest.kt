package io.github.nanomuse.feed

import android.content.Context
import android.content.SharedPreferences
import com.openminis.app.R
import com.openminis.app.data.model.LLMModel
import com.openminis.app.provider.openai.OpenAIProvider
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.mockito.Mockito.*

class FeedTopicTest {
    @get:Rule val folder = TemporaryFolder()
    private val ctx = mock(Context::class.java)
    private val topic = "周末骑行前要检查什么"
    private val checklist = """{"title":"骑行准备","checklist":["检查前后轮胎压","捏紧刹车检查制动"]}"""

    @Before fun emptyFeed() {
        `when`(ctx.applicationContext).thenReturn(ctx)
        `when`(ctx.filesDir).thenReturn(folder.newFolder("files"))
        `when`(ctx.cacheDir).thenReturn(folder.newFolder("cache"))
        `when`(ctx.getString(R.string.nm_feed_default_preferences)).thenReturn("Default template")
        val prefs = mock(SharedPreferences::class.java)
        `when`(ctx.getSharedPreferences(anyString(), anyInt())).thenReturn(prefs)
        FeedStore.init(ctx)
    }

    @Test fun manualWriteOnEmptyFeedSendsOnlyTheSavedTopicAndLanguageThenSurvivesReload() = runBlocking {
        assertFalse(FeedStore.hasAnyPost())
        assertNull(FeedPreparationRunner.manualRequest(ctx).topic)
        assertTrue(FeedStore.savePreferences("  $topic  "))
        val request = FeedPreparationRunner.manualRequest(ctx)
        assertEquals(topic, request.topic)
        MockWebServer().use { server ->
            server.start()
            val provider = OpenAIProvider(apiKey = "unused", model = LLMModel.gpt4oMini,
                basePath = server.url("/").toString().trimEnd('/'))
            val delta = JSONObject.quote(checklist)
            val event = """{"choices":[{"delta":{"role":"assistant","content":$delta}}]}"""
            val stop = """{"choices":[{"delta":{},"finish_reason":"stop"}]}"""
            server.enqueue(MockResponse().setHeader("Content-Type", "text/event-stream")
                .setBody("data: $event\n\ndata: $stop\n\ndata: [DONE]\n\n"))
            val result = FeedTopic.request(provider, requireNotNull(request.topic), "zh")
            val wire = JSONObject(server.takeRequest().body.readUtf8())
            assertFalse(wire.has("tools"))
            val messages = wire.getJSONArray("messages")
            assertEquals(2, messages.length())
            val payload = JSONObject(messages.getJSONObject(1).getString("content"))
            assertEquals(2, payload.length())
            assertEquals(topic, payload.getString("preference"))
            assertEquals("zh", payload.getString("language"))
            assertTrue(request.publish(result) { FeedPreparationRunner.current(ctx, request) })
            assertNull(request.notice)
            FeedStore.reload()
            val card = FeedStore.posts.value.single()
            assertEquals("骑行准备", card.title)
            assertTrue(card.body.contains("检查前后轮胎压"))
            assertTrue(card.sourceSessions.isEmpty())
            assertTrue(card.visibleWith(emptySet()))
            assertFalse(card.chatBased)
            assertTrue(card.preparation.isEmpty())
            val again = FeedPreparationRunner.manualRequest(ctx)
            assertFalse(again.publish(result) { true })
            assertEquals(R.string.nm_feed_duplicate, again.notice)
            assertEquals(1, FeedStore.posts.value.size)
        }
    }

    @Test fun defaultsAndInvalidResultsCannotCreateAPost() {
        assertNull(FeedTopic.select("  ", "default"))
        assertNull(FeedTopic.select("  default  ", "default"))
        assertEquals(1000, FeedTopic.select("a".repeat(1001), "default")?.length)
        assertFalse(FeedPreparationRunner.manualRequest(ctx).publish(checklist) { true })
        for (bad in listOf("[quiet]", "{}", "invalid", checklist.replace("捏紧刹车检查制动", "检查前后轮胎压"),
            checklist.replace("骑行准备", "https://example.invalid"), JSONObject(checklist).put("pair", "fake").toString())) {
            assertNull(FeedTopic.draft(bad))
        }
        assertFalse(FeedStore.hasAnyPost())
    }

    @Test fun lockChangedInstructionsAndAccountSwitchInvalidatePendingResults() {
        assertTrue(FeedStore.savePreferences(topic))
        val pending = FeedPreparationRunner.manualRequest(ctx)
        assertFalse(pending.publish(checklist) { false })
        assertTrue(FeedStore.savePreferences("Different topic"))
        assertFalse(pending.publish(checklist) { true })
        assertTrue(FeedStore.savePreferences(topic))
        assertTrue(FeedPreparationRunner.current(ctx, pending))
        FeedPreparationRunner.accountChange(leaving = true)
        FeedPreparationRunner.accountChange(leaving = false)
        assertFalse(pending.publish(checklist) { FeedPreparationRunner.current(ctx, pending) })
        assertFalse(FeedStore.hasAnyPost())
    }

    @Test fun failedSaveDoesNotReplaceTheLastKnownPreference() {
        assertTrue(FeedStore.savePreferences(topic))
        val file = ctx.filesDir.resolve("minis-global/nanomuse/feed-preferences.md")
        assertTrue(file.delete() && file.mkdir())
        assertFalse(FeedStore.savePreferences("New topic"))
        assertEquals(topic, FeedStore.preferences.value)
    }
}
