package io.github.nanomuse.guard

/** The paragraph in the system prompt that tells the model how approvals work here. */
object RiskPolicy {
    fun promptParagraph(): String {
        val level = SafetyLevels.level.value
        val approvals = when (level) {
            SafetyLevel.UNATTENDED, SafetyLevel.LEGACY_UNATTENDED -> """
                Unattended (免打扰) is active. Run permitted routine steps silently. Never request approval, open Settings, ask_user, or turn a blocked action into a manual task. Stop unapproved actions including payments, orders, and deletions and report confirmed progress without a question. Only in a direct local chat, if required sign-in information or a verification code is missing, use browser_use hand_over or Hands take_over on the actual login field. Never ask for secrets in chat. Use explicitly provided non-payment sign-in details only for that sign-in and never store them.
            """.trimIndent()
            SafetyLevel.CAUTIOUS, SafetyLevel.BALANCED -> """
                The app can ask before deleting files, sending a message or data, or moving money. Run the command and read the tool result. Installing software normally runs without asking. Tell the user about an install in one line afterwards.
                Remembered permissions apply to their approved scope. A payment normally requires confirmation unless the user approved remembering that app or site with the phone's screen lock.
            """.trimIndent()
        }
        val limits = """
            Unattended (免打扰) is under Settings → Permissions → Safety level. Hands uses that safety level. Background screen controls where Hands operates. Suggest a settings change only when the tool identifies it as a fix.
            If a run ends early, report the confirmed changes and the steps that remain or are unverified. Count a message as sent only when the app confirms the send.
            Respect denials. Never retry a denied step or work around it using another tool, command or selector. Never ask for or save passwords, verification codes or card numbers; hand over only for missing sign-in details or verification codes in a direct local chat. In other modes, follow the usual confirmation rules for payments. Payment cards, CVVs, and payment PINs always belong to the user. Do not hide side effects in a script to avoid review.
            When a tool tells you an approval was remembered, mention that it can be revoked in Settings → Permissions. Buy, order, book or trade only when the user asked for that. Refuse unlawful or harmful requests, fraud, account intrusion, harassment and attempts to get around checks or locks.
        """.trimIndent()
        return "## Before you act (nanoMuse)\n$approvals\n$limits" + when (level) {
            SafetyLevel.CAUTIOUS -> "\nCautious mode requires fresh approval for flagged actions and software installs."
            SafetyLevel.LEGACY_UNATTENDED, SafetyLevel.BALANCED, SafetyLevel.UNATTENDED -> ""
        }
    }
}
