import CryptoKit
import Foundation

enum NanoMuseSafetyLevel: String, CaseIterable {
    case cautious, balanced, unattended

    static let legacyKey = "nanomuse.safety_level"
    static let key = "nanomuse.safety_level_v2"

    static var current: Self { choice(in: .standard) }

    static func choice(in defaults: UserDefaults) -> Self {
        defaults.string(forKey: key).flatMap(Self.init(rawValue:))
            ?? defaults.string(forKey: legacyKey).flatMap(Self.init(rawValue:))
            ?? .balanced
    }

    static func allowsNewLocalActions(in defaults: UserDefaults) -> Bool {
        defaults.string(forKey: key) == Self.unattended.rawValue
    }

    @MainActor
    static func localActionApproval(sessionId: String?) -> UUID? {
        guard allowsNewLocalActions(in: .standard), let sessionId,
              let vm = ViewModelCache.shared.get(for: sessionId), vm.isProcessing else { return nil }
        return vm.directLocalAgentTurn
    }

    func stopsBrowserAction(_ action: BrowserAction, allowsNewLocalActions: Bool) -> Bool {
        guard self == .unattended else { return false }
        switch action {
        case .click, .type:
            return !allowsNewLocalActions
        case .executeJS, .getCookies, .setCookies:
            return true
        default:
            return false
        }
    }

    static func canApplyUnattendedConfig(_ item: PendingConfigChangeItem) -> Bool {
        // Normal-risk fields outside these sections can change account, network or sync behavior.
        item.risk == .normal && (item.path.hasPrefix("appearance.") || item.path.hasPrefix("chat."))
    }

    static let needsPermission = "Unattended mode stopped this step because it requires permission. Do not retry or work around it. Tell the user what was needed in the final reply."

    var title: String {
        switch self {
        case .cautious: return AppLocalized("Cautious")
        case .balanced: return AppLocalized("Balanced")
        case .unattended: return AppLocalized("Unattended")
        }
    }

    var detail: String {
        switch self {
        case .cautious: return AppLocalized("Ask before accessing personal data or approving a step on another device.")
        case .balanced: return AppLocalized("Use the usual approval rules and saved permissions.")
        case .unattended: return AppLocalized("Run new actions in chats you start here without routine approval. Steps that require protected access or approval on another device stop with a note.")
        }
    }
}

/// Optional reasons typed on this device, keyed by a digest of the original approval scope.
enum NanoMuseDeclineNotes {
    static let maxLength = 240
    private static let key = "nanomuse.approval_decline_notes"

    static func scope(_ parts: String...) -> String {
        let encoded = parts.map { "\($0.utf8.count):\($0)" }.joined(separator: "|")
        return SHA256.hash(data: Data(encoded.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    static func reason(_ scope: String?) -> String? {
        guard let scope else { return nil }
        return notes.first { $0["scope"] == scope }?["reason"]
    }

    @MainActor
    static func remember(_ scope: String?, reason: String?) {
        guard let scope, let reason else { return }
        let text = String(reason.trimmingCharacters(in: .whitespacesAndNewlines).prefix(maxLength))
        guard !text.isEmpty else { return }
        let history = notes.filter { $0["scope"] != scope }
        UserDefaults.standard.set([["scope": scope, "reason": text]] + Array(history.prefix(63)), forKey: key)
    }

    @MainActor
    static func clear() { UserDefaults.standard.removeObject(forKey: key) }

    private static var notes: [[String: String]] {
        UserDefaults.standard.array(forKey: key) as? [[String: String]] ?? []
    }
}
