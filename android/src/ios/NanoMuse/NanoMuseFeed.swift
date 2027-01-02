//
//  NanoMuseFeed.swift
//  nanoMuse
//
//  The daily Feed pairs a goal with a relevant journal or memory excerpt. A tool-free
//  model call can prepare a card, or stay quiet. Requests in the Feed's work chat
//  still accept nanomuse-feed blocks. Posts live in nanomuse/feed/YYYY-MM-DD/NN.md.
//
//  Android: feed/FeedPost.kt, feed/FeedStore.kt, feed/FeedFlow.kt, ui/feed/FeedTab.kt.
//

import Foundation
import SwiftUI
import UIKit

// MARK: - Post (pure parse/serialize, tested)

struct NanoMusePost: Identifiable, Equatable {
    var day: String
    var index: Int
    var title: String
    var type: String
    var emoji: String
    var body: String
    var source: [String]
    var createdAt: Date
    var liked: Bool
    var file: URL
    var preparationGoal: String? = nil
    var preparationChat: String? = nil
    var preparationKey: String? = nil
    var citations: [NanoMuseFeedPreparation.Citation]? = nil
    /// The daily file index can be reused after deletion. Never reuse an id on the relay.
    var syncID: String? = nil

    var plainTextEligible: Bool {
        preparationGoal == nil && preparationChat == nil && preparationKey == nil && citations == nil
    }

    var id: String { "\(day)/" + String(format: "%02d", index) }

    static let types: Set<String> = ["brief", "reminder", "idea", "goal", "memory", "note"]

    static func typeLabel(_ type: String) -> String {
        switch type {
        case "brief": return AppLocalized("Briefing")
        case "reminder": return AppLocalized("Reminder")
        case "idea": return AppLocalized("Idea")
        case "goal": return AppLocalized("Goal")
        case "memory": return AppLocalized("Memory")
        default: return AppLocalized("Note")
        }
    }

    static func defaultEmoji(_ type: String) -> String {
        switch type {
        case "brief": return "📰"
        case "reminder": return "⏰"
        case "idea": return "💡"
        case "goal": return "🎯"
        case "memory": return "🧠"
        default: return "📝"
        }
    }

    private static let iso: DateFormatter = {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd'T'HH:mm:ssZ"
        return f
    }()

    private static func escape(_ s: String) -> String {
        s.replacingOccurrences(of: "\n", with: " ").replacingOccurrences(of: ";", with: "，").trimmingCharacters(in: .whitespaces)
    }

    private static func unescape(_ s: String) -> String {
        var t = s.trimmingCharacters(in: .whitespaces)
        if t.count >= 2, t.hasPrefix("\""), t.hasSuffix("\"") { t = String(t.dropFirst().dropLast()) }
        return t
    }

    func serialize() -> String {
        var s = "---\n"
        s += "title: \(Self.escape(title))\n"
        s += "type: \(type)\n"
        if !emoji.trimmingCharacters(in: .whitespaces).isEmpty { s += "emoji: \(emoji)\n" }
        if let citations, let encoded = try? JSONEncoder().encode(citations) {
            s += "citations: " + String(decoding: encoded, as: UTF8.self) + "\n"
        } else if !source.isEmpty { s += "source: \(source.map(Self.escape).joined(separator: "; "))\n" }
        s += "created: \(Self.iso.string(from: createdAt))\n"
        if let syncID { s += "sync-id: \(Self.escape(syncID))\n" }
        if let preparationGoal { s += "preparation-goal: \(Self.escape(preparationGoal))\n" }
        if let preparationChat { s += "preparation-chat: \(Self.escape(preparationChat))\n" }
        if let preparationKey { s += "preparation-key: \(Self.escape(preparationKey))\n" }
        if liked { s += "liked: true\n" }
        s += "---\n\n"
        s += body.trimmingCharacters(in: .whitespacesAndNewlines) + "\n"
        return s
    }

    /// Front matter + body → a post; nil when the name or the text are not a post.
    static func parse(text: String, day: String, index: Int, file: URL, modified: Date) -> NanoMusePost? {
        let (meta, body) = splitFrontMatter(text)
        let created = meta["created"].flatMap { iso.date(from: $0) } ?? modified
        var title = meta["title"].map(unescape) ?? ""
        if title.isEmpty {
            title = body.split(separator: "\n", omittingEmptySubsequences: true).first.map { String($0).trimmingCharacters(in: CharacterSet(charactersIn: "# ")) } ?? ""
        }
        let citations = meta["citations"].flatMap { try? JSONDecoder().decode([NanoMuseFeedPreparation.Citation].self, from: Data($0.utf8)) }
        let source = citations?.map(\.display) ?? (meta["source"] ?? "").split(separator: ";").map { unescape(String($0)) }.filter { !$0.isEmpty }
        let type = (meta["type"] ?? "").isEmpty ? "note" : meta["type"]!
        return NanoMusePost(day: day, index: index, title: title, type: type, emoji: meta["emoji"] ?? "", body: body.trimmingCharacters(in: .whitespacesAndNewlines), source: source, createdAt: created, liked: meta["liked"] == "true", file: file, preparationGoal: meta["preparation-goal"], preparationChat: meta["preparation-chat"], preparationKey: meta["preparation-key"], citations: citations, syncID: meta["sync-id"])
    }

    static func splitFrontMatter(_ text: String) -> ([String: String], String) {
        let lines = text.components(separatedBy: "\n")
        guard lines.first?.trimmingCharacters(in: .whitespaces) == "---" else { return ([:], text) }
        guard let end = lines.dropFirst().firstIndex(where: { $0.trimmingCharacters(in: .whitespaces) == "---" }) else { return ([:], text) }
        var meta: [String: String] = [:]
        for line in lines[1..<end] {
            guard let i = line.firstIndex(of: ":"), i > line.startIndex else { continue }
            meta[String(line[..<i]).trimmingCharacters(in: .whitespaces)] = String(line[line.index(after: i)...]).trimmingCharacters(in: .whitespaces)
        }
        let body = lines.dropFirst(end + 1).joined(separator: "\n")
        return (meta, body)
    }

