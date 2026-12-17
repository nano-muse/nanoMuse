package io.github.nanomuse.solina

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SolinaPhaseATest {

    @Test
    fun consentLabelsAreRecognisedInEnglishPersianArabic() {
        assertEquals(ConsentKind.AGE, ConsentWords.classify("I am over 18"))
        assertEquals(ConsentKind.AGE, ConsentWords.classify("18+"))
        assertEquals(ConsentKind.AGE, ConsentWords.classify("تایید سن بالای ۱۸"))
        assertEquals(ConsentKind.COOKIE, ConsentWords.classify("Accept all cookies"))
        assertEquals(ConsentKind.COOKIE, ConsentWords.classify("قبول همه کوکی‌ها"))
        assertEquals(ConsentKind.TERMS, ConsentWords.classify("I agree to the terms"))
        assertEquals(ConsentKind.TERMS, ConsentWords.classify("موافقم"))
        assertEquals(ConsentKind.CONTINUE, ConsentWords.classify("Continue"))
        assertEquals(ConsentKind.CONTINUE, ConsentWords.classify("ادامه"))
        assertNull(ConsentWords.classify("Search"))
        assertNull(ConsentWords.classify(""))
    }

    @Test
    fun consentGrantTargetIsBoundToKindAndHost() {
        assertEquals("cookie:example.com", ConsentWords.target(ConsentKind.COOKIE, "example.com"))
        assertEquals("terms:example.com", ConsentWords.target(ConsentKind.TERMS, "example.com"))
    }

    @Test
    fun defaultsPreservePreviousBehaviour() {
        val s = SolinaPrefs.Snapshot()
        assertFalse(s.mayConfirmAge)
        assertFalse(s.adultAllowed)
        assertFalse(s.rootAccess)
        assertEquals(SolinaProfile.PERSONAL, s.profile)
    }

    @Test
    fun childProfileBlocksAgeAndAdultAndMoney() {
        val s = SolinaPrefs.Snapshot(
            age18Confirmation = true,
            adultSection = true,
            profile = SolinaProfile.CHILD,
        )
        assertFalse(s.mayConfirmAge)
        assertFalse(s.adultAllowed)
        assertFalse(s.moneyAllowed)
    }

    @Test
    fun adultNeedsAgeConfirmationToo() {
        assertFalse(SolinaPrefs.Snapshot(adultSection = true).adultAllowed)
        assertTrue(
            SolinaPrefs.Snapshot(age18Confirmation = true, adultSection = true).adultAllowed,
        )
    }

    @Test
    fun dangerousRootCommandsAreFlagged() {
        assertTrue(RootAccess.isDangerous("rm -rf /"))
        assertTrue(RootAccess.isDangerous("dd if=/dev/zero of=/dev/block/sda"))
        assertTrue(RootAccess.isDangerous("pm uninstall com.example.app"))
        assertTrue(RootAccess.isDangerous("reboot"))
        assertFalse(RootAccess.isDangerous("id"))
        assertFalse(RootAccess.isDangerous("ls /data"))
    }
}
