import Combine
import Foundation
import SwiftUI

@MainActor
final class NanoMuseAnnouncements: ObservableObject {
    static let shared = NanoMuseAnnouncements()
    @Published private(set) var scope: NanoMuseAnnouncementScope
    @Published private(set) var feed: NanoMuseAnnouncementFeed?
    @Published private(set) var checking = false
    @Published private(set) var failed = false
    private let dismissals = NanoMuseAnnouncementDismissals(defaults: .standard)
    private var observers: Set<AnyCancellable> = []
    private var request: Task<Void, Never>?
    private var lastAttempt: NanoMuseAnnouncementClock?
    private var receivedClock: NanoMuseAnnouncementClock?
    private var requestID = UUID()

    private init() { scope = Self.currentScope }

    private static var currentScope: NanoMuseAnnouncementScope {
        let account = NanoMuseCloud.account
        // Account IDs are already cached. Only an old relay without an ID or hint needs
        // a keychain lookup; reading a public banner should not repeatedly read a key.
        let needsLegacyKey = (account?.id.isEmpty ?? true) && (account?.hint.isEmpty ?? true)
        return NanoMuseAnnouncementScope(relay: NanoMuseCloud.baseURL, account: NanoMuseSync.accountKey(
            id: account?.id, hint: account?.hint, apiKey: needsLegacyKey ? NanoMuseCloud.apiKey : nil
        ))
    }

    func start() {
        guard observers.isEmpty else { return }
        for name in [Notification.Name.nanoMuseAccountSwitched, UserDefaults.didChangeNotification] {
            NotificationCenter.default.publisher(for: name).sink { [weak self] _ in
                Task { @MainActor in self?.refreshIfStale() }
            }.store(in: &observers)
        }
        refreshIfStale()
    }

    func refreshIfStale(force: Bool = false) {
        let current = Self.currentScope
        if current != scope {
            request?.cancel()
            requestID = UUID()
            scope = current
            feed = nil
            failed = false
            checking = false
            lastAttempt = nil
        }
        let uptime = ProcessInfo.processInfo.systemUptime
        let now = Date().timeIntervalSince1970
        let stale = lastAttempt.map { $0.now(localTime: now, uptime: uptime) >= 15 * 60 } ?? true
        guard !checking, force || stale else { return }
        lastAttempt = NanoMuseAnnouncementClock(serverTime: 0, localTime: now, uptime: uptime)
        checking = true
        let id = UUID()
        requestID = id
        request = Task { [weak self] in
            do {
                let result = try await Self.fetch(relay: current.relay)
                guard let self, !Task.isCancelled, self.requestID == id,
                      current == Self.currentScope else { return }
                self.feed = result
                self.receivedClock = NanoMuseAnnouncementClock(
                    serverTime: result.serverTime, localTime: Date().timeIntervalSince1970,
                    uptime: ProcessInfo.processInfo.systemUptime
                )
                self.failed = false
                self.checking = false
            } catch {
                guard let self, !Task.isCancelled, self.requestID == id,
                      current == Self.currentScope else { return }
                // Retain a previously valid response until its notices expire.
                self.failed = true
                self.checking = false
            }
        }
    }

    var active: [NanoMuseAnnouncement] {
        guard scope == Self.currentScope, let feed, let receivedClock else { return [] }
        return feed.active(at: receivedClock.now(
            localTime: Date().timeIntervalSince1970, uptime: ProcessInfo.processInfo.systemUptime
        ))
    }

    var banner: NanoMuseAnnouncement? {
        active.first { !dismissals.contains($0, scope: scope) }
    }

    func dismiss(_ item: NanoMuseAnnouncement) {
        guard scope == Self.currentScope else { return }
        objectWillChange.send()
        dismissals.dismiss(item, scope: scope, at: Date().timeIntervalSince1970)
    }

    nonisolated private static func fetch(relay: String) async throws -> NanoMuseAnnouncementFeed {
        guard let url = URL(string: relay + "/v1/announcements") else {
            throw NanoMuseAnnouncementFeed.InvalidResponse.invalidFields
        }
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = 15
        configuration.timeoutIntervalForResource = 20
        configuration.httpShouldSetCookies = false
        configuration.httpCookieStorage = nil
        configuration.urlCredentialStorage = nil
        let session = URLSession(configuration: configuration)
        defer { session.invalidateAndCancel() }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData)
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        let (bytes, response) = try await session.bytes(for: request)
        guard (response as? HTTPURLResponse)?.statusCode == 200 else {
            throw NanoMuseAnnouncementFeed.InvalidResponse.httpStatus
        }
        guard response.expectedContentLength <= NanoMuseAnnouncementFeed.maximumBytes else {
            throw NanoMuseAnnouncementFeed.InvalidResponse.tooLarge
        }
        var data = Data()
        for try await byte in bytes {
            guard data.count < NanoMuseAnnouncementFeed.maximumBytes else {
                throw NanoMuseAnnouncementFeed.InvalidResponse.tooLarge
            }
            data.append(byte)
        }
        return try NanoMuseAnnouncementFeed.parse(data)
    }
}

struct NanoMuseAnnouncementBanner: View {
    @ObservedObject private var notices = NanoMuseAnnouncements.shared
    @ObservedObject private var lock = SessionLockStore.shared
    @State private var selected: NanoMuseAnnouncement?