    /// What the model's `nanomuse-feed` block becomes before it is written.
    struct Draft: Equatable {
        var title: String
        var type: String
        var emoji: String
        var body: String
        var source: [String]
        var preparationGoal: String? = nil
        var preparationChat: String? = nil
        var preparationKey: String? = nil
        var citations: [NanoMuseFeedPreparation.Citation]? = nil

        init?(block o: [String: Any]) {
            let title = (o["title"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let body = (o["body"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            guard !title.isEmpty, !body.isEmpty else { return nil }
            let rawType = (o["type"] as? String ?? "").trimmingCharacters(in: .whitespaces).lowercased()
            var source: [String] = []
            if let arr = o["source"] as? [Any] {
                source = arr.compactMap { ($0 as? String)?.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
            } else if let s = o["source"] as? String {
                source = s.split(whereSeparator: { $0 == ";" || $0 == "," }).map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
            }
            self.title = title
            self.body = body
            self.type = NanoMusePost.types.contains(rawType) ? rawType : "note"
            self.emoji = String((o["emoji"] as? String ?? "").trimmingCharacters(in: .whitespaces).prefix(4))
            self.source = Array(source.prefix(4))
        }
    }
}

// MARK: - Store

@MainActor
final class NanoMuseFeedStore: ObservableObject {
    static let shared = NanoMuseFeedStore()
    static let maxPostsPerDay = 12
    static let keepDays = 30
    private let seenKey = "nanomuse.feed.preparations.seen"

    var seenPreparations: Set<String> {
        Set(UserDefaults.standard.stringArray(forKey: seenKey) ?? []).union(posts.compactMap(\.preparationKey))
    }

    /// A deleted card must stay dismissed even after a restore from its Markdown file.
    /// Only fingerprints live in the account's defaults. Sign-out stashes or erases them.
    func remember(_ key: String?) {
        guard let key else { return }
        var seen = UserDefaults.standard.stringArray(forKey: seenKey) ?? []
        guard !seen.contains(key) else { return }
        seen.append(key)
        UserDefaults.standard.set(seen, forKey: seenKey)
    }


    /// Newest day first, then by index.
    @Published private(set) var posts: [NanoMusePost] = []
    @Published private(set) var preferences: String = "" {
        didSet {
            if preferences != oldValue { preferenceRevision = UUID() }
        }
    }
    private(set) var preferenceRevision = UUID()
    @Published var manualNotice: String?

    var root: URL { NanoMuseDirs.root.appendingPathComponent("feed", isDirectory: true) }
    var preferencesFile: URL { NanoMuseDirs.root.appendingPathComponent("feed-preferences.md") }

    private init() {
        try? FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        reload()
    }

    static var defaultPreferences: String {
        AppLocalized("Build me a feed about what I care about. Keep it short and direct, easy to skim, no clickbait.")
    }

    // A saved copy of the starter text remains a template after switching app languages.
    static let preferenceTemplates: Set<String> = {
        let key = "Build me a feed about what I care about. Keep it short and direct, easy to skim, no clickbait."
        var templates: Set<String> = [key, defaultPreferences]
        for language in Bundle.main.localizations {
            if let path = Bundle.main.path(forResource: language, ofType: "lproj"), let bundle = Bundle(path: path) {
                templates.insert(bundle.localizedString(forKey: key, value: key, table: nil))
            }
        }
        return templates
    }()

    func topicForRequest(manual: Bool) -> String? {
        NanoMuseFeedPreparation.manualPreference(preferences, manual: manual, templates: Self.preferenceTemplates)
    }

    private static let dayName = try! NSRegularExpression(pattern: "^\\d{4}-\\d{2}-\\d{2}$")
    private static let fileName = try! NSRegularExpression(pattern: "^(\\d{2})\\.md$")

    private static func isDay(_ name: String) -> Bool {
        dayName.firstMatch(in: name, range: NSRange(location: 0, length: (name as NSString).length)) != nil
    }

    private static func index(of name: String) -> Int? {
        let ns = name as NSString
        guard let m = fileName.firstMatch(in: name, range: NSRange(location: 0, length: ns.length)) else { return nil }
        return Int(ns.substring(with: m.range(at: 1)))
    }

    private var chatRoot: URL { NanoMuseDirs.root.appendingPathComponent("feed-chat", isDirectory: true) }
    @Published private var liveChatKeys = Set<String>()
    private var validationGeneration = UUID()

    func invalidateChatCards() {
        validationGeneration = UUID()
        if !liveChatKeys.isEmpty { liveChatKeys.removeAll() }
    }

    func discardChatCards() {
        try? FileManager.default.removeItem(at: chatRoot)
        posts.removeAll { $0.preparationChat != nil }
    }

    func validateChatCards() async {
        let generation = UUID()
        validationGeneration = generation
        guard NanoMuseFeedChatIndex.enabled, posts.contains(where: { $0.preparationChat != nil }) else { return }
        let keys = await NanoMuseFeedWriter.liveChatKeys()
        guard validationGeneration == generation, !Task.isCancelled else { return }
        if liveChatKeys != keys { liveChatKeys = keys }
    }

    func reload() {
        let fm = FileManager.default
        let roots = NanoMuseFeedChatIndex.enabled ? [root, chatRoot] : [root]
        let days = Set(roots.flatMap { (try? fm.contentsOfDirectory(atPath: $0.path)) ?? [] }).filter(Self.isDay).sorted(by: >)
        var all: [NanoMusePost] = []
        for day in days {
            var ofDay: [NanoMusePost] = []
            for folder in roots {
                let dir = folder.appendingPathComponent(day, isDirectory: true)
                let files = (try? fm.contentsOfDirectory(atPath: dir.path)) ?? []
                for name in files {
                    guard let index = Self.index(of: name) else { continue }
                    let url = dir.appendingPathComponent(name)
                    guard let text = try? String(contentsOf: url, encoding: .utf8) else { continue }
                    let modified = (try? fm.attributesOfItem(atPath: url.path)[.modificationDate] as? Date) ?? Date()
                    guard let post = NanoMusePost.parse(text: text, day: day, index: index, file: url, modified: modified),
                          (folder == chatRoot) == (post.preparationChat != nil) else { continue }
                    ofDay.append(post)
                }
            }
            // A batch is written in one go and shares a `created` time: the newest batch first,
            // and inside a batch the model's order, most important first (#555).
            all.append(contentsOf: ofDay.sorted { a, b in
                a.createdAt != b.createdAt ? a.createdAt > b.createdAt : a.index < b.index
            })
        }
        posts = all
        let saved = ((try? String(contentsOf: preferencesFile, encoding: .utf8)) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        preferences = saved.isEmpty ? Self.defaultPreferences : saved
    }

    func recentVisibleTitles(limit: Int) -> [String] {
        var titles: [String] = []
        for post in posts where post.preparationChat == nil && canShow(post) {
            titles.append(post.title)
            if titles.count == limit { break }
        }
        return titles
    }

    func canShow(_ post: NanoMusePost) -> Bool {
        if let id = post.syncID, NanoMuseActivitySync.shared.state?.feed.pendingLocalDeletes.contains(id) == true { return false }
        if let chat = post.preparationChat {
            guard NanoMuseFeedChatIndex.allows(chat), let key = post.preparationKey, liveChatKeys.contains(key) else { return false }
        }
        guard post.preparationKey != nil else { return true }
        let locks = SessionLockStore.shared
        guard !locks.appIsLocked, NanoMuseFeedFlow.sessionId.map(locks.isLocked) != true else { return false }
        guard let id = post.preparationGoal else { return true }
        guard let goal = NanoMuseGoalStore.shared.goal(id: id) else { return false }
        return !goal.usesProtectedSession(in: locks.lockedSessionIds)
    }

    @discardableResult
    func savePreferences(_ text: String) -> Bool {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        do { try (t + "\n").write(to: preferencesFile, atomically: true, encoding: .utf8) }
        catch { return false }
        preferences = t.isEmpty ? Self.defaultPreferences : t
        return true
    }

    func setLiked(_ post: NanoMusePost, _ liked: Bool) {
        guard posts.contains(where: { $0.file == post.file && $0.createdAt == post.createdAt && $0.syncID == post.syncID }) else { return }
        var p = post
        p.liked = liked
        try? p.serialize().write(to: p.file, atomically: true, encoding: .utf8)
        posts = posts.map { $0.file == post.file ? p : $0 }
    }

    func delete(_ post: NanoMusePost) {
        guard posts.contains(where: { $0.file == post.file && $0.createdAt == post.createdAt && $0.syncID == post.syncID }) else { return }
        do { try FileManager.default.removeItem(at: post.file) }
        catch CocoaError.fileNoSuchFile { /* Already removed. */ }
        catch { manualNotice = AppLocalized("Could not save sync changes. Try again."); return }
        remember(post.preparationKey)
        posts.removeAll { $0.file == post.file }
        if let id = post.syncID { NanoMuseActivitySync.shared.removedLocal(id) }
    }

    /// Only remove files owned by this device, through the store's own file list. Never map
    /// a remote id to a path, or echo a received tombstone back into the outgoing queue.
    func removeShared(_ ids: Set<String>) -> Set<String> {
        var failed = Set<String>()
        var removed = Set<URL>()
        for post in posts where post.plainTextEligible && post.syncID.map(ids.contains) == true {
            guard let id = post.syncID else { continue }
            do {
                // A deleted numbered file may have been replaced between reload and receipt.
                let text = try String(contentsOf: post.file, encoding: .utf8)
                guard let current = NanoMusePost.parse(text: text, day: post.day, index: post.index,
                                                       file: post.file, modified: post.createdAt),
                      current.plainTextEligible, current.syncID == id else { continue }
                try FileManager.default.removeItem(at: post.file)
                removed.insert(post.file)
            } catch CocoaError.fileNoSuchFile, CocoaError.fileReadNoSuchFile { removed.insert(post.file) }
            catch { failed.insert(id) }
        }
        posts.removeAll { removed.contains($0.file) }
        return failed
    }

    private func nextIndex(day: String) -> Int {
        (posts.filter { $0.day == day }.map(\.index).max() ?? 0) + 1
    }

    var hasCapacityToday: Bool { nextIndex(day: NanoMuseDay.key()) <= Self.maxPostsPerDay }

    /// Writes a batch for today, continuing today's numbering. Returns what was written.
    @discardableResult
    func append(_ drafts: [NanoMusePost.Draft], now: Date = Date(), session: String? = nil) -> [NanoMusePost] {
        guard !drafts.isEmpty else { return [] }
        let day = NanoMuseDay.key(now)
        var next = nextIndex(day: day)
        var written: [NanoMusePost] = []
        for d in drafts {
            if next > Self.maxPostsPerDay { break }
            let dir = (d.preparationChat == nil ? root : chatRoot).appendingPathComponent(day, isDirectory: true)
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            let file = dir.appendingPathComponent(String(format: "%02d.md", next))
            var post = NanoMusePost(day: day, index: next, title: String(d.title.prefix(80)), type: d.type, emoji: d.emoji, body: d.body, source: d.source, createdAt: now, liked: false, file: file, preparationGoal: d.preparationGoal, preparationChat: d.preparationChat, preparationKey: d.preparationKey, citations: d.citations)
            if session != nil, post.plainTextEligible, NanoMuseActivitySync.shared.state?.feed.sharing == true {
                post.syncID = UUID().uuidString.lowercased()
            }
            do {
                try post.serialize().write(to: file, atomically: true, encoding: .utf8)
                remember(post.preparationKey)
                if post.preparationChat != nil, let key = post.preparationKey { liveChatKeys.insert(key) }
                written.append(post)
                next += 1
            } catch {
                continue
            }
        }
        if !written.isEmpty {
            reload()
            prune()
            if let session, written.contains(where: { $0.syncID != nil }) {
                NanoMuseActivitySync.shared.added(written, session: session)
            }
        }
        return written
    }

    private func prune() {
        let fm = FileManager.default
        for folder in [root, chatRoot] {
            let days = ((try? fm.contentsOfDirectory(atPath: folder.path)) ?? []).filter(Self.isDay).sorted(by: >)
            for day in days.dropFirst(Self.keepDays) {
                try? fm.removeItem(at: folder.appendingPathComponent(day))
            }
        }
    }

    var latestDay: String? { posts.first?.day }
}

// MARK: - Flow

@MainActor
enum NanoMuseFeedFlow {
    static let block = "feed"
    static let defaultHour = 8
    static let defaultMinute = 0

    private enum Keys {
        static let routine = "nanomuse.feed.routine"
        static let session = "nanomuse.feed.session"
        static let introAck = "nanomuse.feed.intro_ack"
    }

    static var routineId: String? { UserDefaults.standard.string(forKey: Keys.routine) }
    static var sessionId: String? { UserDefaults.standard.string(forKey: Keys.session) }
    static var routine: NanoMuseRoutine? { routineId.flatMap { NanoMuseScheduler.shared.routine(id: $0) } }
    static func isFeedSession(_ id: String) -> Bool { !id.isEmpty && id == sessionId }

    static var introAcknowledged: Bool {
        get { UserDefaults.standard.bool(forKey: Keys.introAck) }
        set { UserDefaults.standard.set(newValue, forKey: Keys.introAck) }
    }

    static var hasModel: Bool {
        ProviderConfigStore.shared.defaultPrimaryGroupId != nil || !ProviderConfigStore.shared.modelEntries.isEmpty
    }

    /// The routine and its conversation exist. Needs a configured model for the conversation;
    /// until then it quietly does nothing and is retried whenever the Feed shows.
    @discardableResult
    static func ensureRoutine() async -> NanoMuseRoutine? {
        guard hasModel, let epoch = NanoMuseFeedWriter.accountEpoch else { return nil }
        var sid = sessionId
        if let s = sid, !(await ChatStore.shared.sessionExists(id: s)) { sid = nil }
        guard NanoMuseFeedWriter.accountEpoch == epoch else { return nil }
        if sid == nil {
            let vm = ViewModelCache.shared.createDraft()
            vm.sessionSource = "nanomuse-feed"
            let created = await vm.ensureSessionReturningId()
            guard NanoMuseFeedWriter.accountEpoch == epoch else { return nil }
            await ChatStore.shared.updateSessionTitle(created, title: AppLocalized("Feed"))
            guard NanoMuseFeedWriter.accountEpoch == epoch else { return nil }
            ViewModelCache.shared.cacheDraft(vm, sessionId: created)
            UserDefaults.standard.set(created, forKey: Keys.session)
            sid = created
        }
        let scheduler = NanoMuseScheduler.shared
        if var existing = routine {
            if existing.sessionId != sid {
                existing.sessionId = sid
                scheduler.update(existing)
            }
            return existing
        }
        var r = NanoMuseRoutine(label: AppLocalized("Write the feed"), prompt: AppLocalized("Write today's feed."), hour: defaultHour, minute: defaultMinute)
        r.sessionId = sid
        r.hidden = true
        scheduler.create(r)
        UserDefaults.standard.set(r.id, forKey: Keys.routine)
        return r
    }

    static var generating: Bool { NanoMuseScheduler.shared.running.contains(routineId ?? "") }

    /// "Write it now".
    static func generateNow() {
        let store = NanoMuseFeedStore.shared
        guard let epoch = NanoMuseFeedWriter.accountEpoch, !generating else { return }
        let revision = store.preferenceRevision
        store.manualNotice = nil
        Task { @MainActor in
            guard epoch == NanoMuseFeedWriter.accountEpoch, revision == store.preferenceRevision,
                  let r = await ensureRoutine(), epoch == NanoMuseFeedWriter.accountEpoch,
                  revision == store.preferenceRevision else { return }
            let before = store.posts.first?.id
            let ok = await NanoMuseScheduler.shared.run(r.id, trigger: "feed-now")
            guard epoch == NanoMuseFeedWriter.accountEpoch, revision == store.preferenceRevision else { return }
            if store.posts.first?.id == before, store.manualNotice == nil {
                if !store.hasCapacityToday {
                    store.manualNotice = AppLocalized("Your feed is full for today. Try again tomorrow.")
                } else if ok, store.topicForRequest(manual: true) == nil {
                    store.manualNotice = AppLocalized("Nothing new from your notes. Enter a topic in Feed settings and tap Write it now.")
                } else {
                    store.manualNotice = AppLocalized("Could not write a post. Check your model or try a more specific topic.")
                }
            }
        }
    }

    /// C5: the first feed day, written on its own right after the first conversation ends
    /// (the agent has its name) when a model is there. Once per phone; a background run in
    /// the feed's own conversation, so it is never counted as a task.
    static func writeFirstDayIfNeeded() {
        let key = "nanomuse.feed.first_day_written"
        guard hasModel, !UserDefaults.standard.bool(forKey: key), NanoMuseFeedStore.shared.posts.isEmpty, !generating else { return }
        UserDefaults.standard.set(true, forKey: key)
        Task { @MainActor in
            guard let r = await ensureRoutine() else { return }
            await NanoMuseScheduler.shared.run(r.id, trigger: "feed-first-day")
        }
    }

    static func setEnabled(_ on: Bool) {
        guard let id = routineId else { return }
        NanoMuseScheduler.shared.setEnabled(id, on)
    }

    static func setTime(hour: Int, minute: Int) {
        guard var r = routine else { return }
        r.hour = hour
        r.minute = minute
        NanoMuseScheduler.shared.update(r)
        NanoMuseScheduler.shared.refreshNotifications()
    }

    /// After every finished turn: `nanomuse-feed` blocks become posts.
    static func afterTurn(session: String, assistantText: String?) {
        if NanoMuseFeedChatIndex.allows(session) {
            NotificationCenter.default.post(name: .nmFeedChatChanged, object: nil)
        }
        guard NanoMuseAccountData.shared.shows(session), !SessionLockStore.shared.appIsLocked, !SessionLockStore.shared.isLocked(session),
              let text = assistantText, NanoMuseFences.contains(text, kind: block) else { return }
        let store = NanoMuseFeedStore.shared
        let today = store.posts.filter { $0.day == NanoMuseDay.key() }
        let drafts = NanoMuseFences.objects(block, in: text)
            .compactMap(NanoMusePost.Draft.init(block:))
            .filter { d in !today.contains { $0.title.lowercased() == String(d.title.prefix(80)).lowercased() } }
        guard !drafts.isEmpty else { return }
        store.append(drafts, session: session)
    }

    /// Appended to the system prompt of the feed's conversation (nil elsewhere).
    static func systemAddendum(session: String, memoryEnabled: Bool) -> String? {
        guard isFeedSession(session) else { return nil }
        let store = NanoMuseFeedStore.shared
        let recent = memoryEnabled ? store.recentVisibleTitles(limit: 24) : []
        var s = "## This conversation writes the user's feed (nanoMuse)\n"
        s += "The Feed tab shows short posts you write for the user, like Muse's feed. The user's standing instruction for it:\n"
        s += "> " + store.preferences.replacingOccurrences(of: "\n", with: "\n> ") + "\n\n"
        if memoryEnabled {
            s += "What you know about them right now (from GLOBAL.md, the diary of the last seven days, USER.md and their goals):\n"
            let d = digest()
            s += (d.isEmpty ? "(nothing recorded yet; write a gentle first day: what the feed is for, and three things you could start tracking or preparing if they tell you a little about themselves)" : d) + "\n\n"
        } else {
            s += "Memory is off for this conversation. Use only what the user shares here.\n\n"
        }
        s += "When a message asks you to write the feed: reply with one short line, then 3 to 6 posts, EACH as its own fenced code block tagged `nanomuse-feed` "
        s += "containing JSON {\"emoji\": \"one emoji\", \"title\": \"<= 30 characters\", \"type\": \"brief|reminder|idea|goal|memory|note\", "
        s += "\"body\": \"2 to 6 sentences or a short bullet list, Markdown allowed\", \"source\": [\"where it came from, e.g. GLOBAL.md, diary 2026-09-24, goal: <title>\"]}. "
        s += "Write in the user's language; be concrete and useful (today's follow-ups, things they said they would do, goal progress, something they would enjoy); no clickbait, no filler, nothing you already posted. "
        s += "Use tools only if a post needs a live fact (weather, a price, a date), at most two quick lookups. Say nothing after the last block.\n"
        if !recent.isEmpty { s += "Recent titles (do not repeat): \(recent.joined(separator: " · "))\n" }
        s += "In ordinary conversation here, answer normally; add a `nanomuse-feed` block only when the user asks to put something in the feed."
        return s
    }

    /// Bounded digest of the agent's memory and the person's goals.
    private static func digest() -> String {
        var sb = ""
        func add(_ label: String, _ url: URL, limit: Int) {
            guard let text = try? String(contentsOf: url, encoding: .utf8) else { return }
            let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !t.isEmpty else { return }
            sb += "### \(label)\n" + (t.count > limit ? String(t.prefix(limit)) + " …" : t) + "\n"
        }
        let memory = NanoMuseDirs.memory
        add("USER.md", memory.appendingPathComponent("USER.md"), limit: 1500)
        add("GLOBAL.md", memory.appendingPathComponent("GLOBAL.md"), limit: 2500)
        for i in 0..<7 {
            guard let date = Calendar.current.date(byAdding: .day, value: -i, to: Date()) else { continue }
            let name = NanoMuseDay.key(date) + ".md"
            add("Diary \(name)", memory.appendingPathComponent(name), limit: i == 0 ? 1500 : 600)
        }
        let protectedSessions = SessionLockStore.shared.lockedSessionIds
        let goals = NanoMuseGoalStore.shared.goals.filter { !$0.usesProtectedSession(in: protectedSessions) }
        if !goals.isEmpty {
            sb += "### Goals\n"
            for g in goals {
                sb += "- \(g.title): \(g.status.rawValue), \(g.progress)%" + (g.lastNote.map { "; last: \($0)" } ?? "") + "\n"
            }
        }
        return String(sb.prefix(7000))
    }

    /// "Can we talk about this post from my feed: …" — what Discuss sends.
    static func discussOpener(_ post: NanoMusePost) -> String {
        String(format: AppLocalized("Can we talk about this post from my feed:\n\n**%@**\n\n%@"), post.title, post.body)
    }
}

// MARK: - Feed room

struct NanoMuseFeedRoom: View {
    var chrome: NanoMuseRoomChrome
    var onDiscuss: (NanoMusePost) -> Void
    var onOpenSession: (String) -> Void

    @ObservedObject private var store = NanoMuseFeedStore.shared
    @ObservedObject private var activity = NanoMuseActivitySync.shared
    @ObservedObject private var scheduler = NanoMuseScheduler.shared
    @AppStorage(NanoMuseGoalDeadline.preference) private var showDeadlines = true
    @State private var showSettings = false
    @State private var introShown = !NanoMuseFeedFlow.introAcknowledged
    @State private var detail: NanoMusePost?

    @ObservedObject private var locks = SessionLockStore.shared
    @ObservedObject private var goals = NanoMuseGoalStore.shared

    private var visiblePosts: [NanoMusePost] { store.posts.filter { store.canShow($0) } }
    var body: some View {
        let shared = Dictionary(grouping: activity.posts, by: { NanoMuseDay.key($0.date) })
        let groupedDays = Set(visiblePosts.map(\.day)).union(shared.keys).sorted(by: >)
        VStack(spacing: 0) {
            // Android: the Feed's header has the sliders where the other rooms have •••.
            NanoMuseRoomHeader(chrome: chrome) {
                HStack(spacing: 8) {
                    if NanoMuseFeedFlow.generating {
                        ProgressView().controlSize(.small)
                    }
                    NanoMuseRoundButton(symbol: "slider.horizontal.3", label: AppLocalized("Feed settings")) { showSettings = true }
                }
            }
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 14) {
                    // C5: the day's title, the intro card until it is acknowledged, then the posts or the empty state.
                    Text(dayLabel(NanoMuseDay.key()))
                        .font(.footnote.weight(.semibold))
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 4)
                    if showDeadlines {
                        NanoMuseDeadlineCard(onOpenSession: onOpenSession)
                    }
                    if introShown {
                        introCard
                    }
                    if let notice = store.manualNotice, !NanoMuseFeedFlow.generating {
                        Text(notice).font(.footnote).foregroundStyle(.secondary)
                    }
                    if groupedDays.isEmpty {
                        emptyState
                    } else {
                        ForEach(groupedDays, id: \.self) { day in
                            if day != NanoMuseDay.key() {
                                Text(dayLabel(day))
                                    .font(.footnote.weight(.semibold))
                                    .foregroundStyle(.secondary)
                                    .padding(.horizontal, 4)
                            }
                            ForEach(visiblePosts.filter { $0.day == day }) { post in
                                NanoMusePostCard(post: post, onDiscuss: { open(post, discuss: true) }, onOpen: { open(post, discuss: false) })
                            }
                            if let rows = shared[day], let scope = activity.state?.scope {
                                NanoMuseSharedFeedDay(rows: rows, scope: scope).id(scope + day)
                            }
                        }
                    }
                }
                .padding(16)
            }
            .refreshable { activity.pull(.feed); store.reload(); await store.validateChatCards() }
        }
        .background(NanoMuseTones.canvas.ignoresSafeArea())
        .onAppear {
            activity.pull(.feed)
            store.invalidateChatCards()
            store.reload()
            Task { @MainActor in await NanoMuseFeedFlow.ensureRoutine() }
        }
        .task {
            while !Task.isCancelled {
                await store.validateChatCards()
                do { try await Task.sleep(nanoseconds: 30_000_000_000) } catch { return }
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .nmFeedChatChanged).receive(on: RunLoop.main)) { _ in
            store.invalidateChatCards()
            Task { await store.validateChatCards() }
        }
        .nmOnChange(of: locks.lockedSessionIds) { _ in
            store.invalidateChatCards()
            Task { await store.validateChatCards() }
        }
        .nmOnChange(of: visiblePosts.map(\.id)) { ids in
            if let post = detail, !ids.contains(post.id) { detail = nil }
        }
        .onReceive(NotificationCenter.default.publisher(for: .nanoMuseAccountSwitched)) { _ in
            detail = nil
            showSettings = false
            store.manualNotice = nil
        }
        .sheet(isPresented: $showSettings) { NanoMuseFeedSettingsSheet(onOpenSession: onOpenSession) }
        .sheet(item: $detail) { post in
            if let current = visiblePosts.first(where: { $0.id == post.id && $0.createdAt == post.createdAt && $0.preparationKey == post.preparationKey }) {
                NanoMusePostDetail(post: current, onDiscuss: { open(current, discuss: true) })
            }
        }
    }

    private func open(_ post: NanoMusePost, discuss: Bool) {
        Task { @MainActor in
            if post.preparationChat != nil { await store.validateChatCards() }
            guard let current = store.posts.first(where: { $0.file == post.file && $0.createdAt == post.createdAt }),
                  store.canShow(current) else { return }
            if discuss {
                detail = nil
                onDiscuss(current)
            } else {
                detail = current
            }
        }
    }

    /// Android: the "About the feed" card — what drives it, the sentence itself, Edit / Got it.
    private var introCard: some View {
        VStack(alignment: .leading, spacing: 0) {
            VStack(alignment: .leading, spacing: 4) {
                Text(AppLocalized("About the feed")).font(.headline)
                Text(AppLocalized("Enter a topic, such as getting ready for a bike ride, then tap “Write it now” for a checklist. The daily routine looks for related goals and recent notes."))
                    .font(.footnote).foregroundStyle(.secondary)
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 14)
            NanoMuseTones.hairline.frame(height: 1)
            VStack(alignment: .leading, spacing: 14) {
                Text(store.preferences).font(.subheadline)
                HStack(spacing: 10) {
                    Spacer(minLength: 0)
                    Button(AppLocalized("Edit")) {
                        acknowledgeIntro()
                        showSettings = true
                    }
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(.primary)
                    .padding(.horizontal, 22).padding(.vertical, 10)
                    .background(NanoMuseTones.fill, in: Capsule())
                    .buttonStyle(.plain)
                    Button(AppLocalized("Got it")) { acknowledgeIntro() }
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 22).padding(.vertical, 10)
                        .background(NanoMuseTones.action, in: Capsule())
                        .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 16)
            .padding(.vertical, 14)
        }
        .background(NanoMuseTones.surface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    private func acknowledgeIntro() {
        NanoMuseFeedFlow.introAcknowledged = true
        withAnimation(.easeInOut(duration: 0.2)) { introShown = false }
    }

    /// Android: two plain cards, then "Write it now" (or the reason there is nothing to write with).
    @ViewBuilder
    private var emptyState: some View {
        let time = NanoMuseDay.clock(hour: NanoMuseFeedFlow.routine?.hour ?? NanoMuseFeedFlow.defaultHour, minute: NanoMuseFeedFlow.routine?.minute ?? NanoMuseFeedFlow.defaultMinute)
        staticCard("🖼️", AppLocalized("Nothing in the feed yet"),
                   String(format: AppLocalized("After %@, the Feed checks goals and notes while the app is active. When two records connect, it can prepare a draft, a checklist or a question. Open the card to see both sources."), time))
        staticCard("📝", AppLocalized("Steer it with one sentence"),
                   AppLocalized("Tap the sliders at the top right to tell me what you want more of, switch the daily routine off, or have me write the first day now."))
        VStack(spacing: 8) {
            if NanoMuseFeedFlow.hasModel {
                if NanoMuseFeedFlow.generating {
                    HStack(spacing: 10) {
                        ProgressView().controlSize(.small)
                        Text(AppLocalized("Writing…")).font(.subheadline)
                    }
                } else {
                    Button(AppLocalized("Write it now")) { NanoMuseFeedFlow.generateNow() }
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.white)
                        .padding(.horizontal, 26).padding(.vertical, 11)
                        .background(NanoMuseTones.action, in: Capsule())
                        .buttonStyle(.plain)
                }
            } else {
                Text(AppLocalized("Add a model first; the feed is written by your agent."))
                    .font(.footnote).foregroundStyle(.secondary)
                    .multilineTextAlignment(.center)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(16)
        .background(NanoMuseTones.surface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    private func staticCard(_ emoji: String, _ title: String, _ body: String) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Text(emoji).font(.title2)
            VStack(alignment: .leading, spacing: 6) {
                Text(title).font(.body.weight(.semibold))
                Text(body).font(.subheadline).foregroundStyle(.secondary)
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NanoMuseTones.surface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    private func dayLabel(_ day: String) -> String {
        guard let date = NanoMuseDay.date(day) else { return day }
        if Calendar.current.isDateInToday(date) { return AppLocalized("Today") }
        if Calendar.current.isDateInYesterday(date) { return AppLocalized("Yesterday") }
        return date.formatted(date: .abbreviated, time: .omitted)
    }
}

struct NanoMusePostCard: View {
    var post: NanoMusePost
    var onDiscuss: () -> Void
    var onOpen: () -> Void
    @ObservedObject private var store = NanoMuseFeedStore.shared

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(post.emoji.isEmpty ? NanoMusePost.defaultEmoji(post.type) : post.emoji)
                Text(post.title).font(.body.weight(.semibold)).lineLimit(2)
                Spacer(minLength: 0)
                Text(NanoMusePost.typeLabel(post.type))
                    .font(.caption2.weight(.medium))
                    .padding(.horizontal, 7).padding(.vertical, 3)
                    .background(NanoMuseTones.fill, in: Capsule())
                    .foregroundStyle(.secondary)
            }
            NanoMuseInlineMarkdown(text: post.body)
                .font(.subheadline)
                .lineLimit(6)
            if let citations = post.citations {
                Label(citations.map(\.label).joined(separator: " · "), systemImage: "link")
                    .lineLimit(2).font(.caption).foregroundStyle(.secondary)
            }
            HStack(spacing: 14) {
                Text(post.createdAt.formatted(date: .omitted, time: .shortened)).font(.caption).foregroundStyle(.tertiary)
                Spacer()
                Button { store.setLiked(post, !post.liked) } label: {
                    Image(systemName: post.liked ? "heart.fill" : "heart")
                        .foregroundStyle(post.liked ? Color.red : Color.secondary)
                }
                .buttonStyle(.plain)
                .accessibilityLabel(Text(post.liked ? AppLocalized("Unlike") : AppLocalized("Like")))
                Button(action: onDiscuss) {
                    Label(AppLocalized("Discuss"), systemImage: "bubble.left").labelStyle(.titleAndIcon)
                }
                .font(.footnote.weight(.medium))
                .tint(NanoMuseTones.action)
                Menu {
                    Button(action: onOpen) { Label(AppLocalized("Details"), systemImage: "info.circle") }
                    Button(role: .destructive) { store.delete(post) } label: { Label(AppLocalized("Remove this post"), systemImage: "trash") }
                } label: {
                    Image(systemName: "ellipsis").foregroundStyle(.secondary).frame(width: 24, height: 24).contentShape(Rectangle())
                }
                .accessibilityLabel(Text(AppLocalized("More")))
            }
        }
        .padding(14)
        .background(NanoMuseTones.surface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .contentShape(Rectangle())
        .onTapGesture(perform: onOpen)
    }
}

/// Bold, italics and links in a short body; the Markdown of a post is small on purpose.
struct NanoMuseInlineMarkdown: View {
    var text: String
    var body: some View {
        if let attributed = try? AttributedString(markdown: text, options: AttributedString.MarkdownParsingOptions(interpretedSyntax: .inlineOnlyPreservingWhitespace)) {
            Text(attributed)
        } else {
            Text(text)
        }
    }
}

struct NanoMusePostDetail: View {
    var post: NanoMusePost
    var onDiscuss: () -> Void
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    HStack(spacing: 8) {
                        Text(post.emoji.isEmpty ? NanoMusePost.defaultEmoji(post.type) : post.emoji).font(.title2)
                        Text(post.title).font(.title3.weight(.bold))
                    }
                    NanoMuseInlineMarkdown(text: post.body).font(.body)
                    Divider()
                    // A grid sizes the label column to the longest label ("Geschrieben", "Написано") instead of a fixed 72 pt.
                    Grid(alignment: .topLeading, horizontalSpacing: 12, verticalSpacing: 8) {
                        row(AppLocalized("Type"), NanoMusePost.typeLabel(post.type))
                        row(AppLocalized("Written"), post.createdAt.formatted(date: .abbreviated, time: .shortened))
                        if !post.source.isEmpty { row(AppLocalized("From"), post.source.joined(separator: "\n")) }
                        if post.preparationChat == nil { row(AppLocalized("File"), "nanomuse/feed/\(post.id).md") }
                    }
                    .font(.footnote)
                    Button(action: onDiscuss) {
                        Label(AppLocalized("Discuss"), systemImage: "bubble.left").frame(maxWidth: .infinity).padding(.vertical, 8)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(NanoMuseTones.action)
                }
                .padding(20)
            }
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button(AppLocalized("Done")) { dismiss() } } }
        }
    }

    private func row(_ label: String, _ value: String) -> some View {
        GridRow {
            Text(label).foregroundStyle(.secondary)
            Text(value).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

/// Preferences, the daily routine and its time, "Write it now".
struct NanoMuseFeedSettingsSheet: View {
    var onOpenSession: (String) -> Void
    @ObservedObject private var store = NanoMuseFeedStore.shared
    @ObservedObject private var scheduler = NanoMuseScheduler.shared
    @Environment(\.dismiss) private var dismiss
    @AppStorage(NanoMuseChatOutreach.preference) private var chatOutreach = true
    @State private var useChat = NanoMuseFeedChatIndex.enabled
    @State private var text = ""
    @State private var editingEpoch: UUID?
    @State private var saveFailed = false
    @State private var time = Date()
    @ObservedObject private var deadlineAlerts = NanoMuseDeadlineNotifications.shared
    @Environment(\.openURL) private var openURL
    @AppStorage(NanoMuseGoalDeadline.notifyPreference) private var notifyDeadlines = true
    @AppStorage(NanoMuseGoalDeadline.preference) private var showDeadlines = true

    private var routine: NanoMuseRoutine? { NanoMuseFeedFlow.routine }

    private func save(writeNow: Bool) {
        guard let editingEpoch, editingEpoch == NanoMuseFeedWriter.accountEpoch else { dismiss(); return }
        guard store.savePreferences(text) else { saveFailed = true; return }
        store.manualNotice = nil
        if writeNow { NanoMuseFeedFlow.generateNow() }
        dismiss()
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Toggle(AppLocalized("Show goal deadlines"), isOn: Binding(
                        get: { showDeadlines }, set: { showDeadlines = $0; deadlineAlerts.refresh() }
                    )).tint(NanoMuseTones.action)
                    if showDeadlines {
                        Toggle(AppLocalized("Notify me on goal deadlines"), isOn: Binding(
                            get: { notifyDeadlines },
                            set: { enabled in
                                notifyDeadlines = enabled
                                if enabled { NanoMuseScheduler.shared.requestNotificationPermission() }
                                deadlineAlerts.refresh()
                            }
                        )).tint(NanoMuseTones.action)
                        if notifyDeadlines && deadlineAlerts.denied {
                            Button(AppLocalized("Open Settings")) {
                                if let url = URL(string: UIApplication.openSettingsURLString) { openURL(url) }
                            }
                        }
                    }
                } footer: {
                    if showDeadlines {
                        Text(AppLocalized("At 09:00 on the due date for goals without scheduled check-ins."))
                    }
                }
                Section {
                    Toggle(AppLocalized("Message me in my main chat"), isOn: Binding(
                        get: { chatOutreach }, set: { NanoMuseChatOutreach.shared.setEnabled($0) }
                    )).tint(NanoMuseTones.action)
                } footer: {
                    Text(AppLocalized("Between 09:00 and 20:00, nanoMuse can ask about a goal due today or a new commitment you mentioned in your main chat. You can turn these check-ins off here."))
                }
                Section {
                    NavigationLink(AppLocalized("Public sources")) { NanoMusePublicWatchSettings() }
                    NavigationLink(AppLocalized("Calendar changes in chat")) { NanoMuseCalendarWatchSettings() }
                }
                Section {
                    Toggle(AppLocalized("Prepare from my chats"), isOn: Binding(get: { useChat }, set: { NanoMuseFeedChatIndex.setEnabled($0); useChat = $0 }))
                        .tint(NanoMuseTones.action)
                        .onReceive(NotificationCenter.default.publisher(for: .nmFeedChatChanged)) { _ in useChat = NanoMuseFeedChatIndex.enabled }
                } footer: {
                    Text(AppLocalized("Use new messages you send in unlocked chats with memory on to prepare for upcoming commitments. Turning this off removes their cards."))
                }
                Section {
                    TextEditor(text: $text).frame(minHeight: 90)
                    if saveFailed {
                        Text(AppLocalized("Could not save your feed settings.")).font(.footnote).foregroundStyle(.secondary)
                    }
                } header: {
                    Text(AppLocalized("What the feed is about"))
                } footer: {
                    Text(AppLocalized("Enter a topic, such as getting ready for a bike ride, then tap “Write it now” for a checklist. The daily routine looks for related goals and recent notes."))
                }
                Section {
                    if let r = routine {
                        Toggle(AppLocalized("Write it every day"), isOn: Binding(get: { r.enabled }, set: { NanoMuseFeedFlow.setEnabled($0) }))
                            .tint(NanoMuseTones.action)
                        DatePicker(AppLocalized("Time"), selection: $time, displayedComponents: .hourAndMinute)
                            .nmOnChange(of: time) { t in
                                let c = Calendar.current.dateComponents([.hour, .minute], from: t)
                                NanoMuseFeedFlow.setTime(hour: c.hour ?? NanoMuseFeedFlow.defaultHour, minute: c.minute ?? 0)
                            }
                        if let last = r.runs.first {
                            Text(String(format: last.ok ? AppLocalized("last run %@") : AppLocalized("last run %@, failed"), NanoMuseDay.relative(last.at)))
                                .font(.footnote).foregroundStyle(.secondary)
                        }
                    } else {
                        Text(AppLocalized("Add a model first; the feed is written by your agent."))
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                    Button {
                        save(writeNow: true)
                    } label: {
                        if NanoMuseFeedFlow.generating {
                            HStack(spacing: 8) { ProgressView().controlSize(.small); Text(AppLocalized("Writing…")) }
                        } else {
                            Text(AppLocalized("Write it now"))
                        }
                    }
                    .disabled(!NanoMuseFeedFlow.hasModel || NanoMuseFeedFlow.generating)
                    if let sid = NanoMuseFeedFlow.sessionId {
                        Button(AppLocalized("Open the feed's conversation")) {
                            dismiss()
                            onOpenSession(sid)
                        }
                    }
                } header: {
                    Text(AppLocalized("Routine"))
                } footer: {
                    Text(AppLocalized("On the iPhone the feed is written when the app is open; at the set time the phone reminds you to open it. Nothing runs while the app is asleep."))
                }
            }
            .navigationTitle(AppLocalized("Feed"))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button(AppLocalized("Cancel")) { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button(AppLocalized("Save")) { save(writeNow: false) }
                }
            }
            .onAppear {
                guard editingEpoch == nil else { return }
                editingEpoch = NanoMuseFeedWriter.accountEpoch
                text = store.preferences
                var c = DateComponents()
                c.hour = routine?.hour ?? NanoMuseFeedFlow.defaultHour
                c.minute = routine?.minute ?? NanoMuseFeedFlow.defaultMinute
                time = Calendar.current.date(from: c) ?? Date()
            }
        }
    }
}

/// A persisted `nanomuse-feed` fence in the chat: "Added to your feed".
struct NanoMuseFeedFenceCard: View {
    var object: [String: Any]
    var body: some View {
        let title = object["title"] as? String ?? ""
        let emoji = (object["emoji"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? NanoMusePost.defaultEmoji(object["type"] as? String ?? "note")
        HStack(spacing: 10) {
            Text(emoji)
            VStack(alignment: .leading, spacing: 2) {
                Text(AppLocalized("Added to your feed")).font(.caption).foregroundStyle(.secondary)
                Text(title).font(.subheadline.weight(.semibold)).lineLimit(2)
            }
            Spacer(minLength: 0)
            Button(AppLocalized("Open")) { NotificationCenter.default.post(name: .nanoMuseOpenRoom, object: "feed") }
                .font(.footnote.weight(.medium))
                .tint(NanoMuseTones.action)
        }
        .padding(12)
        .background(NanoMuseTones.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
    }
}

extension Notification.Name {
    /// Switch the Muse shell to a room: object is "feed" | "goals" | "ideas" | "library".
    static let nanoMuseOpenRoom = Notification.Name("nanoMuse.openRoom")
}
