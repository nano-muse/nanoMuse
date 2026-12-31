import Foundation

@main
enum SyncReceiptsChecks {
    static func checkUploadLimits() throws {
        // Keep an extra complete Unicode scalar so the relay's 16 KiB cutter still sets truncated.
        let full = String(repeating: "界", count: 30_000)
        let exact = String(repeating: "a", count: 16_384)
        precondition(NanoMuseSyncUpload.text(exact) == exact)
        for text in [full, exact + "end", String(exact.dropLast()) + "🐉中文"] {
            let sent = NanoMuseSyncUpload.text(text)
            precondition((16_385...16_388).contains(sent.utf8.count))
            precondition(text.utf8.starts(with: sent.utf8))
        }
        let rows = (0..<200).map { ["mid": "msg-\($0)", "text": NanoMuseSyncUpload.text(full)] }
        let data = try JSONSerialization.data(withJSONObject: ["messages": rows])
        precondition(data.count < 16 * 1024 * 1024)

        // The relay refuses mixed requests, multi-row requests, and one individual message.
        // Even after splitting a nonzero range, all parents must arrive before their children.
        var queue = NanoMuseSyncUpload([(2..<5, 7..<12), (5..<5, 12..<14)])
        var accepted: [Int] = []
        var attempts = 0
        var entry = NanoMuseSyncEntry(cid: "main", kind: "main")
        while let batch = queue.next() {
            attempts += 1
            precondition(attempts <= 20)
            if batch.parents.count + batch.rows.count > 1 || batch.rows.contains(9) {
                if !queue.retrySmaller(batch) {
                    precondition(batch.rows == 9..<10)
                    entry.keepLocal("msg-9")
                }
            } else {
                accepted += batch.parents
                accepted += batch.rows
            }
        }
        precondition(accepted == [2, 3, 4, 7, 8, 10, 11, 12, 13])
        precondition(!queue.retrySmaller((2..<3, 0..<0)))
        let saved = try JSONEncoder().encode(entry)
        var restored = try JSONDecoder().decode(NanoMuseSyncEntry.self, from: saved)
        precondition(!restored.knownMids.contains("msg-9") && !restored.needsUpload("msg-9"))
        precondition(restored.needsUpload("msg-10"))
        restored.requestBackfill()
        precondition(restored.needsUpload("msg-9"))
    }

    static func checkUploadReceipts() throws {
        let parents: [[String: Any]] = [["cid": "main"]]
        let messages: [[String: Any]] = [["mid": "else"], ["mid": "here", "cid": "main"]]
        func validate(_ reply: [String: Any]) -> [[String: Any]]? {
            NanoMuseSyncUpload.rejections(reply, parents: parents[...], rows: messages[1...])
        }
        // Zero new records is a valid idempotent replay after losing the first response.
        let replay = Data(#"{"cursor":42,"accepted":0,"rejected":[]}"#.utf8)
        let reply = try JSONSerialization.jsonObject(with: replay) as! [String: Any]
        precondition(validate(reply)?.isEmpty == true)
        let clash = [
            ["reason": "main_exists", "cid": "main", "cid_main": "home"],
            ["reason": "main_exists", "mid": "here", "cid_main": "home"]
        ]
        precondition(validate(["cursor": 42, "accepted": 0, "rejected": clash])?.count == 2)
        precondition(validate([:]) == nil)
        precondition(validate(["cursor": 42, "accepted": 1]) == nil)
        precondition(validate(["cursor": true, "accepted": 0, "rejected": []]) == nil)
        precondition(validate(["cursor": 42, "accepted": 1, "rejected": clash]) == nil)
        for refusal in [["reason": "unknown_cid", "mid": "else"], ["cid": "main"],
                        ["reason": "main_exists", "cid": "main"], ["reason": "unknown_cid"]] {
            precondition(validate(["cursor": 42, "accepted": 1, "rejected": [refusal]]) == nil)
        }
    }

    static func main() throws {
        try checkUploadLimits()
        try checkUploadReceipts()
        // Simulate loading a receipt left by the old app, with pending local edits.
        let saved = """
        {"cid":"old","kind":"main","pushedTitle":"Old chat","pushedUpdatedAt":12,"knownMids":["text","photo","intro-1"]}
        """
        var entry = try JSONDecoder().decode(NanoMuseSyncEntry.self, from: Data(saved.utf8))
        let messages = [
            ["mid": "unsent", "cid": "old"], ["mid": "removed", "cid": "other"],
            ["mid": "refused", "cid": "limited"],
            ["mid": "deleted", "cid": "empty", "deleted": true]
        ] as [[String: Any]]
        let rejected = [
            ["mid": "unsent", "reason": "unknown_cid"],
            ["mid": "removed", "reason": "conversation_deleted"],
            ["mid": "refused", "reason": "unknown_cid"],
            ["mid": "deleted", "reason": "unknown_cid"]
        ]
        let missing = NanoMuseSyncEntry.missingHeaders(
            rejected: rejected, messages: messages[...], sent: ["limited"]
        )
        precondition(missing == ["old"])
        precondition(entry.needsHeader(title: "Old chat", restoring: missing))
        precondition(entry.titleToSend("Old chat") == nil)
        precondition(NanoMuseSyncEntry.missingHeaders(
            rejected: rejected, messages: messages[...], sent: ["old", "limited"]
        ).isEmpty)

        // A pull can announce a replacement first, or the push can return main_exists.
        for title in ["New chat", "Old chat"] {
            var joined = entry
            joined.joinMain("new", localTitle: title)
            let data = try JSONEncoder().encode(joined)
            let restored = try JSONDecoder().decode(NanoMuseSyncEntry.self, from: data)
            let local: Set<String> = ["text", "photo", "intro-1", "unsent"]
            precondition(local.subtracting(restored.knownMids) == ["unsent"])
            precondition(restored.cid == "new" && restored.pushedUpdatedAt == nil)
            precondition(!restored.needsHeader(title: title, restoring: missing))
            precondition(restored.titleToSend("My edit") == "My edit")
        }
        entry.joinMain("new", localTitle: "Old chat", alreadyMapped: true)
        precondition(entry.kind == "side" && entry.cid == "old" && entry.knownMids.count == 3)
        entry.requestBackfill()
        precondition(entry.knownMids.isEmpty && entry.needsHeader(title: "Old chat", restoring: []))
        print("Conversation sync receipt checks passed")
    }
}
