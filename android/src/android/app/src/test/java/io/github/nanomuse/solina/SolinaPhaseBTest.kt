package io.github.nanomuse.solina

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.LocalTime

class SolinaPhaseBTest {

    @Test
    fun jalaliConversionKnownDates() {
        // Nowruz 1404 = 21 March 2025 (1403 was a leap year); 30 Azar 1405 = 21 December 2026.
        assertEquals(
            JalaliCalendar.JalaliDate(1404, 1, 1),
            JalaliCalendar.fromGregorian(LocalDate.of(2025, 3, 21)),
        )
        assertEquals(
            LocalDate.of(2026, 12, 21),
            JalaliCalendar.jalaliToGregorian(1405, 9, 30),
        )
        assertEquals(
            JalaliCalendar.JalaliDate(1405, 9, 26),
            JalaliCalendar.fromGregorian(LocalDate.of(2026, 12, 17)),
        )
    }

    @Test
    fun jalaliRoundTrip() {
        var date = LocalDate.of(2020, 1, 1)
        repeat(2000) {
            val j = JalaliCalendar.fromGregorian(date)
            assertEquals(date, j.toLocalDate())
            date = date.plusDays(1)
        }
    }

    @Test
    fun persianPhrasesParse() {
        val today = LocalDate.of(2026, 12, 17)
        assertEquals(
            LocalDateTime.of(2026, 12, 18, 7, 0),
            JalaliCalendar.parsePersian("فردا ساعت ۷", today),
        )
        assertEquals(
            LocalDateTime.of(2026, 12, 21, 19, 30),
            JalaliCalendar.parsePersian("۳۰ آذر ساعت 19:30", today),
        )
        assertEquals("نوروز", JalaliCalendar.holiday(JalaliCalendar.JalaliDate(1405, 1, 1)))
    }

    @Test
    fun redactorRemovesSecretsAndPersonalData() {
        val raw = """
            api_key=sk-1234567890abcdef password=hunter2
            mail me at nasser@example.com or 09165159631
            card 6037 9911 2233 4455 from 192.168.1.10
            path /data/data/io.github.solinaprojects.agent/files/secret.txt
            error: connection failed code 500
        """.trimIndent()
        val result = LogRedactor.redact(raw)
        assertFalse(result.text.contains("sk-1234567890abcdef"))
        assertFalse(result.text.contains("hunter2"))
        assertFalse(result.text.contains("nasser@example.com"))
        assertFalse(result.text.contains("09165159631"))
        assertFalse(result.text.contains("6037"))
        assertFalse(result.text.contains("192.168.1.10"))
        assertTrue(result.text.contains("connection failed"))
        assertTrue(result.redactions >= 6)
        assertTrue(result.stillSuspicious.isEmpty())
    }

    @Test
    fun safeSummaryKeepsOnlyErrorLines() {
        val result = LogRedactor.buildExport(
            LogRedactor.Level.SAFE_SUMMARY,
            summaryFa = "مشکل تست",
            technicalLog = "info ok\nerror boom password=x123456\ninfo done",
            appVersion = "1.0",
            device = "test",
        )
        assertTrue(result.text.contains("مشکل تست"))
        assertTrue(result.text.contains("error boom"))
        assertFalse(result.text.contains("x123456"))
        assertFalse(result.text.contains("info ok"))
    }
}
