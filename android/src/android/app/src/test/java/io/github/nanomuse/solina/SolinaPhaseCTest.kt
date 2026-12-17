package io.github.nanomuse.solina

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.LocalTime

class SolinaPhaseCTest {

    @Test
    fun messengerPackagesResolve() {
        assertEquals("telegram", Messengers.appForPackage("org.telegram.messenger.web")?.id)
        assertEquals("whatsapp", Messengers.appForPackage("com.whatsapp")?.id)
        assertEquals(null, Messengers.appForPackage("com.example.other"))
        assertTrue(Messengers.apps.any { it.id == "bale" })
        assertTrue(Messengers.apps.any { it.id == "eitaa" })
        assertTrue(Messengers.apps.any { it.id == "rubika" })
    }

    @Test
    fun importantWordsDetected() {
        assertTrue(Messengers.looksImportant("جلسه فردا ساعت ۷"))
        assertTrue(Messengers.looksImportant("urgent: payment due"))
        assertFalse(Messengers.looksImportant("سلام خوبی"))
    }

    @Test
    fun automationDueRules() {
        val rules = listOf(
            Automation.Rule("1", Automation.Trigger.TIME, "07:00", "summarise"),
            Automation.Rule("2", Automation.Trigger.TIME, "07:00", "off", enabled = false),
            Automation.Rule("3", Automation.Trigger.WIFI_CONNECTED, "", "sync"),
        )
        assertEquals(
            listOf("1"),
            Automation.dueRules(rules, Automation.Trigger.TIME, LocalTime.of(7, 0)).map { it.id },
        )
        assertEquals(
            listOf("3"),
            Automation.dueRules(rules, Automation.Trigger.WIFI_CONNECTED).map { it.id },
        )
        assertTrue(
            Automation.dueRules(rules, Automation.Trigger.TIME, LocalTime.of(8, 0)).isEmpty(),
        )
    }
}
