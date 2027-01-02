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

    func testOfflineStopCannotDisableANewerFeed() throws {
        var feed = Ledger.Feed()
        XCTAssertThrowsError(try feed.toggleRequest(from: device, enabled: true))
        try feed.apply(snapshot(epoch: 2))
        feed.stopping = true
        var copy = try JSONDecoder().decode(Ledger.Feed.self, from: JSONEncoder().encode(feed))
        try copy.apply(snapshot(epoch: 2, cursor: 12))
        XCTAssertTrue(copy.stopping)
        XCTAssertFalse(copy.sharing)
        copy.enqueue(id: "late", title: "Local", text: "Keep here", at: Date(), session: "s1", cid: nil)
        XCTAssertTrue(copy.uploads.isEmpty)
        let stop = try copy.toggleRequest(from: device, enabled: false)
        try copy.apply(snapshot(epoch: 4, cursor: 14))
        XCTAssertEqual(stop["epoch"] as? Int, 2)
        XCTAssertEqual(stop["enabled"] as? Bool, false)
        XCTAssertFalse(copy.stopping)
        XCTAssertTrue(copy.sharing)
    }

    func testOlderRelayHidesMirrorsWithoutLosingPendingChangesAfterRelaunch() throws {
        var data = Ledger(scope: "first", device: device)
        let rows = [post("desktop"), post("server")]
        let full = try snapshot(entries: rows, goals: [goal("desktop")])
        try data.feed.apply(full)
        try data.goals.apply(full)
        let review = try XCTUnwrap(data.review(for: data.goals.rows[0]))
        let removal = Ledger.Source(device: "desktop", id: "one")
        data.feed.remove(removal, localDevice: device)
        data.goals.withdrawing = true
        data.unavailable(.feed)
        data.unavailable(.goals)
        var copy = try JSONDecoder().decode(Ledger.self, from: JSONEncoder().encode(data))
        XCTAssertTrue(copy.feed.visible(excluding: device).isEmpty)
        XCTAssertNil(copy.pending(review))
        XCTAssertThrowsError(try copy.feed.toggleRequest(from: device, enabled: false))
        XCTAssertThrowsError(try copy.goals.replacement([], device: device))
        XCTAssertThrowsError(try copy.feed.apply(snapshot(unchanged: true)))
        XCTAssertThrowsError(try copy.goals.apply(snapshot(unchanged: true)))
        copy.feed.enqueue(id: "late", title: "Local", text: "Keep here", at: Date(), session: "s1", cid: nil)
        XCTAssertTrue(copy.feed.uploads.isEmpty)
        try copy.feed.apply(full)
        try copy.goals.apply(snapshot(cursor: 20, goals: [goal("desktop")]))
        XCTAssertEqual(copy.feed.removals, [removal])
        XCTAssertEqual(copy.feed.visible(excluding: device).map(\.device), ["server"])
        XCTAssertEqual(try copy.goals.replacement([], device: device)?["cursor"] as? Int, 20)
        XCTAssertNotNil(copy.pending(review))
    }

    func testRelayRollbackCannotApplyPendingStopsToNewerEpoch() throws {
        var data = Ledger(scope: "first", device: device)
        try data.feed.apply(snapshot())
        try data.goals.apply(snapshot())
        data.feed.stopping = true
        data.goals.withdrawing = true
        data.unavailable(.feed)
        data.unavailable(.goals)
        var same = try JSONDecoder().decode(Ledger.self, from: JSONEncoder().encode(data))
        try same.feed.apply(snapshot(cursor: 14))
        XCTAssertTrue(same.feed.stopping)
        XCTAssertFalse(same.feed.sharing)
        XCTAssertEqual(try same.feed.toggleRequest(from: device, enabled: false)["epoch"] as? Int, 1)
        try data.feed.apply(snapshot(epoch: 2, cursor: 14))
        try data.goals.apply(snapshot(epoch: 2, cursor: 15))
        XCTAssertTrue(data.feed.sharing)
        XCTAssertFalse(data.goals.withdrawing)
        XCTAssertNil(try data.goals.replacement([], device: device))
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
        XCTAssertNil(try data.goals.replacement([mine], device: device))
        data.goals.sharing = true
        let body = try XCTUnwrap(data.goals.replacement([mine], device: device))
        let rows = try XCTUnwrap(body["goals"] as? [[String: Any]])
        XCTAssertEqual(rows.compactMap { $0["title"] as? String }, ["Local"])
        XCTAssertThrowsError(try data.goals.replacement([mine, mine], device: device))
        let oversized = Ledger.Goal.Summary(id: "goal-2", title: String(repeating: "a", count: 1025), status: "done", steps: [])
        XCTAssertThrowsError(try data.goals.replacement([mine, oversized], device: device))
    }

    func testWithdrawalRechecksCursorEvenWhenNothingHasArrivedYet() throws {
        var goals = Ledger.Goals()
        try goals.apply(snapshot(epoch: 3, cursor: 0))
        goals.sharing = true
        let mine = Ledger.Goal.Summary(id: "goal-1", title: "Local", status: "active", steps: [])
        let pending = try XCTUnwrap(goals.replacement([mine], device: device))
        XCTAssertEqual(pending["cursor"] as? Int, 0)
        XCTAssertNil(try goals.replacement([], device: device))
        goals.sharing = false
        goals.withdrawing = true
        var copy = try JSONDecoder().decode(Ledger.Goals.self, from: JSONEncoder().encode(goals))
        let clear = try XCTUnwrap(copy.replacement([], device: device))
        XCTAssertEqual(clear["cursor"] as? Int, 0)
        XCTAssertEqual(clear["epoch"] as? Int, 3)
        XCTAssertEqual((clear["goals"] as? [[String: Any]])?.count, 0)
        XCTAssertThrowsError(try copy.replacement([mine], device: device))
        copy.cursor = nil
        XCTAssertThrowsError(try copy.replacement([], device: device))
        try copy.apply(snapshot(epoch: 3, cursor: 27, goals: [goal("other")]))
        try copy.apply(snapshot(epoch: 3, cursor: 27, unchanged: true))
        let retry = try XCTUnwrap(copy.replacement([], device: device))
        XCTAssertEqual(retry["cursor"] as? Int, 27)
        try copy.apply(snapshot(epoch: 4, cursor: 28))
        XCTAssertNil(try copy.replacement([], device: device))
    }
}
