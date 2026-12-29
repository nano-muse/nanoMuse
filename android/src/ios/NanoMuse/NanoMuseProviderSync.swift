//
//  NanoMuseProviderSync.swift
//  nanoMuse
//
//  Multi-device sync for own-key API providers via nanoMuse Cloud `/v1/me/providers`
//  and Hub `{"type": "providers"}` frames.
//
//  Security & scope:
//  - API keys stay locally ONLY in Keychain (`ProviderKeychainHelper`) and remotely ONLY
//    inside AES-256-GCM ciphertext on nanoMuse Cloud. UserDefaults stores only non-secret
//    sync revisions, payload fingerprints, and instance<->syncId links.
//  - Excludes nanoMuse Cloud itself, OAuth/device-code providers, and local loopback URLs
//    (`localhost`, `127.0.0.0/8`, `::1`, `0.0.0.0`, `*.localhost`).
//  - Degrades quietly (`unsupported = true`) on older relays returning 404/405.
//

import CryptoKit
import Foundation

@MainActor
final class NanoMuseProviderSync: ObservableObject {
    static let shared = NanoMuseProviderSync()

    @Published private(set) var enabled: Bool = true
    @Published private(set) var count: Int = 0
    @Published private(set) var unsupported: Bool = false
    @Published private(set) var lastError: String?

    private enum Keys {
        static let sinceRev = "nanomuse.psync.since_rev"
        static let enabled = "nanomuse.psync.enabled"
        static let count = "nanomuse.psync.count"
        static let trackedSyncIds = "nanomuse.psync.tracked_ids"
        static func rev(_ syncId: String) -> String { "nanomuse.psync.rev.\(syncId)" }
        static func hash(_ syncId: String) -> String { "nanomuse.psync.hash.\(syncId)" }
        static func inst(_ syncId: String) -> String { "nanomuse.psync.inst.\(syncId)" }
        static func sync(_ instanceId: String) -> String { "nanomuse.psync.sync.\(instanceId)" }
    }

    private static let pushDelayNs: UInt64 = 800_000_000
    private static let maxModels = 200

    private var applying = false
    private var pulls = NanoMusePullQueue()
    private var pendingPushes: [String: Task<Void, Never>] = [:]

    private var who: String { NanoMuseAccountData.shared.current }

    private init() {
        let defaults = UserDefaults.standard
        if defaults.object(forKey: Keys.enabled) != nil {
            enabled = defaults.bool(forKey: Keys.enabled)
        }
        count = defaults.integer(forKey: Keys.count)
    }

    func start() {
        pull()
    }

    func forget() {
        pulls.forget()
        for (_, task) in pendingPushes { task.cancel() }
        pendingPushes.removeAll()
        unsupported = false
        enabled = true
        count = 0
        lastError = nil
        let defaults = UserDefaults.standard
        let tracked = defaults.stringArray(forKey: Keys.trackedSyncIds) ?? []
        for sid in tracked {
            if let instId = defaults.string(forKey: Keys.inst(sid)) {
                defaults.removeObject(forKey: Keys.sync(instId))
            }
            defaults.removeObject(forKey: Keys.rev(sid))
            defaults.removeObject(forKey: Keys.hash(sid))
            defaults.removeObject(forKey: Keys.inst(sid))
        }
        defaults.removeObject(forKey: Keys.trackedSyncIds)
        defaults.removeObject(forKey: Keys.sinceRev)
        defaults.removeObject(forKey: Keys.enabled)
        defaults.removeObject(forKey: Keys.count)
    }

    func onHubFrame(_ frame: [String: Any]) {
        let device = (frame["device"] as? String) ?? ""
        if !device.isEmpty && device == NanoMuseHub.shared.deviceId { return }
        let rev = Self.intValue(frame["rev"])
        let defaults = UserDefaults.standard
        if let nextEnabled = frame["enabled"] as? Bool {
            enabled = nextEnabled
            defaults.set(nextEnabled, forKey: Keys.enabled)
            if !nextEnabled {
                count = 0
                defaults.set(0, forKey: Keys.count)
                if rev > defaults.integer(forKey: Keys.sinceRev) {
                    defaults.set(rev, forKey: Keys.sinceRev)
                }
                clearTrackingKeys()
                return
            }
        }
        if rev > 0 && rev <= defaults.integer(forKey: Keys.sinceRev) { return }
        pull()
    }

    func pull() {
        guard !unsupported, NanoMuseCloud.isSignedIn else { return }
        let accountKey = who
        guard pulls.begin(for: accountKey) else { return }
        Task { @MainActor [self] in
            defer { if pulls.finish(for: who) { pull() } }
            guard who == accountKey, NanoMuseCloud.isSignedIn else { return }
            await syncAll(expectedAccount: accountKey)
        }
    }

