import Foundation

@main
enum SyncReceiptsChecks {
    static func main() throws {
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
