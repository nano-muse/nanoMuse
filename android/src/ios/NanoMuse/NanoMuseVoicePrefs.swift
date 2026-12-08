//
//  NanoMuseVoicePrefs.swift
//  nanoMuse
//
//  Read-aloud preferences: default ON so TTS speaks only the final assistant
//  reply after tool calls finish, skipping intermediate progress notes and
//  tool announcements. Users who want step-by-step narration can turn it off
//  in Settings → Appearance.
//

import Foundation

enum NanoMuseVoicePrefs {
    static let finalOnlyKey = "nanomuse.tts.finalOnly"
    static let defaultFinalOnly = true

    /// Read-safe from any actor/thread (UserDefaults is thread-safe).
    static var finalReplyOnly: Bool {
        get {
            guard UserDefaults.standard.object(forKey: finalOnlyKey) != nil else {
                return defaultFinalOnly
            }
            return UserDefaults.standard.bool(forKey: finalOnlyKey)
        }
        set {
            UserDefaults.standard.set(newValue, forKey: finalOnlyKey)
        }
    }
}

@MainActor
extension AIChatViewModel {
    /// Speaks the final assistant reply once a tool-free turn completes under `finalReplyOnly`.
    func nmSpeakFinalReply(_ rawText: String) {
        guard NanoMuseVoicePrefs.finalReplyOnly, speakEnabled else { return }
        let trimmed = rawText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        if !hasClearedTTSForCurrentTurn {
            hasClearedTTSForCurrentTurn = true
            stopSpeechForThisSession()
        }
        _ = feedDynamicTTS(trimmed, force: true)
    }
}
