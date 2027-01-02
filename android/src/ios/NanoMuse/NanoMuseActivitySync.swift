import Combine
import Foundation
import UserNotifications

/// Two independent mirrors, never conversations. All writes first check the signed-in account,
/// hub installation and relay epoch. Only explicit user actions submit proposal decisions.
@MainActor
final class NanoMuseActivitySync: ObservableObject {
    typealias Ledger = NanoMuseActivityLedger
    typealias Channel = Ledger.Channel
    static let shared = NanoMuseActivitySync()
    nonisolated static var file: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("nanomuse-activity.json")
    }

    private struct Ticket {
        let scope: String
        let account: String
        let device: String
        let token: String
        let generation: Int
    }

    @Published private var ledger = Ledger(scope: "", device: "")
    @Published private(set) var busy = false
    @Published private(set) var problem: String?
    @Published var review: Ledger.Review?
    @Published private(set) var tapVersion = 0
    private var tap: Ledger.Review?
    private var generation = 0
    private var suspended = false
    private var worker: Task<Void, Never>?
    private var requested = Set<Channel>()
    private var seen = Set<Channel>()
    private var locks: AnyCancellable?

    private init() {}

    /// Use an opaque id, never an account hint or part of a key. Old relays are local-only.
    private var scope: String? {
        guard !suspended, NanoMuseSync.shared.canSyncActivity, let account = NanoMuseCloud.account?.id,
              !account.isEmpty else { return nil }
        return NanoMuseAccountData.dirName([NanoMuseCloud.baseURL, account, NanoMuseHub.shared.deviceId].joined(separator: "\n"))
    }

    var state: Ledger? { ledger.scope == scope ? ledger : nil }
    var posts: [Ledger.Post] { state?.feed.visible(excluding: ledger.device) ?? [] }
    var goals: [Ledger.Goal] {
        guard let data = state, data.goals.available else { return [] }
        return data.goals.rows.filter { $0.device != data.device }.sorted {
            $0.pending != $1.pending ? $0.pending : $0.seq > $1.seq
        }
    }

    private func valid(_ ticket: Ticket) -> Bool {
        !Task.isCancelled && ticket.generation == generation && ticket.scope == scope
            && ticket.scope == ledger.scope && ticket.token == NanoMuseCloud.apiKey
    }

    // The file moves with the account's other files. Refuse an unreadable file rather than
    // overwriting a pending deletion, or treating stale consent as a choice on a new relay.
    private func open() -> Ticket? {
        guard let scope, let account = NanoMuseCloud.account?.id, let token = NanoMuseCloud.apiKey else { return nil }
        let device = NanoMuseHub.shared.deviceId
        if ledger.scope != scope {
            var next = Ledger(scope: scope, device: device)
            do {
                let saved = try JSONDecoder().decode(Ledger.self, from: Data(contentsOf: Self.file))
                if saved.scope == scope, saved.device == device { next = saved }
            } catch CocoaError.fileReadNoSuchFile {
                // First sync for this account.
            } catch {
                problem = AppLocalized("Could not read file")
                return nil
            }
            ledger = next
            seen.removeAll()
            // A cold notification tap can precede sync startup. The account's saved
            // snapshot is now readable even if the next network request is offline.
            if tap != nil { tapVersion &+= 1 }
        }
        return Ticket(scope: scope, account: account, device: device, token: token, generation: generation)
    }

    private func save() {
        guard state != nil else { return }
        do {
            try JSONEncoder().encode(ledger).write(to: Self.file, options: [.atomic, .completeFileProtection])
        } catch {
            problem = AppLocalized("Could not save sync changes. Try again.")
        }
    }

    private func cancelWorker() {
        generation &+= 1
        worker?.cancel()
        worker = nil
        requested.removeAll()
    }

    /// Called before swapping credentials, stashing data, turning sync off or clearing the relay.
    func reset(suspend: Bool = false, erase: Bool = false) {
        cancelWorker()
        removeNotifications(ledger.goals.notified)
        if erase { try? FileManager.default.removeItem(at: Self.file) }
        suspended = suspend
        busy = false
        problem = nil
        review = nil
        tap = nil
        ledger = Ledger(scope: "", device: "")
        seen.removeAll()
    }

    func pull(_ channel: Channel? = nil) {
        guard let ticket = open() else { return }
        if locks == nil {
            locks = SessionLockStore.shared.$lockedSessionIds.dropFirst().sink { [weak self] _ in
                Task { @MainActor in self?.pull() }
            }
        }
        if let channel { requested.insert(channel) } else { requested.formUnion(Channel.allCases) }
        guard worker == nil, !busy else { return }
        worker = Task { @MainActor in
            defer { if ticket.generation == generation { worker = nil } }
            while valid(ticket), let next = requested.popFirst() {
                do {
                    try await exchange(next, ticket)
                } catch {
                    await recover(error, channel: next, ticket: ticket)
                }
            }
        }
    }

    private func recover(_ error: Error, channel: Channel, ticket: Ticket) async {
        guard valid(ticket), let failure = error as? NanoMuseCloudError else { return }
        if failure.status == 409 {
            seen.remove(channel)
            do { try await fetch(channel, ticket, full: true); return }
            catch let next as NanoMuseCloudError where next.status == 404 || next.status == 405 {}
            catch { return }
        } else if failure.status != 404 && failure.status != 405 {
            return // Offline or paused. Retry on foreground or the next sync tick.
        }
        guard valid(ticket) else { return }
        seen.remove(channel)
        ledger.unavailable(channel)
        if channel == .goals {
            removeNotifications(ledger.goals.notified)
            tap = nil
            review = nil
        }
        if busy { problem = nil }
        save()
    }

    private func exchange(_ channel: Channel, _ ticket: Ticket) async throws {
        try await fetch(channel, ticket)
        guard valid(ticket) else { return }
        switch channel {
        case .feed:
            if ledger.feed.stopping { try await toggleFeed(false, ticket) }
            else if ledger.feed.sharing { try await flushPosts(ticket) }
        case .goals:
            if ledger.goals.available && (ledger.goals.sharing || ledger.goals.withdrawing) {
                try await replaceGoals(ticket)
            }
        }
    }

    private func fetch(_ channel: Channel, _ ticket: Ticket, full: Bool = false) async throws {
        guard valid(ticket) else { return }
        let cursor = channel == .feed ? ledger.feed.cursor : ledger.goals.cursor
        let since = !full && seen.contains(channel) ? cursor.map { "?since=\($0)" } ?? "" : ""
        let reply = try await NanoMuseCloud.call("GET", "/v1/sync/\(channel.rawValue)\(since)", body: nil, token: ticket.token)
        guard valid(ticket) else { return }
        let snapshot = try Ledger.Snapshot.decode(reply, account: ticket.account)
        guard !snapshot.unchanged || !since.isEmpty else { throw Ledger.SyncError.incomplete }
        switch channel {
        case .feed: try applyFeed(snapshot, ticket)
        case .goals:
            let notified = ledger.goals.notified
            try ledger.goals.apply(snapshot)
            if !snapshot.unchanged {
                removeNotifications(notified.subtracting(ledger.goals.notified))
                save()
                if !ledger.goals.available {
                    tap = nil
                    review = nil
                } else if tap != nil { tapVersion &+= 1 }
                await notify(ticket)
            }
        }
        if valid(ticket) { seen.insert(channel) }
    }

    // MARK: User controls

    func setFeed(_ value: Bool) async {
        guard let data = state, data.feed.available, let epoch = data.feed.epoch, value != data.feed.sharing else { return }
        await perform(.feed) { ticket in
            if !value {
                ledger.feed.stopping = true
                ledger.feed.uploads.removeAll()
                save()
            }
            try await fetch(.feed, ticket)
            guard valid(ticket), !SessionLockStore.shared.appIsLocked else { return }
            guard ledger.feed.epoch == epoch else { throw Ledger.SyncError.stale }
            try await toggleFeed(value, ticket)
        }
    }

    private func toggleFeed(_ value: Bool, _ ticket: Ticket) async throws {
        guard valid(ticket) else { return }
        let body = try ledger.feed.toggleRequest(from: ticket.device, enabled: value)
        let reply = try await NanoMuseCloud.call("PUT", "/v1/sync/feed", body: body, token: ticket.token)
        guard valid(ticket) else { return }
        let snapshot = try Ledger.Snapshot.decode(reply, account: ticket.account)
        guard snapshot.enabled == value, !snapshot.unchanged else { throw Ledger.SyncError.incomplete }
        try applyFeed(snapshot, ticket)
        if ledger.feed.stopping && value { ledger.feed.stopping = false; save() }
    }

    func setGoalSharing(_ value: Bool) async {
        guard let data = state, data.goals.available, data.goals.sharing != value else { return }
        await perform(.goals) { ticket in
            ledger.goals.sharing = value
            ledger.goals.withdrawing = !value
            save()
            try await exchange(.goals, ticket)
        }
    }

    /// Serialize explicit choices against pulls. A failed approval never enters the retry queue.
    private func perform(_ channel: Channel, _ operation: (Ticket) async throws -> Void) async {
        guard !busy, !SessionLockStore.shared.appIsLocked else { return }
        cancelWorker()
        guard let ticket = open() else { return }
        busy = true
        problem = nil
        defer {
            if generation == ticket.generation { busy = false; pull() }
        }
        do { try await operation(ticket) }
        catch {
            guard valid(ticket) else { return }
            problem = error is Ledger.SyncError ? AppLocalized("Could not save sync changes. Try again.") : NanoMuseCloud.describe(error)
            await recover(error, channel: channel, ticket: ticket)
        }
    }

    // MARK: New Feed text and deletion receipts

    func added(_ posts: [NanoMusePost], session: String) {
        guard open() != nil, ledger.feed.sharing, !SessionLockStore.shared.isLocked(session),
              NanoMuseAccountData.shared.shows(session) else { return }
        let cid = NanoMuseSync.shared.cid(for: session)
        for post in posts {
            guard let id = post.syncID, post.plainTextEligible else { continue }
            ledger.feed.enqueue(id: id, title: post.title, text: post.body, at: post.createdAt, session: session, cid: cid)
        }
        save()
        pull(.feed)
    }

    func removedLocal(_ id: String) {
        guard let ticket = open(), ledger.feed.origins[id] != nil else { return }
        remove(.init(device: ticket.device, id: id), scope: ticket.scope)
    }

    func conversationDeleted(_ session: String) {
        guard let ticket = open(), ledger.feed.acceptsRemovals else { return }
        let ids = Set(ledger.feed.origins.compactMap { $0.value == session ? $0.key : nil })
        guard !ids.isEmpty else { return }
        for id in ids { ledger.feed.remove(.init(device: ticket.device, id: id), localDevice: ticket.device) }
        ledger.feed.pendingLocalDeletes.formUnion(NanoMuseFeedStore.shared.removeShared(ids))
        save()
        pull(.feed)
    }

    func remove(_ source: Ledger.Source, scope: String) {
        guard let data = state, scope == data.scope, data.feed.acceptsRemovals, !SessionLockStore.shared.appIsLocked else { return }
        ledger.feed.remove(source, localDevice: data.device)
        save()
        pull(.feed)
    }

    private func applyFeed(_ snapshot: Ledger.Snapshot, _ ticket: Ticket) throws {
        try ledger.feed.apply(snapshot)
        if snapshot.unchanged {
            if !ledger.feed.pendingLocalDeletes.isEmpty {
                ledger.feed.pendingLocalDeletes = NanoMuseFeedStore.shared.removeShared(ledger.feed.pendingLocalDeletes)
                save()
            }
            return
        }
        let mine = ledger.feed.entries.filter { $0.device == ticket.device }
        let deleted = Set(mine.filter(\.deleted).map(\.id)).intersection(ledger.feed.origins.keys).union(ledger.feed.pendingLocalDeletes)
        if !deleted.isEmpty { ledger.feed.pendingLocalDeletes = NanoMuseFeedStore.shared.removeShared(deleted) }
        let known = Set(mine.map(\.id))
        ledger.feed.uploads.removeAll { known.contains($0.id) }
        let kept = Set(mine.filter { !$0.deleted }.map(\.id)).union(ledger.feed.uploads.map(\.id))
        ledger.feed.origins = ledger.feed.origins.filter { kept.contains($0.key) }
        ledger.feed.entries.removeAll { $0.deleted || $0.device == ticket.device }
        save()
    }

    private func flushPosts(_ ticket: Ticket) async throws {
        guard let epoch = ledger.feed.epoch else { return }
        var changed = false
        while valid(ticket), ledger.feed.sharing, ledger.feed.epoch == epoch {
            let protected = SessionLockStore.shared.lockedSessionIds
            let skipped = ledger.feed.uploads.filter { protected.contains($0.session) }
            if !skipped.isEmpty {
                ledger.feed.uploads.removeAll { protected.contains($0.session) }
                for post in skipped { ledger.feed.origins.removeValue(forKey: post.id) }
                save()
            }
            let deletes = Set(ledger.feed.removals.prefix(100))
            var rows: [[String: Any]] = deletes.map { ["device": $0.device, "id": $0.id, "deleted": true] }
            let additions = ledger.feed.uploads.prefix(min(25, 100 - rows.count))
            rows += additions.map { $0.payload(mappedTo: NanoMuseSync.shared.cid(for: $0.session)) }
            guard !rows.isEmpty else { break }
            let body: [String: Any] = ["device": ticket.device, "epoch": epoch, "entries": rows]
            _ = try await NanoMuseCloud.call("POST", "/v1/sync/feed", body: body, token: ticket.token)
            guard valid(ticket), ledger.feed.epoch == epoch else { return }
            let ids = Set(additions.map(\.id))
            ledger.feed.uploads.removeAll { ids.contains($0.id) }
            ledger.feed.removals.subtract(deletes)
            ledger.feed.entries.removeAll { deletes.contains($0.source) }
            changed = true
            save()
        }
        if changed { try await fetch(.feed, ticket) }
    }

    // MARK: Owner snapshots and versioned decisions

    private func replaceGoals(_ ticket: Ticket) async throws {
        guard let epoch = ledger.goals.epoch else { return }
        let rows: [Ledger.Goal.Summary]
        if ledger.goals.withdrawing { rows = [] }
        else {
            guard !SessionLockStore.shared.appIsLocked else { return }
            rows = try NanoMuseGoalStore.shared.shareableGoals()
        }
        guard let body = try ledger.goals.replacement(rows, device: ticket.device) else { return }
        let reply = try await NanoMuseCloud.call("PUT", "/v1/sync/goals", body: body, token: ticket.token)
        guard valid(ticket), ledger.goals.epoch == epoch else { return }
        if ledger.goals.withdrawing {
            guard let before = ledger.goals.cursor, let after = reply["cursor"] as? Int, after > before else {
                throw Ledger.SyncError.incomplete
            }
        }
        ledger.goals.withdrawing = false
        save()
        try await fetch(.goals, ticket)
    }

    func decide(_ target: Ledger.Review, accepting: Bool) async {
        guard state?.pending(target) != nil else { return }
        await perform(.goals) { ticket in
            try await fetch(.goals, ticket)
            guard valid(ticket), !SessionLockStore.shared.appIsLocked else { return }
            guard ledger.pending(target) != nil else { throw Ledger.SyncError.stale }
            let result = try await NanoMuseCloud.call("POST", "/v1/sync/goals/decision",
                body: target.request(from: ticket.device, accepting: accepting), token: ticket.token)
            guard result["queued"] as? Bool == true else { throw Ledger.SyncError.incomplete }
            guard valid(ticket), let index = ledger.goals.rows.firstIndex(where: { ledger.review(for: $0) == target }) else { return }
            ledger.goals.rows[index].decision = accepting ? "accept" : "reject"
            seen.remove(.goals) // Read the complete decision receipt on the next refresh.
            review = nil
            removeNotifications([target])
            save()
        }
    }

    func show(_ target: Ledger.Review) {
        guard !SessionLockStore.shared.appIsLocked, state?.pending(target) != nil else { return }
        problem = nil
        review = target
    }

    // MARK: A tap opens the reviewed plan, never a permission prompt or a running task

    nonisolated static let notificationPrefix = "nanomuse.goal.proposal."
    private static func notificationID(_ target: Ledger.Review) -> String {
        let key = [target.scope, String(target.epoch), target.source.device, target.source.id, String(target.seq), target.proposal]
        return notificationPrefix + NanoMuseAccountData.dirName(key.joined(separator: "\n"))
    }

    private func removeNotifications(_ targets: Set<Ledger.Review>) {
        guard !targets.isEmpty else { return }
        let ids = targets.map(Self.notificationID)
        let center = UNUserNotificationCenter.current()
        center.removePendingNotificationRequests(withIdentifiers: ids)
        center.removeDeliveredNotifications(withIdentifiers: ids)
    }

    private func notify(_ ticket: Ticket) async {
        let active = Set(goals.filter(\.pending).compactMap { ledger.review(for: $0) })
        let retired = ledger.goals.notified.subtracting(active)
        if !retired.isEmpty {
            removeNotifications(retired)
            ledger.goals.notified.subtract(retired)
            save()
        }
        let fresh = active.subtracting(ledger.goals.notified)
        guard !fresh.isEmpty else { return }
        let center = UNUserNotificationCenter.current()
        let settings = await center.notificationSettings()
        guard valid(ticket), [.authorized, .provisional, .ephemeral].contains(settings.authorizationStatus),
              UserDefaults.standard.object(forKey: "nanomuse.shell.enabled") as? Bool ?? true else { return }
        for target in fresh {
            guard valid(ticket), ledger.pending(target) != nil, let data = try? JSONEncoder().encode(target) else { return }
            let content = UNMutableNotificationContent()
            content.title = "nanoMuse"
            content.body = AppLocalized("Open Goals to review a proposed plan.")
            content.userInfo = ["proposal": data.base64EncodedString()]
            let id = Self.notificationID(target)
            do { try await center.add(.init(identifier: id, content: content, trigger: nil)) } catch { continue }
            guard valid(ticket) else { removeNotifications([target]); return }
            ledger.goals.notified.insert(target)
        }
        save()
    }

    func tapped(_ value: String) {
        guard let data = Data(base64Encoded: value),
              let target = try? JSONDecoder().decode(Ledger.Review.self, from: data) else { return }
        tap = target
        tapVersion &+= 1
        pull(.goals)
    }

    func takeTap() -> Bool {
        guard !SessionLockStore.shared.appIsLocked, let tap, let data = state else { return false }
        guard data.scope == tap.scope else { self.tap = nil; return false }
        // A superseded plan opens the expired notice, never the latest proposal in its place.
        guard data.goals.available else { return false }
        self.tap = nil
        problem = nil
        review = tap
        return true
    }
}
