//
//  SendToNanoMuseIntent.swift
//  nanoMuse
//
//  Streamlined iOS Shortcuts / Action Button / Back Tap intent that accepts optional text
//  and/or an image (e.g. a screenshot from Shortcuts) and sends it straight to nanoMuse.
//

import AppIntents
import Foundation
import UniformTypeIdentifiers

@available(iOS 17.0, *)
struct SendToNanoMuseIntent: AppIntent {
    static var title: LocalizedStringResource = "Send to nanoMuse"
    static var description = IntentDescription(
        "Send text, a screenshot, or an image to nanoMuse from Shortcuts, Action Button, or Back Tap."
    )
    static var openAppWhenRun = false

    @Parameter(
        title: "Text",
        description: "Prompt or note to send. Optional if an image is attached.",
        inputConnectionBehavior: .connectToPreviousIntentResult
    )
    var text: String?

    @Parameter(
        title: "Image",
        description: "Optional image or screenshot to attach (for example, the output of Take Screenshot).",
        supportedTypeIdentifiers: ["public.image"]
    )
    var image: IntentFile?

    @Parameter(
        title: "Session",
        description: "Existing conversation to continue. Leave empty to start a new conversation."
    )
    var session: SessionEntity?

    @Parameter(
        title: "Wait for Result",
        description: "Wait until nanoMuse finishes replying and return the response text to Shortcuts.",
        default: false
    )
    var waitForResult: Bool

    static var parameterSummary: some ParameterSummary {
        Summary("Send \(\.$text) to nanoMuse") {
            \.$image
            \.$session
            \.$waitForResult
        }
    }

    @MainActor
    func perform() async throws -> some IntentResult & ReturnsValue<String> & ProvidesDialog {
        let trimmedText = (text ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmedText.isEmpty || image != nil else {
            let msg = AppLocalized("Provide text or an image to send to nanoMuse.")
            return .result(value: "", dialog: IntentDialog(stringLiteral: msg))
        }

        BackgroundKeepAliveManager.shared.setup()
        let placeholderSid: String? = (session == nil) ? "intent-send-\(UUID().uuidString)" : nil
        let initialSid = session?.id ?? placeholderSid ?? ""
        var eagerArmed = false
        if !initialSid.isEmpty {
            let armed = BackgroundKeepAliveManager.shared.armEagerlyForShortcut(
                sessionId: initialSid,
                caller: "SendToNanoMuseIntent"
            )
            eagerArmed = armed.armed
        }
        defer {
            if let placeholder = placeholderSid, eagerArmed {
                SessionActivityTracker.shared.setInactive(placeholder, source: "SendToNanoMuseIntent.defer")
            }
        }

        let vm: AIChatViewModel
        let isNewSession: Bool
        if let session {
            let (cached, _) = ViewModelCache.shared.getOrCreate(for: session.id)
            vm = cached
            await vm.loadSession()
            isNewSession = false
        } else {
            vm = ViewModelCache.shared.createDraft()
            isNewSession = true
        }

        if isNewSession {
            vm.sessionSource = "shortcut"
            _ = await vm.ensureSessionReturningId()
            if let placeholder = placeholderSid, let realSid = vm.sessionId {
                _ = BackgroundKeepAliveManager.shared.armEagerlyForShortcut(
                    sessionId: realSid,
                    caller: "SendToNanoMuseIntent.swap"
                )
                SessionActivityTracker.shared.setInactive(placeholder, source: "SendToNanoMuseIntent.swap")
            }
        }

        if let image {
            let rawName = image.filename.trimmingCharacters(in: .whitespacesAndNewlines)
            let ext = image.type?.preferredFilenameExtension ?? "jpg"
            let fileName = rawName.isEmpty ? "shortcut-image-\(UUID().uuidString.prefix(8)).\(ext)" : rawName
            vm.addDataAttachment(data: image.data, fileName: fileName)
        }

        let promptToSend = trimmedText.isEmpty ? AppLocalized("Describe and help with this image.") : trimmedText
        vm.inputText = promptToSend
        vm.send()

        if waitForResult {
            for await processing in vm.$isProcessing.values where !processing {
                break
            }
            let reply = vm.messages
                .last(where: { $0.role == .assistant && !$0.content.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty })?
                .content ?? ""
            let preview = String(reply.prefix(500))
            return .result(value: reply, dialog: IntentDialog(stringLiteral: preview.isEmpty ? AppLocalized("Done.") : preview))
        }

        let sid = vm.sessionId ?? ""
        let startedMsg = AppLocalized("Sent to nanoMuse.")
        return .result(value: sid, dialog: IntentDialog(stringLiteral: startedMsg))
    }
}
