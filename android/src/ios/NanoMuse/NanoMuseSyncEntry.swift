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