    func changed(_ instanceId: String) {
        guard !applying, !unsupported, enabled, NanoMuseCloud.isSignedIn else { return }
        if instanceId == NanoMuseCloud.instance?.id { return }
        pendingPushes[instanceId]?.cancel()
        let accountKey = who
        pendingPushes[instanceId] = Task { @MainActor in
            try? await Task.sleep(nanoseconds: Self.pushDelayNs)
            guard !Task.isCancelled, self.who == accountKey else { return }
            self.pendingPushes.removeValue(forKey: instanceId)
            await self.pushInstance(instanceId, expectedAccount: accountKey)
        }
    }

    func removed(_ instanceId: String, snapshot: ProviderInstance? = nil) {
        guard !applying, !unsupported, enabled, NanoMuseCloud.isSignedIn else { return }
        if instanceId == NanoMuseCloud.instance?.id { return }
        pendingPushes[instanceId]?.cancel()
        pendingPushes.removeValue(forKey: instanceId)
        let defaults = UserDefaults.standard
        let syncId = defaults.string(forKey: Keys.sync(instanceId))
            ?? snapshot.flatMap { computeSyncId(for: $0) }
        guard let syncId, !syncId.isEmpty else { return }
        let accountKey = who
        Task { @MainActor in
            await self.pushDeleted(instanceId: instanceId, syncId: syncId, expectedAccount: accountKey)
        }
    }

    func refreshState() async {
        guard NanoMuseCloud.isSignedIn else { return }
        lastError = nil
        _ = await pullProviders(force: unsupported, expectedAccount: who)
    }

    func setEnabled(_ on: Bool) async {
        guard NanoMuseCloud.isSignedIn else { return }
        lastError = nil
        let accountKey = who
        do {
            let reply = try await NanoMuseCloud.setProvidersSyncEnabled(on, device: NanoMuseHub.shared.deviceId)
            guard who == accountKey else { return }
            unsupported = false
            let nextEnabled = (reply["enabled"] as? Bool) ?? on
            let nextCount = Self.intValue(reply["count"])
            let nextRev = Self.intValue(reply["rev"])
            let defaults = UserDefaults.standard
            defaults.set(nextEnabled, forKey: Keys.enabled)
            defaults.set(nextCount, forKey: Keys.count)
            if nextRev > defaults.integer(forKey: Keys.sinceRev) {
                defaults.set(nextRev, forKey: Keys.sinceRev)
            }
            if !nextEnabled { clearTrackingKeys() }
            enabled = nextEnabled
            count = nextCount
            if nextEnabled {
                await syncAll(expectedAccount: accountKey)
            }
        } catch let error as NanoMuseCloudError where error.status == 404 || error.status == 405 {
            guard who == accountKey else { return }
            unsupported = true
        } catch {
            guard who == accountKey else { return }
            lastError = NanoMuseCloud.describe(error)
        }
    }

    func deleteSynced() async {
        guard NanoMuseCloud.isSignedIn else { return }
        lastError = nil
        let accountKey = who
        do {
            let reply = try await NanoMuseCloud.wipeSyncedProviders(device: NanoMuseHub.shared.deviceId)
            guard who == accountKey else { return }
            unsupported = false
            let nextEnabled = (reply["enabled"] as? Bool) ?? enabled
            let nextRev = Self.intValue(reply["rev"])
            let defaults = UserDefaults.standard
            defaults.set(nextEnabled, forKey: Keys.enabled)
            defaults.set(0, forKey: Keys.count)
            if nextRev > defaults.integer(forKey: Keys.sinceRev) {
                defaults.set(nextRev, forKey: Keys.sinceRev)
            }
            clearTrackingKeys()
            // Snapshot current local fingerprints so routine foreground pulls do not silently
            // re-upload providers the user just removed from nanoMuse Cloud.
            for entry in collectSyncable() {
                rememberLink(syncId: entry.syncId, instanceId: entry.instance.id)
                defaults.set(entry.fingerprint, forKey: Keys.hash(entry.syncId))
            }
            enabled = nextEnabled
            count = 0
        } catch let error as NanoMuseCloudError where error.status == 404 || error.status == 405 {
            guard who == accountKey else { return }
            unsupported = true
        } catch {
            guard who == accountKey else { return }
            lastError = NanoMuseCloud.describe(error)
        }
    }

    // MARK: - Core Sync

