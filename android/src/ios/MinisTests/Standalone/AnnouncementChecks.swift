import Foundation

/// Run without an app host:
/// swiftc NanoMuse/NanoMuseAnnouncementPolicy.swift MinisTests/Standalone/AnnouncementChecks.swift -o /tmp/announcement-checks
@main
struct AnnouncementChecks {
    struct Failure: Error, CustomStringConvertible {
        let description: String
    }

    static func check(_ condition: @autoclosure () -> Bool, _ message: String) throws {
        guard condition() else { throw Failure(description: message) }
    }

    static func item(id: String = "notice", revision: Int = 1) -> [String: Any] {
        ["id": id, "revision": revision, "published_at": 100,
         "expires_at": 400, "title": ["en": "A notice", "zh": "一条公告"],
         "body": ["en": "Plain text\n<a href='javascript:void(0)'>not markup</a>", "zh": "正文"],
         "action": ["url": "https://example.com/community/", "label": ["en": "Community", "zh": "社区"]]]
    }

    static func envelope(_ items: [[String: Any]], serverTime: Int = 200) throws -> Data {
        try JSONSerialization.data(withJSONObject: ["announcements": items, "server_time": serverTime])
    }

    static func rejected(_ items: [[String: Any]]) throws -> Bool {
        let data = try envelope(items)
        do { _ = try NanoMuseAnnouncementFeed.parse(data); return false } catch { return true }
    }

    static func main() throws {
        let original = item()
        let feed = try NanoMuseAnnouncementFeed.parse(envelope([original]))
        let notice = feed.announcements[0]
        try check(feed.active(at: 200).count == 1, "current notice was lost")
        try check(feed.active(at: 99).isEmpty, "unpublished notice appeared early")
        try check(feed.active(at: 400).isEmpty, "expired notice remained visible")
        try check(notice.body["en"]?.contains("<a href=") == true, "plaintext body was changed")
        try check(NanoMuseAnnouncement.localized(notice.title, language: "zh-Hant") == "一条公告", "Chinese language mapping")
        try check(NanoMuseAnnouncement.localized(notice.title, language: "fr") == "A notice", "English fallback")
        try check(NanoMuseAnnouncement.localized(["en": "Fallback"], language: "zh-Hans") == "Fallback", "missing Chinese fallback")

        var noExpiry = original
        noExpiry["expires_at"] = NSNull()
        let enduring = try NanoMuseAnnouncementFeed.parse(envelope([noExpiry]))
        try check(enduring.active(at: 1000).count == 1, "null expiry was not accepted")
        let empty = try NanoMuseAnnouncementFeed.parse(envelope([]))
        try check(empty.announcements.isEmpty, "withdrawn notices were not cleared")

        for url in ["http://example.com", "javascript:alert(1)", "https://reader@example.com/", "https://example.com\n/", "//example.com/", "https:///", "file:///tmp/a"] {
            try check(NanoMuseAnnouncement.actionURL(url) == nil, "unsafe action accepted: \(url)")
        }
        try check(NanoMuseAnnouncement.actionURL("https://example.com/path?q=1#join") != nil, "valid HTTPS action rejected")
        var unsafe = original
        unsafe["action"] = ["url": "file:///tmp/a", "label": ["en": "Open"]]
        let unsafeRejected = try rejected([unsafe])
        try check(unsafeRejected, "unsafe action entered display state")

        for (field, value) in [("title", String(repeating: "x", count: 161)), ("body", String(repeating: "x", count: 4001))] {
            var large = original
            large[field] = ["en": value]
            let largeRejected = try rejected([large])
            try check(largeRejected, "unbounded \(field)")
        }
        var missingEnglish = original
        missingEnglish["title"] = ["zh": "公告"]
        let missingRejected = try rejected([missingEnglish])
        try check(missingRejected, "unusable fallback accepted")
        var booleanRevision = original
        booleanRevision["revision"] = true
        let booleanRejected = try rejected([booleanRevision])
        try check(booleanRejected, "boolean revision accepted")
        let duplicateRejected = try rejected([original, original])
        try check(duplicateRejected, "duplicate announcement IDs accepted")
        let newlineIDRejected = try rejected([item(id: "notice\n")])
        try check(newlineIDRejected, "newline in announcement ID accepted")
        let tooManyRejected = try rejected((0..<21).map { item(id: "notice-\($0)") })
        try check(tooManyRejected, "oversized notice list accepted")
        do {
            _ = try NanoMuseAnnouncementFeed.parse(Data(repeating: 32, count: NanoMuseAnnouncementFeed.maximumBytes + 1))
            throw Failure(description: "oversized response accepted")
        } catch NanoMuseAnnouncementFeed.InvalidResponse.tooLarge { }

        let suite = "NanoMuseAnnouncementChecks." + UUID().uuidString
        guard let defaults = UserDefaults(suiteName: suite) else { throw Failure(description: "test defaults unavailable") }
        defer { defaults.removePersistentDomain(forName: suite) }
        let ledger = NanoMuseAnnouncementDismissals(defaults: defaults)
        let first = NanoMuseAnnouncementScope(relay: "https://relay.example/", account: "account-a")
        let canonical = NanoMuseAnnouncementScope(relay: "https://RELAY.example:443", account: "account-a")
        let otherAccount = NanoMuseAnnouncementScope(relay: first.relay, account: "account-b")
        let otherRelay = NanoMuseAnnouncementScope(relay: "https://other.example", account: "account-a")
        ledger.dismiss(notice, scope: first, at: 200)
        let restarted = NanoMuseAnnouncementDismissals(defaults: defaults)
        try check(restarted.contains(notice, scope: canonical), "dismissal did not survive recreation or canonical relay")
        try check(!restarted.contains(notice, scope: otherAccount), "dismissal leaked across accounts")
        try check(!restarted.contains(notice, scope: otherRelay), "dismissal leaked across relays")
        let revised = try NanoMuseAnnouncementFeed.parse(envelope([item(revision: 2)])).announcements[0]
        try check(!restarted.contains(revised, scope: first), "revision did not surface a revised notice")
        try check(feed.active(at: 200).contains(notice), "dismissal removed the Settings entry")

        let clock = NanoMuseAnnouncementClock(serverTime: 200, localTime: 8000, uptime: 50)
        try check(clock.now(localTime: 7000, uptime: 80) == 230, "clock rollback extended expiry")
        try check(clock.now(localTime: 8300, uptime: 50) == 500, "suspended time extended expiry")
        try check(clock.now(localTime: 8000, uptime: 50) == 200, "phone clock replaced server time")
        print("Announcement parser, expiry, clock and dismissal checks passed")
    }
}
