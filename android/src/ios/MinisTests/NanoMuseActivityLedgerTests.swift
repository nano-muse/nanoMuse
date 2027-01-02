import Foundation
import XCTest
@testable import Minis

final class NanoMuseActivityLedgerTests: XCTestCase {
    typealias Ledger = NanoMuseActivityLedger
    private let device = "phone-1"

    private func snapshot(epoch: Int = 1, cursor: Int = 10, enabled: Bool = true, unchanged: Bool = false,
                          entries: [[String: Any]] = [], goals: [[String: Any]] = []) throws -> Ledger.Snapshot {
        try Ledger.Snapshot.decode(["account_id": "one", "epoch": epoch, "cursor": cursor,
                                    "enabled": enabled, "unchanged": unchanged, "entries": entries, "goals": goals], account: "one")
    }

    private func post(_ owner: String) -> [String: Any] {
        ["id": "one", "device": owner, "device_name": "Work", "seq": 10, "kind": "background", "quiet": true,
         "created_at": 1800000000, "title": "Update", "text": "Today's report", "deleted": false]
    }

    private func goal(_ owner: String, seq: Int = 11, proposal: String = "v1", decision: String = "") -> [String: Any] {
        ["id": "goal-1", "device": owner, "device_name": "Work", "seq": seq, "decision": decision,
         "title": "Read a book", "status": "active", "steps": [["title": "Chapter 1", "status": "done"]],
         "proposal": ["id": proposal, "reason": "More time", "steps": ["Chapters 2 and 3", "Review notes"]]]
    }

    func testOnlyNewFeedTextAfterConsentWithSafeByteLimits() throws {
        var feed = Ledger.Feed()
        feed.enqueue(id: "before", title: "Old", text: "Keep local", at: Date(), session: "s1", cid: nil)
        try feed.apply(snapshot(enabled: false))
        feed.enqueue(id: "disabled", title: "Off", text: "Keep local", at: Date(), session: "s1", cid: nil)
        try feed.apply(snapshot(epoch: 2))
        XCTAssertTrue(feed.uploads.isEmpty)
        let text = String(repeating: "字", count: 5461) + "🎨"
        feed.enqueue(id: "after", title: String(repeating: "🎨", count: 130), text: text,
                     at: Date(timeIntervalSince1970: 1800000000), session: "private-local-id", cid: nil)
        let payload = try XCTUnwrap(feed.uploads.first?.payload(mappedTo: "chat-1"))
        XCTAssertEqual(payload["text"] as? String, String(text.dropLast()))
        XCTAssertEqual((payload["title"] as? String)?.utf8.count, 512)
        XCTAssertEqual(payload["cid"] as? String, "chat-1")
        XCTAssertNil(payload["session"])
        XCTAssertEqual(payload["created_at"] as? Int, 1800000000)
        try feed.apply(snapshot(epoch: 3))
        XCTAssertTrue(feed.uploads.isEmpty)
        XCTAssertTrue(feed.origins.isEmpty)
    }

    func testOfflineDeletionSurvivesRestartAndStaleSnapshots() throws {
        var data = Ledger(scope: "first", device: device)
        let rows = [post(device), post("desktop"), post("server")]
        let all = try snapshot(entries: rows)
        try data.feed.apply(all)
        XCTAssertEqual(data.feed.visible(excluding: device).count, 2)
        let target = Ledger.Source(device: "desktop", id: "one")
        data.feed.remove(target, localDevice: device)
        var copy = try JSONDecoder().decode(Ledger.self, from: JSONEncoder().encode(data))
        try copy.feed.apply(all)
        try copy.feed.apply(snapshot(unchanged: true))
        XCTAssertEqual(copy.feed.visible(excluding: device).map(\.device), ["server"])
        XCTAssertEqual(copy.feed.removals, [target])
        let tombstone: [String: Any] = ["device": "desktop", "id": "one", "deleted": true, "seq": 11]
        try copy.feed.apply(snapshot(cursor: 11, entries: [tombstone]))
        XCTAssertTrue(copy.feed.visible(excluding: device).isEmpty)
        XCTAssertTrue(copy.feed.removals.isEmpty)
    }

