package io.github.nanomuse.guard

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Test

class SafetyLevelsTest {
    private val remote = RiskAssessment(RiskClass.REMOTE, "device action", "device:fixture")
    private val screen = RiskAssessment(RiskClass.OUTBOUND, "send action", "app:fixture")

    @Test
    fun `balanced is the fallback for missing and unknown settings`() {
        assertEquals(SafetyLevel.BALANCED, SafetyLevel.fromStored(null))
        assertEquals(SafetyLevel.BALANCED, SafetyLevel.fromStored("unknown"))
        assertEquals(SafetyLevel.UNATTENDED, SafetyLevel.fromStored("UNATTENDED"))
        assertEquals(ApprovalAction.ASK, SafetyLevel.BALANCED.decision(screen, false))
        assertEquals(ApprovalAction.GRANTED, SafetyLevel.BALANCED.decision(screen, true))
    }

    @Test
    fun `unattended uses a scoped GUI grant and stops for a new approval`() {
        assertEquals(ApprovalAction.ALLOW, SafetyLevel.UNATTENDED.decision(RiskAssessment.SAFE, false))
        assertEquals(ApprovalAction.STOP, SafetyLevel.UNATTENDED.decision(screen, false))
        assertEquals(ApprovalAction.GRANTED, SafetyLevel.UNATTENDED.decision(screen, true))
        assertEquals(ApprovalAction.STOP, SafetyLevel.UNATTENDED.decision(screen.copy(target = null), true))
        assertEquals(ApprovalAction.STOP, SafetyLevel.UNATTENDED.decision(remote, false))
    }

    @Test
    fun `unattended does not honor grants for warnings or money`() {
        assertEquals(ApprovalAction.STOP, SafetyLevel.UNATTENDED.decision(screen.copy(warnings = listOf("warning")), true))
        assertEquals(ApprovalAction.STOP, SafetyLevel.UNATTENDED.decision(screen.copy(riskClass = RiskClass.MONEY), true))
        assertEquals(ApprovalAction.STOP, SafetyLevel.UNATTENDED.decision(screen.copy(rememberable = false), true))
    }

    @Test
    fun `cautious asks for software installs and risk while leaving safe actions alone`() {
        val install = RiskAssessment(RiskClass.INSTALL, "package install")
        assertEquals(ApprovalAction.ALLOW, SafetyLevel.BALANCED.decision(install, false))
        assertEquals(ApprovalAction.ASK, SafetyLevel.CAUTIOUS.decision(install, false))
        assertEquals(ApprovalAction.STOP, SafetyLevel.UNATTENDED.decision(install, false))
        assertEquals(ApprovalAction.ASK, SafetyLevel.CAUTIOUS.decision(remote, true))
        assertEquals(ApprovalAction.ALLOW, SafetyLevel.CAUTIOUS.decision(RiskAssessment.SAFE, false))
    }

    @Test
    fun `decline notes have distinct keys for distinct actions and targets`() {
        val first = DeclineNotes.scope("screen", "app-one", "send")
        assertEquals(first, DeclineNotes.scope("screen", "app-one", "send"))
        assertNotEquals(first, DeclineNotes.scope("screen", "app-two", "send"))
        assertNotEquals(first, DeclineNotes.scope("screen", "app-one", "submit"))
        assertNotEquals(DeclineNotes.scope("a|b", "c"), DeclineNotes.scope("a", "b|c"))
    }
}
