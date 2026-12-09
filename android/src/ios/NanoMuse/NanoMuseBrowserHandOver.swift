//
//  NanoMuseBrowserHandOver.swift
//  nanoMuse
//
//  Browser `hand_over`: when a page needs the user themselves (account sign-in,
//  a verification code, CAPTCHA, or a payment confirmation), the in-app browser
//  sheet opens on the agent's live tab and waits until the user finishes.
//  Allowed even in Unattended mode during a direct local chat.
//

import Foundation
import SwiftUI

@MainActor
final class NanoMuseBrowserHandOver: ObservableObject {
    static let shared = NanoMuseBrowserHandOver()

    /// Wait up to 15 minutes for the user to finish signing in or verifying.
    nonisolated static let timeoutNanoseconds: UInt64 = 15 * 60 * 1_000_000_000

    struct Pending: Equatable {
        let sessionKey: String
        let reason: String
        let url: String
    }

    @Published private(set) var pending: Pending?

    private var continuation: CheckedContinuation<Bool, Never>?
    private var timeoutTask: Task<Void, Never>?

    private init() {}

    func wait(sessionKey: String, reason: String, url: String) async -> Bool {
        resolve(completed: false)
        let entry = Pending(sessionKey: sessionKey, reason: reason, url: url)
        pending = entry

        let timeout = Task { @MainActor [weak self] in
            try? await Task.sleep(nanoseconds: Self.timeoutNanoseconds)
            guard !Task.isCancelled else { return }
            self?.resolve(completed: false)
        }
        timeoutTask = timeout

        return await withCheckedContinuation { cont in
            self.continuation = cont
        }
    }

    func finish() {
        resolve(completed: true)
    }

    func cancel(sessionKey: String) {
        guard pending?.sessionKey == sessionKey else { return }
        resolve(completed: false)
    }

    private func resolve(completed: Bool) {
        timeoutTask?.cancel()
        timeoutTask = nil
        pending = nil
        if let cont = continuation {
            continuation = nil
            cont.resume(returning: completed)
        }
    }
}

struct NanoMuseBrowserHandOverBanner: View {
    @ObservedObject private var handOver = NanoMuseBrowserHandOver.shared
    var onDone: (() -> Void)?

    var body: some View {
        if let item = handOver.pending {
            HStack(spacing: 10) {
                Image(systemName: "hand.raised.fill")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(.white)
                Text(item.reason.isEmpty ? AppLocalized("Your turn in the browser") : item.reason)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(.white)
                    .lineLimit(2)
                Spacer(minLength: 8)
                Button {
                    handOver.finish()
                    onDone?()
                } label: {
                    Text(AppLocalized("Done"))
                        .font(.system(size: 13, weight: .semibold))
                        .padding(.horizontal, 12)
                        .padding(.vertical, 5)
                        .background(Capsule().fill(Color.white.opacity(0.22)))
                        .foregroundStyle(.white)
                }
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 9)
            .background(Color.accentColor)
        }
    }
}

@MainActor
extension AIChatViewModel {
    func nmBrowserHandOver(input: BrowserActionInput) async -> BrowserActionResult {
        let rawReason = (input.reason ?? input.text ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let what = rawReason.isEmpty ? "what the page asked of them" : rawReason
        if NanoMuseSafetyLevel.current == .unattended && directLocalAgentTurn == nil {
            return .error(
                "This background or remote run needs the user to complete a manual step in the browser (\(what)). " +
                "Stop here and tell the user what to sign in to or finish when they return."
            )
        }
        let targetURL = input.url?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if browserTabPool.tabs.isEmpty {
            browserTabPool.ensureTabForUI()
        }
        if !targetURL.isEmpty,
           browserTabPool.activeManager?.currentURL != targetURL {
            browserTabPool.activeManager?.loadURL(targetURL)
        }
        let activeURL = targetURL.isEmpty ? (browserTabPool.activeManager?.currentURL ?? "") : targetURL
        NanoMuseChatAction.post(.browser, session: nmSessionKey)
        let done = await NanoMuseBrowserHandOver.shared.wait(sessionKey: nmSessionKey, reason: rawReason, url: activeURL)
        if done {
            let screenshotInput = BrowserActionInput(
                action: .screenshot, url: nil, selector: nil, text: nil,
                coordinateX: nil, coordinateY: nil, direction: nil, amount: nil,
                script: nil, userAgent: nil, maxDepth: nil, tabId: nil
            )
            let fresh = try? await browserTabPool.execute(action: screenshotInput)
            return BrowserActionResult(
                text: "The person finished the hand-over (\(what)) and gave the browser back. Continue from the page as it is now; do not ask for credentials.",
                success: true,
                base64Image: fresh?.base64Image,
                imageFilePath: fresh?.imageFilePath,
                pageURL: fresh?.pageURL ?? browserTabPool.activeManager?.currentURL
            )
        }
        return BrowserActionResult(
            text: "The person has not finished the hand-over (\(what)) yet. Stop here and tell them in one line that you will go on once they are done; do not ask for credentials and do not retry the page.",
            success: true,
            pageURL: browserTabPool.activeManager?.currentURL
        )
    }
}
