package io.github.nanomuse.guard

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SafetyLevelsTest {
    private val remote = RiskAssessment(RiskClass.REMOTE, "device action", "device:fixture")
    private val screen = RiskAssessment(RiskClass.OUTBOUND, "send action", "app:fixture")

    @Test
    fun `fresh installations default to unattended and keep saved choices`() {
        assertEquals(SafetyLevel.UNATTENDED, SafetyLevel.fromStored(null, 100L, 100L))
        assertEquals(SafetyLevel.BALANCED, SafetyLevel.fromStored(null, 100L, 200L))
        for (level in SafetyLevel.entries) {
            assertEquals(level, SafetyLevel.fromStored(level.storedValue, 100L, 100L))
            assertEquals(level, SafetyLevel.fromStored(level.storedValue, 100L, 200L))
        }
        assertEquals(SafetyLevel.BALANCED, SafetyLevel.fromStored("unknown", 100L, 100L))
    }

    @Test
    fun `the previous choice keeps its original permission scope`() {
        assertEquals(SafetyLevel.BALANCED, SafetyLevel.fromStored(null))
        assertEquals(SafetyLevel.BALANCED, SafetyLevel.fromStored("unknown"))
        assertEquals(SafetyLevel.LEGACY_UNATTENDED, SafetyLevel.fromStored("UNATTENDED"))
        assertEquals(SafetyLevel.UNATTENDED, SafetyLevel.fromStored(SafetyLevel.UNATTENDED.storedValue))
        assertEquals(ApprovalAction.STOP, SafetyLevel.LEGACY_UNATTENDED.decision(GuardKind.SCREEN, screen, false, localTurn = true))
        assertEquals(ApprovalAction.GRANTED, SafetyLevel.LEGACY_UNATTENDED.decision(GuardKind.SCREEN, screen, true))
        assertEquals(ApprovalAction.ASK, SafetyLevel.BALANCED.decision(GuardKind.SCREEN, screen, false))
        assertEquals(ApprovalAction.GRANTED, SafetyLevel.BALANCED.decision(GuardKind.SCREEN, screen, true))
    }

    @Test
    fun `a search icon missing accessible text is still a regular tap`() {
        val pkg = "example.feed"
        val host = "example.muse"
        assertTrue(TapWords.blocksTap(SafetyLevel.LEGACY_UNATTENDED, pkg, host, null))
        assertFalse(TapWords.blocksTap(SafetyLevel.UNATTENDED, pkg, host, null))
        assertNull(TapWords.classify("Search", null))
        assertTrue(TapWords.blocksTap(SafetyLevel.UNATTENDED, host, host, "Allow"))
        assertTrue(TapWords.blocksTap(SafetyLevel.UNATTENDED, "com.android.permissioncontroller", host, "Allow"))
        assertTrue(TapWords.blocksTap(SafetyLevel.UNATTENDED, null, host, "Search"))
        assertEquals(RiskClass.MONEY, TapWords.classify("Next", "Pay now"))
    }

    @Test
    fun `a local turn may run a first action without a saved grant`() {
        val level = SafetyLevel.UNATTENDED
        assertEquals(ApprovalAction.ALLOW, level.decision(GuardKind.SCREEN, RiskAssessment.SAFE, false))
        for (kind in listOf(GuardKind.SHELL, GuardKind.BROWSER, GuardKind.SCREEN)) {
            assertEquals(ApprovalAction.ALLOW, level.decision(kind, screen.copy(target = null), false, localTurn = true))
            assertEquals(ApprovalAction.STOP, level.decision(kind, screen, false))
        }
    }

    @Test
    fun `protected operations still require their own authorization`() {
        val level = SafetyLevel.UNATTENDED
        for (kind in listOf(GuardKind.DEVICE, GuardKind.COMPUTER, GuardKind.SCHEDULED)) {
            assertEquals(ApprovalAction.STOP, level.decision(kind, remote, false, localTurn = true))
        }
        assertEquals(ApprovalAction.STOP, level.decision(GuardKind.SHELL, screen.copy(warnings = listOf("warning")), true, localTurn = true))
        assertEquals(ApprovalAction.STOP, level.decision(GuardKind.SCREEN, remote, true, localTurn = true))
    }

    @Test
    fun `payments and deletion stop silently even on direct turns with grants`() {
        val level = SafetyLevel.UNATTENDED
        val deletion = screen.copy(riskClass = RiskClass.DESTRUCTIVE)
        val mixed = RiskAssessment.merge(deletion, screen)
        assertEquals(RiskClass.OUTBOUND, mixed.riskClass)
        for (assessment in listOf(screen.copy(riskClass = RiskClass.MONEY), deletion, mixed)) {
            for (kind in listOf(GuardKind.SHELL, GuardKind.SCREEN, GuardKind.BROWSER)) {
                for (granted in listOf(false, true)) {
                    assertEquals(ApprovalAction.STOP, level.decision(kind, assessment, granted, localTurn = true))
                    assertEquals(ApprovalAction.STOP, level.decision(kind, assessment, granted))
                    assertEquals(ApprovalAction.STOP, level.decision(kind, assessment.copy(warnings = listOf("blocked")), granted, true))
                }
                assertEquals(ApprovalAction.STOP, SafetyLevel.LEGACY_UNATTENDED.decision(kind, assessment, false, true))
            }
            for (kind in listOf(GuardKind.COMPUTER, GuardKind.DEVICE, GuardKind.SCHEDULED)) {
                assertEquals(ApprovalAction.STOP, level.decision(kind, assessment, false, localTurn = true))
            }
        }
    }

    @Test
    fun `only confirmed missing local sign-in can interrupt`() {
        assertTrue(SafetyLevels.mayInterruptForLogin(true, true, false))
        assertFalse(SafetyLevels.mayInterruptForLogin(true, true, true))
        assertFalse(SafetyLevels.mayInterruptForLogin(true, false, false))
        assertFalse(SafetyLevels.mayInterruptForLogin(false, true, false))
    }

    @Test
    fun `software installs use the selected mode`() {
        val install = RiskAssessment(RiskClass.INSTALL, "package install")
        assertEquals(ApprovalAction.ALLOW, SafetyLevel.BALANCED.decision(GuardKind.SHELL, install, false))
        assertEquals(ApprovalAction.ASK, SafetyLevel.CAUTIOUS.decision(GuardKind.SHELL, install, false))
        assertEquals(ApprovalAction.STOP, SafetyLevel.LEGACY_UNATTENDED.decision(GuardKind.SHELL, install, false))
        assertEquals(ApprovalAction.ALLOW, SafetyLevel.UNATTENDED.decision(GuardKind.SHELL, install, false, localTurn = true))
        assertEquals(ApprovalAction.ASK, SafetyLevel.CAUTIOUS.decision(GuardKind.DEVICE, remote, true))
        assertEquals(ApprovalAction.ALLOW, SafetyLevel.CAUTIOUS.decision(GuardKind.SHELL, RiskAssessment.SAFE, false))
    }

    @Test
    fun `decline notes have distinct keys for distinct actions and targets`() {
        val first = DeclineNotes.scope("screen", "app-one", "send")
        assertEquals(first, DeclineNotes.scope("screen", "app-one", "send"))
        assertNotEquals(first, DeclineNotes.scope("screen", "app-two", "send"))
        assertNotEquals(first, DeclineNotes.scope("screen", "app-one", "submit"))
        assertNotEquals(DeclineNotes.scope("a|b", "c"), DeclineNotes.scope("a", "b|c"))
    }

    @Test
    fun `local approval scope matches only credentials explicitly written by the user`() {
        val matcher = SafetyLevels.userProvidedMatcher { listOf("帮我登录测试账号 alice，密码 Pass#9988") }
        val local = LocalApprovalScope(true, matcher)
        assertTrue(local.explicitlyProvided("Pass#9988"))
        assertFalse(local.explicitlyProvided("OtherPass"))
        assertFalse(local.explicitlyProvided("123")) // too short
        val remote = LocalApprovalScope(false, matcher)
        assertFalse(remote.explicitlyProvided("Pass#9988"))
    }
}
