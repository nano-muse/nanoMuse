import CoreFoundation
import Foundation

struct NanoMuseSyncUpload {
    typealias Batch = (parents: Range<Int>, rows: Range<Int>)

    private var pending: [Batch]

    init(_ batches: [Batch]) {
        pending = Array(batches.reversed())
    }

    mutating func next() -> Batch? { pending.popLast() }

    /// Keep the first scalar crossing the relay's byte limit so cut_text still sets truncated.
    static func text(_ value: String) -> String {
        let limit = 16_384
        guard value.utf8.count > limit else { return value }
        var end = value.utf8.index(value.utf8.startIndex, offsetBy: limit + 1)
        while end < value.utf8.endIndex && value.utf8[end] & 0xc0 == 0x80 {
            value.utf8.formIndex(after: &end)
        }
        return String(decoding: value.utf8[..<end], as: UTF8.self)
    }

    /// Halve only a refused request. A mixed request sends the headers before any children.
    mutating func retrySmaller(_ batch: Batch) -> Bool {
        let (parents, rows) = batch
        if !parents.isEmpty && !rows.isEmpty {
            pending.append((parents.upperBound..<parents.upperBound, rows))
            pending.append((parents, rows.lowerBound..<rows.lowerBound))
        } else if rows.count > 1 {
            let m = rows.lowerBound + rows.count / 2
            pending.append((parents, m..<rows.upperBound))
            pending.append((parents, rows.lowerBound..<m))
        } else if parents.count > 1 {
            let m = parents.lowerBound + parents.count / 2
            pending.append((m..<parents.upperBound, rows))
            pending.append((parents.lowerBound..<m, rows))
        } else {
            return false
        }
        return true
    }

    /// A proxy's HTTP 200 page is not a receipt. An idempotent retry can accept zero new rows.
    static func rejections(
        _ reply: [String: Any], parents: ArraySlice<[String: Any]>, rows: ArraySlice<[String: Any]>
    ) -> [[String: Any]]? {
        func count(_ key: String) -> Int? {
            guard let n = reply[key] as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID(),
                  let value = n as? Int, value >= 0 else { return nil }
            return value
        }
        guard let cursor = count("cursor"), let accepted = count("accepted"), cursor >= accepted,
              let rejected = reply["rejected"] as? [[String: Any]],
              accepted <= parents.count + rows.count - rejected.count else { return nil }
        for refusal in rejected {
            guard let reason = refusal["reason"] as? String, !reason.isEmpty else { return nil }
            if let mid = refusal["mid"] as? String {
                guard refusal["cid"] == nil, rows.contains(where: { $0["mid"] as? String == mid }) else { return nil }
            } else {
                guard refusal["mid"] == nil, let cid = refusal["cid"] as? String,
                      parents.contains(where: { $0["cid"] as? String == cid }) else { return nil }
            }
            if reason == "main_exists", (refusal["cid_main"] as? String ?? "").isEmpty { return nil }
        }
        return rejected
    }
}

// A local session's sync receipts belong to the account, even when the
// relay assigns a different conversation ID. Keep the existing disk keys.
struct NanoMuseSyncEntry: Codable {
    var cid: String
    var kind: String
    var fromDevice: String?
    var fromDeviceName: String?
    var pushedTitle: String?
    var pushedUpdatedAt: Int?
    var knownMids: Set<String> = []
    // An isolated 413 is not an acknowledgement. Avoid replaying it on every foreground pull.
    var oversizedMids: Set<String>?

    func needsUpload(_ mid: String) -> Bool {
        !knownMids.contains(mid) && oversizedMids?.contains(mid) != true
    }

    mutating func keepLocal(_ mid: String) {
        if oversizedMids == nil { oversizedMids = [] }
        oversizedMids?.insert(mid)
    }

    mutating func joinMain(_ target: String, localTitle: String, alreadyMapped: Bool = false) {
        if alreadyMapped {
            // The other local session owns the shared main.
            kind = "side"
            pushedTitle = nil
        } else {
            cid = target
            kind = "main"
            // A new message is not a rename of the other device's main chat.
            pushedTitle = localTitle
        }
        pushedUpdatedAt = nil
    }

    /// Only an explicit switch back on requests the entire local history.
    mutating func requestBackfill() {
        knownMids.removeAll()
        oversizedMids = nil
        pushedTitle = nil
        pushedUpdatedAt = nil
    }

    func needsMainTailRepair(remoteMids: [String: String]) -> Bool {
        kind == "main" && !knownMids.contains { remoteMids[$0] != nil }
    }

    func needsHeader(title: String, restoring: Set<String>) -> Bool {
        pushedTitle != title || restoring.contains(cid)
    }

    func titleToSend(_ title: String) -> String? {
        // A missing parent needs an ID, not a copy of its cleared title.
        title.isEmpty || pushedTitle == title ? nil : title
    }

    /// Retry a missing parent once. A rejected parent or a tombstone is
    /// not an invitation to create a conversation.
    static func missingHeaders(
        rejected: [[String: Any]], messages: ArraySlice<[String: Any]>, sent: Set<String>
    ) -> Set<String> {
        let missing = Set(rejected.compactMap { row -> String? in
            guard row["reason"] as? String == "unknown_cid" else { return nil }
            return row["mid"] as? String
        })
        guard !missing.isEmpty else { return [] }
        return Set(messages.compactMap { row -> String? in
            guard row["deleted"] as? Bool != true, let mid = row["mid"] as? String, missing.contains(mid),
                  let cid = row["cid"] as? String, !sent.contains(cid) else { return nil }
            return cid
        })
    }
}

/// A disabled client checks the account switch before moving any conversation data.
/// A request from the previous sign-in or from before a local edit cannot restart it.
struct NanoMuseSyncRecovery {
    private var reading: Int?
    private var changing: Int?

    mutating func beginRead(_ generation: Int) -> Bool {
        guard changing == nil, reading != generation else { return false }
        reading = generation
        return true
    }

    mutating func finishRead(_ generation: Int) -> Bool {
        guard reading == generation else { return false }
        reading = nil
        return true
    }

    mutating func beginChange(_ generation: Int) {
        reading = nil
        changing = generation
    }

    mutating func finishChange(_ generation: Int) {
        if changing == generation { changing = nil }
    }

    static func shouldResume(enabled: Bool, relayEnabled: Bool, unconfirmedOff: Bool) -> Bool {
        !enabled && relayEnabled && !unconfirmedOff
    }

    /// Only fill the gap in the original snapshot. Newer changes belong to the next pull.
    static func fillingHome(_ cid: String, snapshot: [String: Any], home: [String: Any]) -> [String: Any]? {
        guard let cursor = snapshot["cursor"] as? Int,
              let rows = snapshot["messages"] as? [[String: Any]],
              let history = home["messages"] as? [[String: Any]] else { return nil }
        var seen = Set(rows.compactMap { $0["mid"] as? String })
        var extra: [[String: Any]] = []
        for row in history where row["cid"] as? String == cid {
            guard let mid = row["mid"] as? String, let seq = row["seq"] as? Int else { return nil }
            if seq <= cursor, seen.insert(mid).inserted { extra.append(row) }
        }
        var filled = snapshot
        filled["messages"] = extra + rows
        return filled
    }
}
