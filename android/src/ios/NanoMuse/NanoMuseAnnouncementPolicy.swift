import Foundation

/// Public service notices are plain text, separate from conversations and agent context.
struct NanoMuseAnnouncement: Decodable, Equatable, Identifiable, Sendable {
    let id: String
    let revision: Int
    let publishedAt: TimeInterval
    let expiresAt: TimeInterval?
    let title: [String: String]
    let body: [String: String]
    let action: Action?

    struct Action: Decodable, Equatable, Sendable {
        let url: String
        let label: [String: String]
    }

    enum CodingKeys: String, CodingKey {
        case id, revision, title, body, action
        case publishedAt = "published_at", expiresAt = "expires_at"
    }

    func isActive(at time: TimeInterval) -> Bool {
        publishedAt <= time && (expiresAt.map { time < $0 } ?? true)
    }

    static func localized(_ values: [String: String], language: String) -> String {
        if language.lowercased().hasPrefix("zh"), let zh = values["zh"], !zh.isEmpty { return zh }
        return values["en"] ?? ""
    }

    static func actionURL(_ raw: String) -> URL? {
        guard raw.count <= 2048, !raw.contains("\\"),
              raw.rangeOfCharacter(from: .whitespacesAndNewlines.union(.controlCharacters)) == nil,
              let parts = URLComponents(string: raw),
              parts.scheme?.lowercased() == "https",
              let host = parts.host, !host.isEmpty,
              parts.user == nil, parts.password == nil else { return nil }
        return parts.url
    }

    fileprivate func validate() throws {
        guard id.range(of: "\\A[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}\\z", options: .regularExpression) != nil,
              revision > 0, revision <= Int32.max,
              publishedAt.isFinite, publishedAt >= 0, publishedAt < 253_402_300_800,
              expiresAt.map({ $0.isFinite && $0 > publishedAt && $0 < 253_402_300_800 }) ?? true,
              Self.validText(title, limit: 160), Self.validText(body, limit: 4000) else {
            throw NanoMuseAnnouncementFeed.InvalidResponse.invalidFields
        }
        if let action {
            guard Self.actionURL(action.url) != nil, Self.validText(action.label, limit: 80) else {
                throw NanoMuseAnnouncementFeed.InvalidResponse.invalidFields
            }
        }
    }

    private static func validText(_ values: [String: String], limit: Int) -> Bool {
        guard let en = values["en"], !en.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return false }
        return values.count <= 2 && values.allSatisfy { key, value in
            ["en", "zh"].contains(key) && !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                && value.unicodeScalars.count <= limit
                && !value.unicodeScalars.contains { $0.value < 32 && $0.value != 9 && $0.value != 10 }
        }
    }
}

struct NanoMuseAnnouncementFeed: Decodable, Equatable, Sendable {
    static let maximumBytes = 1_048_576
    let announcements: [NanoMuseAnnouncement]
    let serverTime: TimeInterval

    enum CodingKeys: String, CodingKey {
        case announcements
        case serverTime = "server_time"
    }

    enum InvalidResponse: Error {
        case tooLarge, invalidFields, httpStatus
    }

    static func parse(_ data: Data) throws -> Self {
        guard data.count <= maximumBytes else { throw InvalidResponse.tooLarge }
        let feed = try JSONDecoder().decode(Self.self, from: data)
        guard feed.announcements.count <= 20,
              Set(feed.announcements.map(\.id)).count == feed.announcements.count,
              feed.serverTime.isFinite, feed.serverTime >= 0, feed.serverTime < 253_402_300_800 else {
            throw InvalidResponse.invalidFields
        }
        for item in feed.announcements { try item.validate() }
        return feed
    }

    func active(at time: TimeInterval) -> [NanoMuseAnnouncement] {
        announcements.filter { $0.isActive(at: time) }.sorted {
            $0.publishedAt == $1.publishedAt ? $0.id < $1.id : $0.publishedAt > $1.publishedAt
        }
    }
}

struct NanoMuseAnnouncementScope: Equatable, Sendable {
    let relay: String
    let account: String

    init(relay: String, account: String) {
        var normalized = relay.trimmingCharacters(in: .whitespacesAndNewlines)
        while normalized.hasSuffix("/") { normalized.removeLast() }
        if var parts = URLComponents(string: normalized) {
            parts.scheme = parts.scheme?.lowercased()
            parts.host = parts.host?.lowercased()
            if parts.scheme == "https", parts.port == 443 { parts.port = nil }
            normalized = parts.string ?? normalized
        }
        self.relay = normalized
        self.account = account
    }

    func dismissalKey(for item: NanoMuseAnnouncement) -> String {
        // Length prefixes prevent separators in a relay URL or legacy account ID colliding.
        [relay, account, item.id, String(item.revision)].map { "\($0.utf8.count):\($0)" }.joined()
    }
}

/// Server time avoids a mis-set phone clock. Wall time includes suspended time, while
/// monotonic time keeps a backward clock adjustment from extending an announcement.
struct NanoMuseAnnouncementClock: Sendable {
    let serverTime: TimeInterval
    let localTime: TimeInterval
    let uptime: TimeInterval

    func now(localTime: TimeInterval, uptime: TimeInterval) -> TimeInterval {
        serverTime + max(0, max(localTime - self.localTime, uptime - self.uptime))
    }
}

/// Kept local to this installation; closing a banner does not remove its Settings entry.
final class NanoMuseAnnouncementDismissals {
    private let defaults: UserDefaults
    private let key = "nanomuse.announcements.dismissed"

    init(defaults: UserDefaults) { self.defaults = defaults }

    func contains(_ item: NanoMuseAnnouncement, scope: NanoMuseAnnouncementScope) -> Bool {
        defaults.dictionary(forKey: key)?[scope.dismissalKey(for: item)] != nil
    }

    func dismiss(_ item: NanoMuseAnnouncement, scope: NanoMuseAnnouncementScope, at time: TimeInterval) {
        var values = defaults.dictionary(forKey: key) as? [String: Double] ?? [:]
        values[scope.dismissalKey(for: item)] = time
        if values.count > 2000 {
            values = Dictionary(uniqueKeysWithValues: values.sorted { $0.value > $1.value }
                .prefix(2000).map { ($0.key, $0.value) })
        }
        defaults.set(values, forKey: key)
    }
}
