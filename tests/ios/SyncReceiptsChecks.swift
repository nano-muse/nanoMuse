import Foundation

@main
enum SyncReceiptsChecks {
    static func checkRecovery() {
        var state = NanoMuseSyncRecovery()
        precondition(state.beginRead(1))
        precondition(!state.beginRead(1))  // hub and foreground coalesce
        state.beginChange(2)
        precondition(!state.finishRead(1) && !state.beginRead(2))
        state.finishChange(2)
        precondition(state.beginRead(2) && state.beginRead(3))  // account changed
        precondition(!state.finishRead(2) && state.finishRead(3))
        precondition(!NanoMuseSyncRecovery.shouldResume(enabled: false, relayEnabled: false, unconfirmedOff: false))
        precondition(!NanoMuseSyncRecovery.shouldResume(enabled: false, relayEnabled: true, unconfirmedOff: true))
        precondition(NanoMuseSyncRecovery.shouldResume(enabled: false, relayEnabled: true, unconfirmedOff: false))

        // A phone can already have local messages when side chats occupy the entire first page.
        var entry = NanoMuseSyncEntry(cid: "home", kind: "main", knownMids: ["local"])
        precondition(entry.needsMainTailRepair(remoteMids: ["side": "other"]))
        let original: [String: Any] = ["cursor": 304, "messages": [["cid": "side", "mid": "last", "seq": 304]]]
        let home: [String: Any] = ["cursor": 306, "messages": [
            ["cid": "home", "mid": "first", "seq": 2], ["cid": "home", "mid": "first", "seq": 2],
            ["cid": "home", "mid": "second", "seq": 3], ["cid": "home", "mid": "next", "seq": 306],
            ["cid": "other", "mid": "outside", "seq": 1],
        ]]
        let filled = NanoMuseSyncRecovery.fillingHome("home", snapshot: original, home: home)
        precondition(filled?["cursor"] as? Int == 304)
        let rows = filled?["messages"] as? [[String: Any]]
        precondition(rows?.compactMap { $0["mid"] as? String } == ["first", "second", "last"])
        precondition(NanoMuseSyncRecovery.fillingHome("home", snapshot: original, home: [:]) == nil)
        entry.knownMids.insert("first")
        precondition(!entry.needsMainTailRepair(remoteMids: ["first": "other"]))
    }

    static func main() throws {
        checkRecovery()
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
