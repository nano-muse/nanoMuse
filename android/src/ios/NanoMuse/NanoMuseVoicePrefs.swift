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
    static let showVoiceInputKey = "nanomuse.voice.showInputButton"
    static let defaultShowVoiceInput = false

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

    static var showVoiceInputButton: Bool {
        get { storedShowVoiceInput(in: .standard) }
        set {
            UserDefaults.standard.set(newValue, forKey: showVoiceInputKey)
        }
    }

    static func storedShowVoiceInput(in defaults: UserDefaults) -> Bool {
        guard defaults.object(forKey: showVoiceInputKey) != nil else {
            return defaultShowVoiceInput
        }
        return defaults.bool(forKey: showVoiceInputKey)
    }

    /// Built-in online voice recognition is off by default so keyboard dictation is preferred.
    /// Keep the toggle available while already inside voice mode so turning it off cannot trap the user.
    static func shouldShowComposerMic(showButton: Bool, isVoiceActive: Bool) -> Bool {
        showButton || isVoiceActive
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
