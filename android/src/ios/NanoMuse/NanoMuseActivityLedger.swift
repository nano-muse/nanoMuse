import Foundation

/// Account mirrors are deliberately different types from posts, goals and routines. Only the
/// originating device has an executable goal. A snapshot is complete unless `unchanged` is true.
struct NanoMuseActivityLedger: Codable {
    enum Channel: String, CaseIterable { case feed, goals }
    enum SyncError: Error { case incomplete, stale, unreadable }

    /// A local identifier is unique only within one installation.
    struct Source: Hashable, Codable {
        let device: String
        let id: String
    }

    struct Post: Codable, Equatable {
        let device: String
        let deviceName: String?
        let id: String
        let deleted: Bool
        let title: String?
        let text: String?
        let createdAt: Int?
        let seq: Int
        var source: Source { Source(device: device, id: id) }
        var date: Date { Date(timeIntervalSince1970: TimeInterval(createdAt ?? 0)) }
    }

    struct Upload: Codable {
        let id: String
        let title: String
        let text: String
        let createdAt: Int
        let session: String
        let cid: String?

        /// Cut at a Unicode scalar boundary. Prefixing by Swift characters can exceed a byte cap.
        static func clip(_ value: String, to bytes: Int) -> String {
            let slice = value.utf8.prefix(bytes)
            var end = slice.endIndex
            while end != slice.startIndex && end.samePosition(in: value.unicodeScalars) == nil {
                end = slice.index(before: end)
            }
            return String(decoding: slice[..<end], as: UTF8.self)
        }

        func payload(mappedTo conversation: String?) -> [String: Any] {
            var body: [String: Any] = ["id": id, "kind": "post", "title": title, "text": text,
                                       "created_at": createdAt, "quiet": false]
            if let cid = cid ?? conversation { body["cid"] = cid }
            return body
        }
    }

    struct Goal: Codable, Equatable {
        struct Step: Codable, Equatable {
            let title: String
            let status: String
        }
        struct Proposal: Codable, Equatable {
            let id: String
            let reason: String
            let steps: [String]
        }
        let device: String
        let deviceName: String?
        let id: String
        let title: String
        let status: String
        let steps: [Step]
        let proposal: Proposal?
        let seq: Int
        var decision: String

        var source: Source { Source(device: device, id: id) }
        var pending: Bool { proposal != nil && decision.isEmpty }
        var summary: Summary { Summary(id: id, title: title, status: status, steps: steps) }

        /// iPhone goals have check-ins and steps, but no local plan proposals.
        struct Summary: Codable, Equatable {
            let id: String
            let title: String
            let status: String
            let steps: [Step]
        }
    }

    /// Bind both taps and decisions to the exact proposal displayed at the time.
    struct Review: Codable, Hashable, Identifiable {
        let scope: String
        let epoch: Int
        let source: Source
        let seq: Int
        let proposal: String
        var id: Self { self }

        func request(from device: String, accepting: Bool) -> [String: Any] {
            ["device": device, "epoch": epoch, "owner": source.device, "id": source.id,
             "seq": seq, "proposal_id": proposal, "decision": accepting ? "accept" : "reject"]
        }
    }

    struct Snapshot: Decodable {
        let enabled: Bool
        let epoch: Int
        let cursor: Int
        let unchanged: Bool
        let entries: [Post]?
        let goals: [Goal]?

        static func decode(_ response: [String: Any], account: String) throws -> Snapshot {
            guard !account.isEmpty, response["account_id"] as? String == account else { throw SyncError.stale }
            let decoder = JSONDecoder()
            decoder.keyDecodingStrategy = .convertFromSnakeCase
            return try decoder.decode(Self.self, from: JSONSerialization.data(withJSONObject: response))
        }
    }

    struct Feed: Codable {
        var epoch: Int?
        var cursor: Int?
        var enabled = false
        var stopping = false
        var entries: [Post] = []
        var uploads: [Upload] = []
        /// Local-only membership, also covers a post written before its chat obtained a cid.
        var origins: [String: String] = [:]
        var removals = Set<Source>()
        var pendingLocalDeletes = Set<String>()
        var available: Bool { epoch != nil && cursor != nil }
        var acceptsRemovals: Bool { enabled && !stopping }
        var sharing: Bool { available && acceptsRemovals }

        func toggleRequest(from device: String, enabled: Bool) throws -> [String: Any] {
            guard available, let epoch else { throw SyncError.stale }
            return ["device": device, "epoch": epoch, "enabled": enabled]
        }

        mutating func remove(_ source: Source, localDevice: String) {
            if source.device == localDevice { uploads.removeAll { $0.id == source.id } }
            removals.insert(source)
        }