    func testPartialOrUnrelatedReplyCannotClearView() throws {
        var feed = Ledger.Feed()
        try feed.apply(snapshot(entries: [post("desktop")]))
        XCTAssertThrowsError(try feed.apply(snapshot(cursor: 99, unchanged: true)))
        XCTAssertThrowsError(try feed.apply(snapshot(epoch: 2, entries: [post("desktop"), post("desktop")])))
        XCTAssertEqual(feed.visible(excluding: device).first?.text, "Today's report")
        XCTAssertEqual(feed.epoch, 1)
    }

    func testAccountMismatchRejectsEvenAnUnchangedResponse() throws {
        var reply: [String: Any] = ["epoch": 1, "cursor": 10, "enabled": true, "unchanged": true, "entries": []]
        XCTAssertThrowsError(try Ledger.Snapshot.decode(reply, account: "one"))
        reply["account_id"] = "two"
        XCTAssertThrowsError(try Ledger.Snapshot.decode(reply, account: "one"))
        XCTAssertNoThrow(try Ledger.Snapshot.decode(reply, account: "two"))
    }

    func testTapAndDecisionBindAccountOwnerEpochAndCompleteProposalRevision() throws {
        var data = Ledger(scope: "first", device: device)
        let original = try snapshot(goals: [goal("server"), goal("desktop"), goal(device)])
        try data.goals.apply(original)
        let target = try XCTUnwrap(data.review(for: data.goals.rows[0]))
        XCTAssertNil(data.review(for: data.goals.rows[2]))
        XCTAssertEqual(data.pending(target)?.proposal?.steps, ["Chapters 2 and 3", "Review notes"])
        let request = target.request(from: device, accepting: true)
        XCTAssertEqual(request["decision"] as? String, "accept")
        XCTAssertEqual(request["owner"] as? String, "server")
        XCTAssertEqual(request["proposal_id"] as? String, "v1")
        XCTAssertEqual(request["seq"] as? Int, 11)
        XCTAssertEqual(target.request(from: device, accepting: false)["decision"] as? String, "reject")
        var nextAccount = Ledger(scope: "second", device: device)
        try nextAccount.goals.apply(original)
        XCTAssertNil(nextAccount.pending(target))
        for other in [goal("desktop"), goal("server", seq: 12), goal("server", proposal: "v2"), goal("server", decision: "reject")] {
            try data.goals.apply(snapshot(goals: [other]))
            XCTAssertNil(data.pending(target))
        }
        data.goals.sharing = true
        data.goals.notified = [target]
        try data.goals.apply(snapshot(epoch: 2, goals: [goal("server")]))
        XCTAssertNil(data.pending(target))
        XCTAssertFalse(data.goals.sharing)
        XCTAssertTrue(data.goals.notified.isEmpty)
    }

    func testOwnerDoesNotReplayOtherDevicesOrPublishAPartialPlan() throws {
        var data = Ledger(scope: "first", device: device)
        try data.goals.apply(snapshot(goals: [goal("server")]))
        let mine = Ledger.Goal.Summary(id: "goal-1", title: "Local", status: "active", steps: [])
        XCTAssertFalse(try data.goals.needsUpload([mine], device: device))
        data.goals.sharing = true
        XCTAssertTrue(try data.goals.needsUpload([mine], device: device))
        XCTAssertThrowsError(try data.goals.needsUpload([mine, mine], device: device))
        let oversized = Ledger.Goal.Summary(id: "goal-2", title: String(repeating: "a", count: 1025), status: "done", steps: [])
        XCTAssertThrowsError(try data.goals.needsUpload([mine, oversized], device: device))
        data.goals.sharing = false
        data.goals.withdrawing = true
        XCTAssertTrue(try data.goals.needsUpload([], device: device))
    }
}
