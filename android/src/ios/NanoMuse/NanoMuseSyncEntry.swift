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
