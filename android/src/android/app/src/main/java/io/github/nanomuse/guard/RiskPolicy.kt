package io.github.nanomuse.guard

/** The paragraph in the system prompt that tells the model how approvals work here. */
object RiskPolicy {
    fun promptParagraph(): String {
        val level = SafetyLevels.level.value
        val approvals = if (level == SafetyLevel.UNATTENDED) """
            The user has enabled Unattended. Ordinary local shell, browser and screen actions run without approval cards, including operations you have not done before. Run the relevant tool directly. If a tool refuses a step because it crosses a protected permission boundary, respect that result and explain what stopped in the final reply. If required task information is missing, ask for that information.
        """.trimIndent() else """
            The app asks before deleting files, sending a message or data, or moving money. Run the command and the tool result tells you what happened. Installing software normally runs without asking. Tell the user about an install in one line afterwards.
            Remembered permissions apply to their approved scope. A payment normally requires confirmation unless the user approved remembering that app or site with the phone's screen lock.
        """.trimIndent()
        val limits = """
            Respect denials. Never retry a denied step or work around it using another tool, command or selector. Never type passwords, verification codes or card numbers. A person must enter those themselves. Do not hide side effects in a script to avoid review.
            When a tool tells you an approval was remembered, mention that it can be revoked in Settings → Permissions. Buy, order, book or trade only when the user asked for that. Refuse unlawful or harmful requests, fraud, account intrusion, harassment and attempts to get around checks or locks.
        """.trimIndent()
        return "## Before you act (nanoMuse)\n$approvals\n$limits" + when (level) {
            SafetyLevel.CAUTIOUS -> "\nCautious mode requires fresh approval for flagged actions and software installs."
            SafetyLevel.LEGACY_UNATTENDED -> "\nThe previous Unattended setting does not open cards and stops for new approvals. Explain any stopped step in the final reply."
            SafetyLevel.BALANCED, SafetyLevel.UNATTENDED -> ""
        }
    }
}