        /// Never backfill from disk. Only the successful append of a new, plain post calls this.
        mutating func enqueue(id: String, title: String, text: String, at date: Date, session: String, cid: String?) {
            guard sharing, epoch != nil, !text.isEmpty else { return }
            origins[id] = session
            uploads.append(Upload(id: id, title: Upload.clip(title, to: 512), text: Upload.clip(text, to: 16384),
                                  createdAt: Int(date.timeIntervalSince1970), session: session, cid: cid))
            while uploads.count > 500 { origins.removeValue(forKey: uploads.removeFirst().id) }
        }

        mutating func apply(_ reply: Snapshot) throws {
            if reply.unchanged {
                guard epoch == reply.epoch, cursor == reply.cursor, enabled == reply.enabled else { throw SyncError.incomplete }
                return
            }
            guard let rows = reply.entries,
                  rows.allSatisfy({ $0.deleted || ($0.text != nil && $0.createdAt != nil) }),
                  Set(rows.map(\.source)).count == rows.count else { throw SyncError.incomplete }
            if epoch != reply.epoch || !reply.enabled { self = Feed() }
            epoch = reply.epoch
            cursor = reply.cursor
            enabled = reply.enabled
            entries = enabled ? rows : []
            removals.subtract(rows.filter(\.deleted).map(\.source))
        }

        func visible(excluding device: String) -> [Post] {
            guard sharing else { return [] }
            return entries.filter { !$0.deleted && $0.device != device && !removals.contains($0.source) }
                .sorted { $0.date != $1.date ? $0.date > $1.date : $0.seq > $1.seq }
        }
    }

    struct Goals: Codable {
        var epoch: Int?
        var cursor: Int?
        var enabled = false
        var sharing = false
        var withdrawing = false
        var rows: [Goal] = []
        var notified = Set<Review>()
        var available: Bool { enabled && epoch != nil && cursor != nil }

        mutating func apply(_ reply: Snapshot) throws {
            if reply.unchanged {
                guard epoch == reply.epoch, cursor == reply.cursor, enabled == reply.enabled else { throw SyncError.incomplete }
                return
            }
            guard let goals = reply.goals, Set(goals.map(\.source)).count == goals.count else { throw SyncError.incomplete }
            if epoch != reply.epoch || !reply.enabled { self = Goals() }
            enabled = reply.enabled
            epoch = reply.epoch
            cursor = reply.cursor
            rows = enabled ? goals : []
        }

        /// Only replace the exact snapshot we read. An empty withdrawal must also advance
        /// the relay cursor, so an upload still in flight cannot restore the old goals.
        func replacement(_ local: [Goal.Summary], device: String) throws -> [String: Any]? {
            guard enabled, sharing || withdrawing else { return nil }
            guard let epoch, let cursor, !withdrawing || local.isEmpty else { throw SyncError.stale }
            guard local.count <= 200, Set(local.map(\.id)).count == local.count,
                  local.allSatisfy({ !$0.title.isEmpty && $0.title.unicodeScalars.count <= 1024 && $0.steps.count <= 100 &&
                      $0.steps.allSatisfy { !$0.title.isEmpty && $0.title.unicodeScalars.count <= 1024 }
                  }) else { throw SyncError.incomplete }
            let owned = rows.filter { $0.device == device }
            guard !owned.contains(where: { $0.proposal != nil }) else { throw SyncError.stale }
            if !withdrawing, owned.map(\.summary).sorted(by: { $0.id < $1.id }) == local.sorted(by: { $0.id < $1.id }) { return nil }
            let goals = try JSONSerialization.jsonObject(with: JSONEncoder().encode(local))
            return ["device": device, "epoch": epoch, "cursor": cursor, "goals": goals]
        }
    }

    let scope: String
    let device: String
    var feed = Feed()
    var goals = Goals()

    /// An older relay cannot acknowledge a pending change. Hide its mirror and require
    /// a full snapshot, even after relaunch. Only a new epoch can retire the old queue.
    mutating func unavailable(_ channel: Channel) {
        switch channel {
        case .feed: feed.cursor = nil
        case .goals: goals.cursor = nil
        }
    }

    func review(for goal: Goal) -> Review? {
        guard goals.available, goal.device != device, let epoch = goals.epoch, let proposal = goal.proposal else { return nil }
        return Review(scope: scope, epoch: epoch, source: goal.source, seq: goal.seq, proposal: proposal.id)
    }

    func pending(_ target: Review) -> Goal? {
        goals.rows.first { $0.pending && review(for: $0) == target }
    }
}
