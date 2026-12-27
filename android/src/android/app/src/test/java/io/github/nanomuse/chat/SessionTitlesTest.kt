package io.github.nanomuse.chat

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SessionTitlesTest {
    @Test fun partialObjectIsNeverTheTitleOfAChat() {
        val response = """{"title":"访谈笔记","category":"research"}"""
        for (i in 0..response.indexOf("笔记") + 2) {
            val prefix = response.take(i)
            assertNull("prefix $i", SessionTitles.parse(prefix))
        }
        for (raw in listOf("{\"\n", "\"{", "{\n\"category\":\"code\"\n}", "{\"title\":", "```json\n{\"", "[{", "")) {
            val title = SessionTitles.parse(raw)?.title ?: SessionTitles.fromPrompt("整理 \n 本周访谈")
            assertEquals("整理 本周访谈", title)
        }
    }

    @Test fun completeJsonIncludesCategoryAndFolder() {
        val raw = "\uFEFF```JSON\n" + """{"category":"code","title":"  版本\n发布  ","folder":"开发"}""" + "\n```"
        assertEquals(SessionTitles.Suggestion("版本 发布", "code", "开发"), SessionTitles.parse(raw))
        assertEquals(SessionTitles.Suggestion("笔记"), SessionTitles.parse("""{"title":"笔记","folder":null,"category":null}"""))
    }

    @Test fun completeStringSurvivesATruncatedEnvelopeButDoesNotAssignAFolder() {
        val raw = """{"folder":"工作","title":"关于 \"index\" 的讨论","category":"co"""
        assertEquals(SessionTitles.Suggestion("关于 \"index\" 的讨论"), SessionTitles.parse(raw))
        assertNull(SessionTitles.parse("""{"title":"缺失结束引号\""""))
    }

    @Test fun rejectsNonTextFieldsAndMachineArtifacts() {
        for (value in listOf("null", "false", "123", "[]", "{}", "\"{\"", "\"\"", "\"null\"", "\"...\"")) {
            assertNull(value, SessionTitles.parse("""{"title":$value}"""))
        }
        assertNull(SessionTitles.parse("<think>draft</think>"))
        assertNull(SessionTitles.parse("null"))
        assertNull(SessionTitles.parse("[]"))
    }

    @Test fun acceptsPlainAndQuotedTitles() {
        assertEquals("会议安排", SessionTitles.parse(" 会议安排\n第二行")?.title)
        assertEquals("Trip plan", SessionTitles.parse("\"Trip plan\"")?.title)
        assertEquals("讨论", SessionTitles.parse("Result: {\"title\":\"讨论\"}")?.title)
    }

    @Test fun interruptedPlainTextAndReasoningDoNotBecomeTitles() {
        assertNull(SessionTitles.parse("A half-written", "MAX_TOKENS"))
        assertNull(SessionTitles.parse(""""title":"""))
        assertNull(SessionTitles.parse("""<think>{"title":"draft"}"""))
        assertEquals("笔记", SessionTitles.parse("""{"title":"笔记","category":""", "length")?.title)
    }

    @Test fun ignoresAnEarlierDraftInsideReasoning() {
        val raw = """<think>{"title":"Draft"}</think>{"title":"讨论结果","category":"research"}"""
        assertEquals(SessionTitles.Suggestion("讨论结果", "research"), SessionTitles.parse(raw))
    }

    @Test fun legacyPrefixesAreHiddenButOtherNamesAreNotModified() {
        for (title in listOf("{", "{\"", "\"{", "{ \"tit", "{ \"title\" : \"", "{\"title\":\"半截", "```json")) {
            assertTrue(title, SessionTitles.maySuggest(title))
            assertNull(title, SessionTitles.display(title))
        }
        for (title in listOf("自定标题", "🔖", "{工具开发}", "C++ {}", "2026", """{"title":"原样显示"}""")) {
            assertFalse(title, SessionTitles.maySuggest(title))
            assertEquals(title, title, SessionTitles.display(title))
        }
        assertTrue(SessionTitles.maySuggest(null))
        assertTrue(SessionTitles.maySuggest("New Chat"))
    }

    @Test fun promptFallbackIsShortAndNeverIncludesTheAttachmentManifest() {
        assertEquals("整理周报", SessionTitles.fromPrompt("整理周报\n<user-attached-files>private</user-attached-files>"))
        assertEquals("整理周报", SessionTitles.fromPrompt("整理周报<user-attached-files>partial"))
        assertNull(SessionTitles.fromPrompt("<user-attached-files>private</user-attached-files>"))
        assertNull(SessionTitles.fromPrompt("{\""))
        assertEquals("a".repeat(29) + "…", SessionTitles.fromPrompt("a".repeat(29) + "🙂b"))
    }
}
