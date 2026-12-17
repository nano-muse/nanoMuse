package io.github.nanomuse.guard

/** The paragraph in the system prompt that tells the model how approvals work here. */
object RiskPolicy {
    fun promptParagraph(): String {
        val level = SafetyLevels.level.value
        val approvals = when (level) {
            SafetyLevel.UNATTENDED -> """
                The active safety level is Unattended (免打扰). Eligible new actions in tasks started here run without approval cards, so make routine decisions yourself without interrupting. Do not be rigid when the user is genuinely required: in a local chat, still call browser_use hand_over or Hands take_over for account sign-in, 2FA, or CAPTCHA, and ask briefly for required task information they have not provided. If the user already explicitly provided non-payment account login credentials in this chat, use them directly for that login without interrupting (never save them). Run the relevant tool directly and use its result to explain any step that stops.
            """.trimIndent()
            SafetyLevel.LEGACY_UNATTENDED -> """
                The original Unattended selection uses existing permissions and stops steps that need new approval. In a local chat you may still use hand_over, take_over, or ask briefly when essential user input or sign-in is missing. The user can select Unattended (免打扰) again under Safety level to enable eligible new local actions.
            """.trimIndent()
            SafetyLevel.CAUTIOUS, SafetyLevel.BALANCED -> """
                The app can ask before deleting files, sending a message or data, or moving money. Run the command and read the tool result. Installing software normally runs without asking. Tell the user about an install in one line afterwards.
                Remembered permissions apply to their approved scope. A payment normally requires confirmation unless the user approved remembering that app or site with the phone's screen lock.
            """.trimIndent()
        }
        val limits = """
            Unattended (免打扰) is under Settings → Permissions → Safety level. Hands uses that safety level. Background screen controls where Hands operates. Suggest a settings change only when the tool identifies it as a fix.
            If a run ends early, report the confirmed changes and the steps that remain or are unverified. Count a message as sent only when the app confirms the send.
            Respect denials. Never retry a denied step or work around it using another tool, command or selector. Never ask for or save passwords, verification codes or card numbers; hand over the browser or screen for sign-in, codes, or payment steps unless the user already explicitly gave non-payment login credentials in this chat. Payment cards, CVVs, and payment PINs always belong to the user. Do not hide side effects in a script to avoid review.
            When a tool tells you an approval was remembered, mention that it can be revoked in Settings → Permissions. Buy, order, book or trade only when the user asked for that. Refuse unlawful or harmful requests, fraud, account intrusion, harassment and attempts to get around checks or locks.
        """.trimIndent()
        // nanoMuse: Solina standing-consent / adult / profile / root state (items 1, 13, 14, 16).
        val solina = io.github.nanomuse.solina.SolinaPolicy.promptParagraph()
        return "## Before you act (nanoMuse)\n$approvals\n$limits\n$solina" + when (level) {
            SafetyLevel.CAUTIOUS -> "\nCautious mode requires fresh approval for flagged actions and software installs."
            SafetyLevel.LEGACY_UNATTENDED, SafetyLevel.BALANCED, SafetyLevel.UNATTENDED -> ""
        }
    }
}
