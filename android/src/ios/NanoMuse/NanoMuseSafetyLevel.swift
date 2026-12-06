import CryptoKit
import Foundation

enum NanoMuseSafetyLevel: String, CaseIterable {
    case cautious, balanced, unattended

    static let key = "nanomuse.safety_level"

    static var current: Self {
        UserDefaults.standard.string(forKey: key).flatMap(Self.init(rawValue:)) ?? .balanced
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
        case .unattended: return AppLocalized("Run permitted steps without approval cards. Stop steps that need new permission, including changes in the browser.")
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
