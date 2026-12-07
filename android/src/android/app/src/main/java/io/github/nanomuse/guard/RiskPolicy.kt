package io.github.nanomuse.guard

/** The paragraph in the system prompt that tells the model how approvals work here. */
object RiskPolicy {
    fun promptParagraph(): String {
        val level = SafetyLevels.level.value
        val approvals = when (level) {
            SafetyLevel.UNATTENDED -> """
                The active safety level is Unattended (免打扰). Eligible new actions in tasks started here run without approval cards. Run the relevant tool directly and use its result to explain any step that stops. Ask for required task information when it is missing.
            """.trimIndent()
            SafetyLevel.LEGACY_UNATTENDED -> """
                The original Unattended selection uses existing permissions and stops steps that need new approval. The user can select Unattended (免打扰) again under Safety level to enable eligible new local actions.
            """.trimIndent()
            SafetyLevel.CAUTIOUS, SafetyLevel.BALANCED -> """
                The app can ask before deleting files, sending a message or data, or moving money. Run the command and read the tool result. Installing software normally runs without asking. Tell the user about an install in one line afterwards.
                Remembered permissions apply to their approved scope. A payment normally requires confirmation unless the user approved remembering that app or site with the phone's screen lock.
            """.trimIndent()
        }
        val limits = """
            Unattended (免打扰) is under Settings → Permissions → Safety level. Hands uses that safety level. Background screen controls where Hands operates. Suggest a settings change only when the tool identifies it as a fix.
            If a run ends early, report the confirmed changes and the steps that remain or are unverified. Count a message as sent only when the app confirms the send.
            Respect denials. Never retry a denied step or work around it using another tool, command or selector. Never type passwords, verification codes or card numbers. A person must enter those themselves. Do not hide side effects in a script to avoid review.
            When a tool tells you an approval was remembered, mention that it can be revoked in Settings → Permissions. Buy, order, book or trade only when the user asked for that. Refuse unlawful or harmful requests, fraud, account intrusion, harassment and attempts to get around checks or locks.
        """.trimIndent()
        return "## Before you act (nanoMuse)\n$approvals\n$limits" + when (level) {
            SafetyLevel.CAUTIOUS -> "\nCautious mode requires fresh approval for flagged actions and software installs."
            SafetyLevel.LEGACY_UNATTENDED, SafetyLevel.BALANCED, SafetyLevel.UNATTENDED -> ""
        }
    }
}
