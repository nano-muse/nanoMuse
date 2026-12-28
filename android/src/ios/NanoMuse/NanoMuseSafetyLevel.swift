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

    /// Each drained or injected batch is a new turn. A mixed queue never inherits the previous approval.
    static func queuedLocalTurn(_ origins: [Bool], sessionSource: String?, remote: Bool) -> UUID? {
        guard !remote, !origins.isEmpty, origins.allSatisfy({ $0 }),
              sessionSource != "shortcut", sessionSource != "hub", sessionSource != "cron" else { return nil }
        return UUID()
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

    // Mirrors Android. Only a Boolean leaves the page.
    static let missingLoginJS = #"""
(() => {
  const blocked = /支付|付款|下单|订单|转账|红包|银行卡|信用卡|交易密码|删除|授权|结算|checkout|payment|pay now|card number|credit card|cvv|cvc|purchase|place order|delete|authorize|permission/i;
  const login = /登录|登陆|账号|验证码|动态码|校验码|密码|登入|驗證碼|密碼|sign[ -]?in|log[ -]?in|username|password|one[- ]time|verification[ -]?code|\botp\b|\b2fa\b/i;
  const page = [document.title, location.pathname, document.body?.innerText?.slice(0, 3000)].join(' ');
  if (blocked.test(page)) return false;
  return Array.from(document.querySelectorAll('input')).some(el => {
    if (el.disabled || el.readOnly || el.value || el.type === 'hidden' || !el.getClientRects().length) return false;
    const style = getComputedStyle(el);
    if (style.visibility !== 'visible' || style.opacity === '0') return false;
    const label = [el.type, el.autocomplete, el.name, el.id, el.placeholder, el.getAttribute('aria-label')].join(' ');
    if (blocked.test(label) || /cc-|new-password/i.test(label)) return false;
    return login.test(label) || (login.test(page) && /^(email|tel)$/.test(el.type));
  });
})()
"""#

    static let needsPermission = "Unattended mode stopped this step. Report confirmed progress and the blocked step without asking a question. Do not ask for permission, hand it over, retry or work around it."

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
        case .unattended: return AppLocalized("No approval cards. Only a local task missing sign-in details or a verification code can ask you to take over. Steps that need permission stop.")
        }
    }

    static func promptParagraph(
        level: Self = current,
        allowsNewLocalActions: Bool = allowsNewLocalActions(in: .standard),
        isDirectLocalTurn: Bool = true
    ) -> String? {
        guard level == .unattended else { return nil }
        let handOver = isDirectLocalTurn
            ? "Only hand_over for a missing login detail or verification code on the active sign-in page. Use explicitly provided non-payment account login credentials only for that sign-in. Never request secrets in chat."
            : "Do not request a hand-over in a background or remote task."
        let scope = allowsNewLocalActions && isDirectLocalTurn ? "Run permitted local actions silently." : "Use existing permissions only."
        return "## Safety level (nanoMuse)\nUnattended (免打扰) is active. \(scope) Never request approval, display permission prompts, ask_user, or turn blocked actions into manual tasks. Stop on unapproved payments, orders and deletion. Report the blocked step without a question. \(handOver)"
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
