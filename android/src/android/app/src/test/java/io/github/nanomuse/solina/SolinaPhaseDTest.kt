package io.github.nanomuse.solina

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SolinaPhaseDTest {

    @Test
    fun downloadValidation() {
        assertNull(Downloads.validate(Downloads.Request("https://example.com/a.mp4", "a.mp4")))
        assertTrue(Downloads.validate(Downloads.Request("file:///etc/passwd", "x")) != null)
        assertTrue(Downloads.validate(Downloads.Request("https://e.com/a", "../a")) != null)
    }

    @Test
    fun repoParsingAndFastCommands() {
        assertEquals(
            "Solina-Projects" to "Solina-Agent",
            RepoWork.parseRepo("https://github.com/Solina-Projects/Solina-Agent.git"),
        )
        assertEquals("a" to "b", RepoWork.parseRepo("a/b"))
        assertNull(RepoWork.parseRepo("https://example.com/a/b"))
        assertTrue(RepoWork.shallowCloneCommand("a", "b").contains("--depth 1"))
        assertTrue(RepoWork.inspectCommands("a", "b").all { it.startsWith("gh ") })
        assertEquals(RepoWork.ModelTier.FAST, RepoWork.tierFor("rename a file"))
        assertEquals(RepoWork.ModelTier.STRONG, RepoWork.tierFor("refactor the architecture"))
    }

    @Test
    fun supervisorPlanAndWaves() {
        val plan = Supervisor.plan("1. research the topic\n2. write the code\n3. send the message")
        assertEquals(3, plan.parts.size)
        assertEquals(Supervisor.Role.CODER, plan.parts[1].role)
        assertEquals(Supervisor.Role.MESSENGER, plan.parts[2].role)
        assertEquals(1, plan.waves().size)

        val dependent = Supervisor.Plan(
            listOf(
                Supervisor.Part("a", Supervisor.Role.RESEARCHER, "look"),
                Supervisor.Part("b", Supervisor.Role.CODER, "build", dependsOn = listOf("a")),
            ),
        )
        assertEquals(2, dependent.waves().size)
    }
}