    var body: some View {
        TimelineView(.periodic(from: .now, by: 30)) { _ in
            if !lock.appIsLocked, !lock.showPrivacyScreen, let item = notices.banner {
                HStack(alignment: .center, spacing: 4) {
                    Button { selected = item } label: {
                        HStack(spacing: 10) {
                            Image(systemName: "megaphone")
                                .foregroundStyle(NanoMuseTones.action)
                            VStack(alignment: .leading, spacing: 3) {
                                Text(AppLocalized("Official announcement"))
                                    .font(.caption).foregroundStyle(.secondary)
                                Text(verbatim: NanoMuseAnnouncement.localized(item.title, language: NanoMuseLocale.tag))
                                    .font(.subheadline.weight(.medium)).lineLimit(2)
                                    .foregroundStyle(.primary)
                            }
                            Spacer(minLength: 0)
                            Image(systemName: "chevron.right").font(.caption).foregroundStyle(.secondary)
                        }
                        .padding(.leading, 14).padding(.vertical, 10)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    Button { notices.dismiss(item) } label: {
                        Image(systemName: "xmark").font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary).frame(width: 44, height: 44)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(AppLocalized("Dismiss announcement"))
                }
                .background(NanoMuseTones.fill, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                .padding(.horizontal, 12).padding(.bottom, 6)
            }
        }
        .sheet(item: $selected) { item in
            NavigationStack { NanoMuseAnnouncementDetail(item: item, scope: notices.scope) }
        }
        .nmOnChange(of: lock.appIsLocked) { if $0 { selected = nil } }
        .nmOnChange(of: lock.showPrivacyScreen) { if $0 { selected = nil } }
        .nmOnChange(of: notices.scope) { _ in selected = nil }
    }
}

struct NanoMuseAnnouncementsView: View {
    @ObservedObject private var notices = NanoMuseAnnouncements.shared
    @ObservedObject private var lock = SessionLockStore.shared

    var body: some View {
        TimelineView(.periodic(from: .now, by: 30)) { _ in
            Group {
                if lock.appIsLocked || lock.showPrivacyScreen {
                    Color.clear
                } else {
                    List {
                        if notices.failed {
                            Text(AppLocalized("Could not refresh announcements. Try again later."))
                                .foregroundStyle(.secondary)
                        }
                        if notices.active.isEmpty {
                            if notices.checking { ProgressView() }
                            else if !notices.failed {
                                Text(AppLocalized("No current announcements.")).foregroundStyle(.secondary)
                            }
                        }
                        ForEach(notices.active) { item in
                            NavigationLink {
                                NanoMuseAnnouncementDetail(item: item, scope: notices.scope)
                            } label: {
                                VStack(alignment: .leading, spacing: 5) {
                                    Text(verbatim: NanoMuseAnnouncement.localized(item.title, language: NanoMuseLocale.tag))
                                    Text(Date(timeIntervalSince1970: item.publishedAt), style: .date)
                                        .font(.caption).foregroundStyle(.secondary)
                                }
                            }
                        }
                    }
                    .listStyle(.insetGrouped)
                }
            }
        }
        .navigationTitle(AppLocalized("Announcements"))
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .navigationBarTrailing) {
                Button { notices.refreshIfStale(force: true) } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .accessibilityLabel(AppLocalized("Refresh"))
                .disabled(notices.checking || lock.appIsLocked || lock.showPrivacyScreen)
            }
        }
        .onAppear { notices.refreshIfStale() }
    }
}

private struct NanoMuseAnnouncementDetail: View {
    let item: NanoMuseAnnouncement
    let scope: NanoMuseAnnouncementScope
    @ObservedObject private var notices = NanoMuseAnnouncements.shared
    @ObservedObject private var lock = SessionLockStore.shared
    @Environment(\.dismiss) private var dismiss
    @Environment(\.openURL) private var openURL

    private var available: Bool {
        !lock.appIsLocked && !lock.showPrivacyScreen && scope == notices.scope
            && notices.active.contains { $0.id == item.id && $0.revision == item.revision }
    }

    var body: some View {
        TimelineView(.periodic(from: .now, by: 30)) { _ in
            ScrollView {
                if available {
                    VStack(alignment: .leading, spacing: 18) {
                        Text(verbatim: NanoMuseAnnouncement.localized(item.title, language: NanoMuseLocale.tag))
                            .font(.title2.weight(.semibold))
                        Text(Date(timeIntervalSince1970: item.publishedAt), style: .date)
                            .font(.caption).foregroundStyle(.secondary)
                        Text(verbatim: NanoMuseAnnouncement.localized(item.body, language: NanoMuseLocale.tag))
                            .textSelection(.enabled)
                        if let action = item.action, let url = NanoMuseAnnouncement.actionURL(action.url) {
                            Button {
                                guard available else { return }
                                openURL(url)
                            } label: {
                                Label {
                                    Text(verbatim: NanoMuseAnnouncement.localized(action.label, language: NanoMuseLocale.tag))
                                } icon: { Image(systemName: "arrow.up.right") }
                            }
                            .buttonStyle(.borderedProminent)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading).padding(20)
                } else if !lock.appIsLocked && !lock.showPrivacyScreen {
                    Text(AppLocalized("This announcement is no longer available."))
                        .foregroundStyle(.secondary).padding(20)
                }
            }
        }
        .navigationTitle(AppLocalized("Official announcement"))
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .confirmationAction) {
                Button(AppLocalized("Done")) { dismiss() }
            }
        }
        .nmOnChange(of: lock.appIsLocked) { if $0 { dismiss() } }
        .nmOnChange(of: lock.showPrivacyScreen) { if $0 { dismiss() } }
        .nmOnChange(of: notices.scope) { _ in dismiss() }
    }
}