    private func syncAll(expectedAccount: String) async {
        guard who == expectedAccount else { return }
        let pulled = await pullProviders(force: true, expectedAccount: expectedAccount)
        guard pulled, enabled, who == expectedAccount else { return }
        for entry in collectSyncable() {
            guard enabled, who == expectedAccount else { return }
            await pushEntry(entry, expectedAccount: expectedAccount)
        }
    }

    private func pullProviders(force: Bool, expectedAccount: String) async -> Bool {
        let defaults = UserDefaults.standard
        let since = force ? 0 : defaults.integer(forKey: Keys.sinceRev)
        let enabledAtStart = enabled
        let reply: [String: Any]
        do {
            reply = try await NanoMuseCloud.providers(sinceRev: since)
        } catch let error as NanoMuseCloudError where error.status == 404 || error.status == 405 {
            guard who == expectedAccount else { return false }
            unsupported = true
            return false
        } catch {
            guard who == expectedAccount else { return false }
            lastError = NanoMuseCloud.describe(error)
            return false
        }
        // A hub notification may have switched sync off in flight. Rev can reset on disable.
        guard who == expectedAccount, enabled == enabledAtStart else { return false }
        unsupported = false
        let remoteEnabled = (reply["enabled"] as? Bool) ?? true
        let remoteRev = Self.intValue(reply["rev"])
        let remoteCount = Self.intValue(reply["count"])
        defaults.set(remoteEnabled, forKey: Keys.enabled)
        defaults.set(remoteCount, forKey: Keys.count)
        if force || !remoteEnabled || remoteRev > since {
            defaults.set(remoteRev, forKey: Keys.sinceRev)
        }
        if !remoteEnabled { clearTrackingKeys() }
        enabled = remoteEnabled
        count = remoteCount
        guard remoteEnabled else { return true }

        let store = ProviderConfigStore.shared
        let localBySyncId = Dictionary(uniqueKeysWithValues: collectSyncable().map { ($0.syncId, $0) })

        guard let items = reply["providers"] as? [[String: Any]] else { return true }
        for item in items {
            guard let syncId = (item["id"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines),
                  !syncId.isEmpty else { continue }
            let itemRev = Self.intValue(item["rev"])
            let knownRev = defaults.integer(forKey: Keys.rev(syncId))
            if itemRev <= knownRev && knownRev > 0 { continue }

            let deleted = (item["deleted"] as? Bool) ?? false
            let remoteTs = Self.doubleValue(item["updated_at"])
            defaults.set(itemRev, forKey: Keys.rev(syncId))
            trackSyncId(syncId)

            if deleted {
                defaults.removeObject(forKey: Keys.hash(syncId))
                let localInstId = defaults.string(forKey: Keys.inst(syncId)) ?? localBySyncId[syncId]?.instance.id
                if let localInstId,
                   localInstId != NanoMuseCloud.instance?.id,
                   let existing = store.config.instances.first(where: { $0.id == localInstId }),
                   (since > 0 || knownRev > 0 || existing.createdAt.timeIntervalSince1970 <= remoteTs) {
                    applying = true
                    store.removeInstance(existing.id)
                    applying = false
                    defaults.removeObject(forKey: Keys.inst(syncId))
                    defaults.removeObject(forKey: Keys.sync(existing.id))
                }
                continue
            }

            let baseURL = ((item["base_url"] as? String) ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
                .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            if baseURL.isEmpty || Self.isLoopbackURL(baseURL) || Self.hasUserinfo(baseURL) { continue }
            let remoteFp = Self.fingerprint(of: item)
            if let existingLocal = localBySyncId[syncId] {
                if existingLocal.fingerprint == remoteFp {
                    rememberLink(syncId: syncId, instanceId: existingLocal.instance.id)
                    defaults.set(remoteFp, forKey: Keys.hash(syncId))
                    continue
                }
                let lastHash = defaults.string(forKey: Keys.hash(syncId)) ?? ""
                if knownRev == 0 && lastHash.isEmpty && existingLocal.instance.createdAt.timeIntervalSince1970 > remoteTs + 5 {
                    continue
                }
            }

            applyRemoteItem(syncId: syncId, item: item, remoteFingerprint: remoteFp)
        }
        return true
    }

    private func applyRemoteItem(syncId: String, item: [String: Any], remoteFingerprint: String) {
        let store = ProviderConfigStore.shared
        let defaults = UserDefaults.standard
        let providerSlug = ((item["provider"] as? String) ?? "custom").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let proto = ((item["protocol"] as? String) ?? "openai").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let baseURL = ((item["base_url"] as? String) ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let appendV1 = (item["append_v1"] as? Bool) ?? baseURL.lowercased().hasSuffix("/v1")
        let apiKey = ((item["api_key"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let rawLabel = ((item["label"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let hostFallback = Self.hostnameOf(baseURL)
        let label = rawLabel.isEmpty ? (hostFallback.isEmpty ? providerSlug : hostFallback) : rawLabel
        let rawUA = ((item["custom_user_agent"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let customUA: String? = rawUA.isEmpty ? nil : rawUA
        let azureMode = (item["azure_mode"] as? Bool) ?? false
        let isEnabled = (item["enabled"] as? Bool) ?? true
        let customModels = (item["custom_models"] as? Bool) ?? false
        let models = ((item["models"] as? [Any]) ?? [])
            .compactMap { ($0 as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }

        let mapping = Self.resolveTargetMapping(providerSlug: providerSlug, protocolName: proto, baseURL: baseURL, appendV1: appendV1)
        let cloudId = NanoMuseCloud.instance?.id
        let linkedId = defaults.string(forKey: Keys.inst(syncId))
        let existing = linkedId
            .flatMap { id in id == cloudId ? nil : store.config.instances.first(where: { $0.id == id }) }
            ?? store.config.instances.first {
                $0.id != cloudId && $0.credentialType == .apiKey && computeSyncId(for: $0) == syncId
            }

        applying = true
        let target: ProviderInstance
        if var current = existing {
            current.label = label
            current.isEnabled = isEnabled
            current.customBaseURL = mapping.customBaseURL
            current.appendV1Suffix = mapping.appendV1Suffix
            current.customUserAgent = customUA
            current.azureMode = azureMode
            store.updateInstance(current)
            if !apiKey.isEmpty { ProviderKeychainHelper.saveAPIKey(apiKey, instanceId: current.id) }
            target = current
        } else {
            let fresh = ProviderInstance(
                id: UUID().uuidString,
                label: label,
                providerType: mapping.providerType,
                credentialType: .apiKey,
                isEnabled: isEnabled,
                customBaseURL: mapping.customBaseURL,
                appendV1Suffix: mapping.appendV1Suffix,
                customUserAgent: customUA,
                azureMode: azureMode
            )
            if !apiKey.isEmpty { ProviderKeychainHelper.saveAPIKey(apiKey, instanceId: fresh.id) }
            store.addInstance(fresh)
            target = fresh
        }
        applying = false

        if !models.isEmpty && NanoMuseElevenLabsVoices.isAccount(target) {
            // Older clients also sent the vendor's preset list. Never turn that list
            // into persistent custom IDs merely because the base URL is nonstandard.
            store.applySyncedVoices(for: target, apiKey: apiKey, ids: models, customModels: customModels)
        } else if !models.isEmpty {
            let existingIds = Set(store.entries(for: target.id).map(\.baseModel.id))
            applying = true
            for modelId in models where !existingIds.contains(modelId) {
                let model = LLMModel(id: modelId, displayName: modelId, provider: target.providerType.rawValue)
                let entry = ModelEntry(
                    providerInstanceId: target.id,
                    model: model,
                    isCustom: customModels || mapping.customBaseURL != nil
                )
                _ = store.addEntry(entry)
            }
            applying = false
        } else if target.isEnabled && store.entries(for: target.id).isEmpty {
            let instanceToRefresh = target
            Task { @MainActor in
                await store.refreshModels(for: instanceToRefresh)
            }
        }

        rememberLink(syncId: syncId, instanceId: target.id)
        defaults.set(remoteFingerprint, forKey: Keys.hash(syncId))
    }

    private func pushInstance(_ instanceId: String, expectedAccount: String) async {
        guard !unsupported, enabled, NanoMuseCloud.isSignedIn, who == expectedAccount else { return }
        guard let inst = ProviderConfigStore.shared.config.instances.first(where: { $0.id == instanceId }),
              let entry = buildSyncEntry(for: inst) else { return }
        await pushEntry(entry, expectedAccount: expectedAccount)
    }

    private func pushEntry(_ entry: LocalSyncEntry, expectedAccount: String) async {
        guard !unsupported, enabled, NanoMuseCloud.isSignedIn, who == expectedAccount else { return }
        let defaults = UserDefaults.standard
        if defaults.string(forKey: Keys.hash(entry.syncId)) == entry.fingerprint { return }
        do {
            let saved = try await NanoMuseCloud.putProvider(entry.syncId, payload: entry.payload, device: NanoMuseHub.shared.deviceId)
            guard who == expectedAccount, enabled else { return }
            let rev = Self.intValue(saved["rev"])
            let changed = (saved["changed"] as? Bool) ?? false
            let wasTracked = defaults.integer(forKey: Keys.rev(entry.syncId)) > 0
                && !(defaults.string(forKey: Keys.hash(entry.syncId)) ?? "").isEmpty
            let nextCount = (changed && !wasTracked) ? count + 1 : count
            rememberLink(syncId: entry.syncId, instanceId: entry.instance.id)
            defaults.set(rev, forKey: Keys.rev(entry.syncId))
            defaults.set(entry.fingerprint, forKey: Keys.hash(entry.syncId))
            defaults.set(nextCount, forKey: Keys.count)
            if rev > defaults.integer(forKey: Keys.sinceRev) {
                defaults.set(rev, forKey: Keys.sinceRev)
            }
            count = nextCount
        } catch let error as NanoMuseCloudError where error.status == 404 || error.status == 405 {
            guard who == expectedAccount else { return }
            unsupported = true
        } catch let error as NanoMuseCloudError where error.status == 409 && error.code == "providers_sync_off" {
            guard who == expectedAccount else { return }
            enabled = false
            count = 0
            defaults.set(false, forKey: Keys.enabled)
            defaults.set(0, forKey: Keys.count)
        } catch let error as NanoMuseCloudError where error.status == 400 && (error.code == "local_url" || error.code == "url_userinfo") {
            return
        } catch {
            return
        }
    }

    private func pushDeleted(instanceId: String, syncId: String, expectedAccount: String) async {
        guard !unsupported, enabled, NanoMuseCloud.isSignedIn, who == expectedAccount else { return }
        let defaults = UserDefaults.standard
        do {
            let saved = try await NanoMuseCloud.deleteSyncedProvider(syncId, device: NanoMuseHub.shared.deviceId)
            guard who == expectedAccount, enabled else { return }
            let rev = Self.intValue(saved["rev"])
            let changed = (saved["changed"] as? Bool) ?? false
            let nextCount = (changed && count > 0) ? count - 1 : count
            defaults.removeObject(forKey: Keys.hash(syncId))
            defaults.removeObject(forKey: Keys.inst(syncId))
            defaults.removeObject(forKey: Keys.sync(instanceId))
            defaults.set(rev, forKey: Keys.rev(syncId))
            defaults.set(nextCount, forKey: Keys.count)
            if rev > defaults.integer(forKey: Keys.sinceRev) {
                defaults.set(rev, forKey: Keys.sinceRev)
            }
            count = nextCount
        } catch let error as NanoMuseCloudError where error.status == 404 || error.status == 405 {
            guard who == expectedAccount else { return }
            unsupported = true
        } catch let error as NanoMuseCloudError where error.status == 409 && error.code == "providers_sync_off" {
            guard who == expectedAccount else { return }
            enabled = false
            count = 0
            defaults.set(false, forKey: Keys.enabled)
            defaults.set(0, forKey: Keys.count)
        } catch {
            return
        }
    }

    // MARK: - Local Extraction & Tracking

    private struct LocalSyncEntry {
        let instance: ProviderInstance
        let syncId: String
        let payload: [String: Any]
        let fingerprint: String
    }

    private func trackSyncId(_ syncId: String) {
        let defaults = UserDefaults.standard
        var tracked = defaults.stringArray(forKey: Keys.trackedSyncIds) ?? []
        if !tracked.contains(syncId) {
            tracked.append(syncId)
            defaults.set(tracked, forKey: Keys.trackedSyncIds)
        }
    }

    private func rememberLink(syncId: String, instanceId: String) {
        let defaults = UserDefaults.standard
        trackSyncId(syncId)
        defaults.set(instanceId, forKey: Keys.inst(syncId))
        defaults.set(syncId, forKey: Keys.sync(instanceId))
    }

    private func clearTrackingKeys() {
        let defaults = UserDefaults.standard
        let tracked = defaults.stringArray(forKey: Keys.trackedSyncIds) ?? []
        for sid in tracked {
            defaults.removeObject(forKey: Keys.rev(sid))
            defaults.removeObject(forKey: Keys.hash(sid))
        }
    }

    private func collectSyncable() -> [LocalSyncEntry] {
        var out: [LocalSyncEntry] = []
        var seen = Set<String>()
        for inst in ProviderConfigStore.shared.config.instances {
            guard let entry = buildSyncEntry(for: inst), !seen.contains(entry.syncId) else { continue }
            seen.insert(entry.syncId)
            out.append(entry)
        }
        return out
    }

    private func effectiveWireBaseURL(for inst: ProviderInstance) -> String {
        if let custom = inst.effectiveCustomBaseURL {
            let trimmed = custom.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            if inst.appendV1Suffix && !trimmed.lowercased().hasSuffix("/v1") {
                switch inst.providerType {
                case .openAI, .openAIResponses, .openRouter, .xAI:
                    return "\(trimmed)/v1"
                default:
                    return trimmed
                }
            }
            return trimmed
        }
        return Self.defaultBaseURLOf(inst.providerType)
    }

    private func computeSyncId(for inst: ProviderInstance) -> String? {
        guard inst.credentialType == .apiKey else { return nil }
        guard inst.providerType != .kimiCode, inst.providerType != .antigravity, inst.providerType != .unsupported else { return nil }
        let baseURL = effectiveWireBaseURL(for: inst)
        guard !baseURL.isEmpty, !Self.isLoopbackURL(baseURL), !Self.hasUserinfo(baseURL) else { return nil }
        let vendor = NanoMuseCatalogue.vendor(for: inst)
        let slug = vendor?.id ?? "custom"
        let official = [vendor?.baseURL, vendor?.baseURLGlobal].compactMap { $0 }.filter { !$0.isEmpty }
        let proto = Self.protocolOf(inst.providerType)
        return Self.canonicalSyncId(provider: slug, protocolName: proto, baseURL: baseURL, officialURLs: official)
    }

    private func buildSyncEntry(for inst: ProviderInstance) -> LocalSyncEntry? {
        if inst.id == NanoMuseCloud.instance?.id { return nil }
        guard inst.credentialType == .apiKey else { return nil }
        guard inst.providerType != .kimiCode, inst.providerType != .antigravity, inst.providerType != .unsupported else { return nil }
        let baseURL = effectiveWireBaseURL(for: inst)
        guard !baseURL.isEmpty, !Self.isLoopbackURL(baseURL), !Self.hasUserinfo(baseURL) else { return nil }
        let apiKey = (ProviderKeychainHelper.loadAPIKey(instanceId: inst.id) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        if apiKey.isEmpty && !inst.allowsEmptyAPIKey { return nil }
        if apiKey.rangeOfCharacter(from: .whitespacesAndNewlines) != nil { return nil }

        let vendor = NanoMuseCatalogue.vendor(for: inst)
        let slug = vendor?.id ?? "custom"
        let official = [vendor?.baseURL, vendor?.baseURLGlobal].compactMap { $0 }.filter { !$0.isEmpty }
        let proto = Self.protocolOf(inst.providerType)
        let savedSync = UserDefaults.standard.string(forKey: Keys.sync(inst.id))
        let syncId = (savedSync?.isEmpty == false)
            ? savedSync!
            : Self.canonicalSyncId(provider: slug, protocolName: proto, baseURL: baseURL, officialURLs: official)

        let entries = Self.syncableEntries(for: inst, entries: ProviderConfigStore.shared.entries(for: inst.id))
        let customEntries = entries.filter(\.isCustom)
        var modelIds: [String] = []
        var seenModels = Set<String>()
        for e in customEntries + entries.filter({ !$0.isCustom }) {
            let mid = e.baseModel.id.trimmingCharacters(in: .whitespacesAndNewlines)
            if !mid.isEmpty && !seenModels.contains(mid) {
                seenModels.insert(mid)
                modelIds.append(mid)
                if modelIds.count >= Self.maxModels { break }
            }
        }
        let customModels = !customEntries.isEmpty
        let capabilities = vendor.map { Array($0.capabilities).sorted() } ?? ["chat", "vision"]
        let appendV1 = inst.effectiveCustomBaseURL != nil ? inst.appendV1Suffix : baseURL.lowercased().hasSuffix("/v1")
        let customUA = inst.effectiveCustomUserAgent ?? ""
        let label = inst.label.trimmingCharacters(in: .whitespacesAndNewlines)
        let payload: [String: Any] = [
            "provider": slug,
            "label": label,
            "protocol": proto,
            "base_url": baseURL,
            "append_v1": appendV1,
            "api_key": apiKey,
            "models": modelIds,
            "custom_models": customModels,
            "capabilities": capabilities,
            "custom_user_agent": customUA,
            "azure_mode": inst.azureMode,
            "enabled": inst.isEnabled,
        ]
        let fp = Self.canonicalFingerprint(
            provider: slug,
            label: label,
            protocolName: proto,
            baseURL: baseURL,
            appendV1: appendV1,
            apiKey: apiKey,
            models: modelIds,
            customModels: customModels,
            capabilities: capabilities,
            customUserAgent: customUA,
            azureMode: inst.azureMode,
            enabled: inst.isEnabled
        )
        return LocalSyncEntry(instance: inst, syncId: syncId, payload: payload, fingerprint: fp)
    }

    // MARK: - Pure Cross-Platform Helpers

    struct TargetMapping: Equatable {
        let providerType: ProviderType
        let customBaseURL: String?
        let appendV1Suffix: Bool
    }

    /// There is one custom_models flag for the whole list. Keep fetched voice catalogues local.
    nonisolated static func syncableEntries(for instance: ProviderInstance, entries: [ModelEntry]) -> [ModelEntry] {
        let manualOnly = NanoMuseElevenLabsVoices.isAccount(instance)
        return entries.filter { !$0.isHidden && (!manualOnly || $0.isCustom) }
    }

    nonisolated static func stripBrackets(_ host: String) -> String {
        if host.hasPrefix("[") && host.hasSuffix("]") {
            return String(host.dropFirst().dropLast())
        }
        return host
    }

    nonisolated static func hasUserinfo(_ urlString: String) -> Bool {
        guard let comps = URLComponents(string: urlString.trimmingCharacters(in: .whitespacesAndNewlines)) else {
            return false
        }
        return !(comps.user ?? "").isEmpty || !(comps.password ?? "").isEmpty
    }

    nonisolated static func hostnameOf(_ urlString: String) -> String {
        guard let url = URL(string: urlString.trimmingCharacters(in: .whitespacesAndNewlines)),
              let host = url.host else { return "" }
        return stripBrackets(host.lowercased())
    }

    nonisolated static func isLoopbackURL(_ urlString: String) -> Bool {
        let trimmed = urlString.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty,
              let url = URL(string: trimmed),
              let scheme = url.scheme?.lowercased(),
              scheme == "http" || scheme == "https" else {
            return true
        }
        let host = stripBrackets((url.host ?? "").lowercased())
        if host.isEmpty { return true }
        if host == "localhost" || host.hasSuffix(".localhost") { return true }
        if host == "::1" || host == "0:0:0:0:0:0:0:1" || host == "0.0.0.0" { return true }
        if host.hasPrefix("127.") || host.hasPrefix("::ffff:127.") { return true }
        return false
    }

    nonisolated static func normalizeBaseURLForId(_ urlString: String) -> String {
        let trimmed = urlString.trimmingCharacters(in: .whitespacesAndNewlines)
            .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard !trimmed.isEmpty,
              let comps = URLComponents(string: trimmed),
              let scheme = comps.scheme?.lowercased(),
              let host = comps.host?.lowercased() else {
            return trimmed.lowercased()
        }
        let isDefaultPort = (scheme == "http" && comps.port == 80) || (scheme == "https" && comps.port == 443)
        let port = (comps.port != nil && !isDefaultPort) ? ":\(comps.port!)" : ""
        var path = comps.path.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        if !path.isEmpty { path = "/\(path)" }
        if path.lowercased().hasSuffix("/v1") {
            path = String(path.dropLast(3)).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            if !path.isEmpty { path = "/\(path)" }
        }
        return "\(scheme)://\(host)\(port)\(path)"
    }

    nonisolated static func isValidSlug(_ slug: String) -> Bool {
        let bytes = Array(slug.utf8)
        guard bytes.count >= 2 && bytes.count <= 64 else { return false }
        let first = bytes[0]
        let firstOk = (first >= 0x61 && first <= 0x7A) || (first >= 0x30 && first <= 0x39)
        guard firstOk else { return false }
        return bytes.allSatisfy { b in
            (b >= 0x61 && b <= 0x7A) || (b >= 0x30 && b <= 0x39) || b == 0x2E || b == 0x5F || b == 0x3A || b == 0x2D
        }
    }

    nonisolated static func canonicalSyncId(
        provider: String,
        protocolName: String,
        baseURL: String,
        officialURLs: [String] = []
    ) -> String {
        let slug = provider.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let norm = normalizeBaseURLForId(baseURL)
        let host = hostnameOf(baseURL)
        if slug != "custom" && isValidSlug(slug) {
            if norm.isEmpty { return slug }
            if officialURLs.isEmpty || (!host.isEmpty && officialURLs.contains(where: { hostnameOf($0) == host })) {
                return slug
            }
        }
        let proto = protocolName.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let effectiveProto = proto.isEmpty ? "openai" : proto
        let seed = "\(effectiveProto)|\(norm.isEmpty ? baseURL.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() : norm)"
        return "custom-\(String(sha256Hex(seed).prefix(12)))"
    }

    nonisolated static func protocolOf(_ providerType: ProviderType) -> String {
        switch providerType {
        case .anthropic: return "anthropic"
        case .gemini: return "gemini"
        case .openAIResponses: return "openai-responses"
        default: return "openai"
        }
    }

    nonisolated static func defaultBaseURLOf(_ providerType: ProviderType) -> String {
        switch providerType {
        case .anthropic: return "https://api.anthropic.com"
        case .gemini: return "https://generativelanguage.googleapis.com/v1beta"
        case .openAI, .openAIResponses: return "https://api.openai.com/v1"
        case .openRouter: return "https://openrouter.ai/api/v1"
        case .xAI: return "https://api.x.ai/v1"
        default: return ""
        }
    }

    nonisolated static func resolveTargetMapping(
        providerSlug: String,
        protocolName: String,
        baseURL: String,
        appendV1: Bool
    ) -> TargetMapping {
        let host = hostnameOf(baseURL)
        let clean = baseURL.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        if providerSlug == "openrouter" && host == "openrouter.ai" {
            return TargetMapping(providerType: .openRouter, customBaseURL: nil, appendV1Suffix: true)
        }
        if providerSlug == "xai" && host == "api.x.ai" {
            return TargetMapping(providerType: .xAI, customBaseURL: nil, appendV1Suffix: true)
        }
        if providerSlug == "anthropic" && host == "api.anthropic.com" {
            return TargetMapping(providerType: .anthropic, customBaseURL: nil, appendV1Suffix: false)
        }
        if providerSlug == "gemini" && host == "generativelanguage.googleapis.com" {
            return TargetMapping(providerType: .gemini, customBaseURL: nil, appendV1Suffix: false)
        }
        if providerSlug == "openai" && host == "api.openai.com" {
            return TargetMapping(
                providerType: protocolName == "openai-responses" ? .openAIResponses : .openAI,
                customBaseURL: nil,
                appendV1Suffix: true
            )
        }
        switch protocolName {
        case "anthropic":
            return TargetMapping(providerType: .anthropic, customBaseURL: clean, appendV1Suffix: appendV1)
        case "gemini":
            return TargetMapping(providerType: .gemini, customBaseURL: clean, appendV1Suffix: appendV1)
        case "openai-responses":
            return TargetMapping(providerType: .openAIResponses, customBaseURL: clean, appendV1Suffix: appendV1)
        default:
            return TargetMapping(providerType: .openAI, customBaseURL: clean, appendV1Suffix: appendV1)
        }
    }

    nonisolated static func fingerprint(of item: [String: Any]) -> String {
        let models = ((item["models"] as? [Any]) ?? [])
            .compactMap { ($0 as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        let caps = ((item["capabilities"] as? [Any]) ?? [])
            .compactMap { ($0 as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
        return canonicalFingerprint(
            provider: ((item["provider"] as? String) ?? "custom").trimmingCharacters(in: .whitespacesAndNewlines).lowercased(),
            label: ((item["label"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines),
            protocolName: ((item["protocol"] as? String) ?? "openai").trimmingCharacters(in: .whitespacesAndNewlines).lowercased(),
            baseURL: ((item["base_url"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(in: CharacterSet(charactersIn: "/")),
            appendV1: (item["append_v1"] as? Bool) ?? false,
            apiKey: ((item["api_key"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines),
            models: models,
            customModels: (item["custom_models"] as? Bool) ?? false,
            capabilities: caps,
            customUserAgent: ((item["custom_user_agent"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines),
            azureMode: (item["azure_mode"] as? Bool) ?? false,
            enabled: (item["enabled"] as? Bool) ?? true
        )
    }

    nonisolated static func canonicalFingerprint(
        provider: String,
        label: String,
        protocolName: String,
        baseURL: String,
        appendV1: Bool,
        apiKey: String,
        models: [String],
        customModels: Bool,
        capabilities: [String],
        customUserAgent: String,
        azureMode: Bool,
        enabled: Bool
    ) -> String {
        let parts: [String] = [
            provider,
            label,
            protocolName,
            baseURL,
            appendV1 ? "true" : "false",
            apiKey,
            models.joined(separator: "\u{1F}"),
            customModels ? "true" : "false",
            capabilities.joined(separator: "\u{1F}"),
            customUserAgent,
            azureMode ? "true" : "false",
            enabled ? "true" : "false",
        ]
        return sha256Hex(parts.joined(separator: "\u{1E}"))
    }

    nonisolated static func sha256Hex(_ text: String) -> String {
        let digest = SHA256.hash(data: Data(text.utf8))
        return digest.map { String(format: "%02x", $0) }.joined()
    }

    private static func intValue(_ raw: Any?) -> Int {
        if let i = raw as? Int { return i }
        if let d = raw as? Double { return Int(d) }
        return 0
    }

    private static func doubleValue(_ raw: Any?) -> Double {
        if let d = raw as? Double { return d }
        if let i = raw as? Int { return Double(i) }
        return 0
    }
}
