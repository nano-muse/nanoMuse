//
//  NanoMuseDocsSync.swift
//  nanoMuse
//
//  Multi-device sync for living Markdown documents (`SOUL.md` body, `USER.md`,
//  `GLOBAL.md` <-> `memory`) via nanoMuse Cloud `/v1/me/docs` and Hub
//  `{"type": "docs"}` frames.
//

import CryptoKit
import Foundation

@MainActor
final class NanoMuseDocsSync {
    static let shared = NanoMuseDocsSync()

    private enum Keys {
        static let sinceRev = "nanomuse.docs.since_rev"
        static func rev(_ name: String) -> String { "nanomuse.docs.rev.\(name)" }
        static func hash(_ name: String) -> String { "nanomuse.docs.hash.\(name)" }
        static func tooLargeHash(_ name: String) -> String { "nanomuse.docs.too_large.\(name)" }
    }

    private static let syncedNames = ["soul", "user", "memory"]
    private static let pushDelayNs: UInt64 = 1_800_000_000

    private var applying = false
    private var unsupported = false
    private var pulls = NanoMusePullQueue()
    private var pendingPushes: [String: Task<Void, Never>] = [:]
    private var soulObserver: NSObjectProtocol?
    private var memoryObserver: NSObjectProtocol?

    private var who: String { NanoMuseAccountData.shared.current }

    private init() {}

    func start() {
        if soulObserver == nil {
            soulObserver = NotificationCenter.default.addObserver(forName: .soulMdChanged, object: nil, queue: .main) { [weak self] note in
                if (note.userInfo?["fromSync"] as? Bool) == true { return }
                MainActor.assumeIsolated {
                    guard let self, !self.applying else { return }
                    self.changed("soul")
                }
            }
        }
        if memoryObserver == nil {
            memoryObserver = NotificationCenter.default.addObserver(forName: .memoryFilesDidChange, object: nil, queue: .main) { [weak self] note in
                if (note.userInfo?["fromSync"] as? Bool) == true { return }
                MainActor.assumeIsolated {
                    guard let self, !self.applying else { return }
                    self.changed("user")
                    self.changed("memory")
                }
            }
        }
        pull()
    }

    func forget() {
        pulls.forget()
        for (_, task) in pendingPushes { task.cancel() }
        pendingPushes.removeAll()
        unsupported = false
        let defaults = UserDefaults.standard
        defaults.removeObject(forKey: Keys.sinceRev)
        for name in Self.syncedNames {
            defaults.removeObject(forKey: Keys.rev(name))
            defaults.removeObject(forKey: Keys.hash(name))
            defaults.removeObject(forKey: Keys.tooLargeHash(name))
        }
    }

    func onHubFrame(_ frame: [String: Any]) {
        let device = (frame["device"] as? String) ?? ""
        if !device.isEmpty && device == NanoMuseHub.shared.deviceId { return }
        let rev = (frame["rev"] as? Int) ?? Int((frame["rev"] as? Double) ?? 0)
        if rev > 0 && rev <= UserDefaults.standard.integer(forKey: Keys.sinceRev) { return }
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

    func changed(_ docName: String) {
        guard !applying, !unsupported, NanoMuseCloud.isSignedIn, Self.syncedNames.contains(docName) else { return }
        pendingPushes[docName]?.cancel()
        let accountKey = who
        pendingPushes[docName] = Task { @MainActor in
            try? await Task.sleep(nanoseconds: Self.pushDelayNs)
            guard !Task.isCancelled, self.who == accountKey else { return }
            self.pendingPushes.removeValue(forKey: docName)
            await self.pushDoc(docName, expectedAccount: accountKey)
        }
    }

    private func syncAll(expectedAccount: String) async {
        guard who == expectedAccount else { return }
        let pulled = await pullDocs(force: true, expectedAccount: expectedAccount)
        guard pulled, who == expectedAccount else { return }
        let defaults = UserDefaults.standard
        for name in Self.syncedNames {
            guard who == expectedAccount else { return }
            let local = readLocal(name)
            if local.untouched || local.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { continue }
            let hash = Self.sha256Hex(local.text)
            if defaults.string(forKey: Keys.hash(name)) == hash && defaults.integer(forKey: Keys.rev(name)) > 0 { continue }
            await pushDoc(name, expectedAccount: expectedAccount)
        }
    }

    private func pullDocs(force: Bool, expectedAccount: String) async -> Bool {
        let defaults = UserDefaults.standard
        let since = force ? 0 : defaults.integer(forKey: Keys.sinceRev)
        let reply: [String: Any]
        do {
            reply = try await NanoMuseCloud.docs(sinceRev: since, meta: false)
        } catch let error as NanoMuseCloudError where error.status == 404 || error.status == 405 {
            guard who == expectedAccount else { return false }
            unsupported = true
            return false
        } catch {
            return false
        }
        guard who == expectedAccount else { return false }
        let rev = (reply["rev"] as? Int) ?? Int((reply["rev"] as? Double) ?? 0)
        if rev > defaults.integer(forKey: Keys.sinceRev) {
            defaults.set(rev, forKey: Keys.sinceRev)
        }
        guard let list = reply["docs"] as? [[String: Any]] else { return true }
        for item in list {
            guard let name = item["name"] as? String,
                  Self.syncedNames.contains(name),
                  let remoteText = item["content"] as? String else { continue }
            let remoteRev = (item["rev"] as? Int) ?? Int((item["rev"] as? Double) ?? 0)
            let remoteSha = (item["sha256"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? Self.sha256Hex(remoteText)
            let remoteTs = (item["updated_at"] as? Double) ?? Double((item["updated_at"] as? Int) ?? 0)
            defaults.set(remoteRev, forKey: Keys.rev(name))

            let local = readLocal(name)
            let localHash = local.untouched ? "" : Self.sha256Hex(local.text)
            if localHash == remoteSha {
                defaults.set(remoteSha, forKey: Keys.hash(name))
                continue
            }
            let lastSyncedHash = defaults.string(forKey: Keys.hash(name)) ?? ""
            if name == "memory" && !local.untouched && !local.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && lastSyncedHash != localHash {
                let merged = Self.mergeMemoryMarkdown(local: local.text, remote: remoteText)
                writeLocal("memory", merged)
                defaults.set(remoteSha, forKey: Keys.hash("memory"))
                continue
            }
            if !local.untouched && local.updatedAt > remoteTs && (lastSyncedHash.isEmpty || lastSyncedHash != localHash) {
                // Newer unsynced local edit (first sync or offline edit): let syncAll push it against remoteRev.
                continue
            }
            writeLocal(name, remoteText)
            let written = readLocal(name).text
            defaults.set(Self.sha256Hex(written), forKey: Keys.hash(name))
        }
        return true
    }

    private func pushDoc(_ name: String, expectedAccount: String) async {
        guard !unsupported, NanoMuseCloud.isSignedIn, who == expectedAccount else { return }
        let local = readLocal(name)
        if local.untouched || local.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return }
        let defaults = UserDefaults.standard
        let hash = Self.sha256Hex(local.text)
        let savedRev = defaults.object(forKey: Keys.rev(name)) as? Int
        if defaults.string(forKey: Keys.hash(name)) == hash, let r = savedRev, r > 0 { return }
        if defaults.string(forKey: Keys.tooLargeHash(name)) == hash { return }

        do {
            let saved = try await NanoMuseCloud.putDoc(name, content: local.text, device: NanoMuseHub.shared.deviceId, baseRev: savedRev)
            guard who == expectedAccount else { return }
            defaults.removeObject(forKey: Keys.tooLargeHash(name))
            recordSaved(name, saved: saved, fallbackHash: hash)
        } catch let error as NanoMuseCloudError where error.status == 404 || error.status == 405 {
            guard who == expectedAccount else { return }
            unsupported = true
        } catch let error as NanoMuseCloudError where error.status == 413 || error.code == "too_large" {
            guard who == expectedAccount else { return }
            defaults.set(hash, forKey: Keys.tooLargeHash(name))
            return
        } catch let error as NanoMuseCloudError where error.status == 400 && error.code == "no_secrets_in_docs" {
            return
        } catch let error as NanoMuseCloudError where error.status == 409 && error.code == "doc_conflict" {
            guard who == expectedAccount, let remote = error.currentDoc else { return }
            defaults.set(remote.rev, forKey: Keys.rev(name))
            if remote.rev > defaults.integer(forKey: Keys.sinceRev) { defaults.set(remote.rev, forKey: Keys.sinceRev) }
            if name == "memory" {
                let merged = Self.mergeMemoryMarkdown(local: local.text, remote: remote.content)
                writeLocal("memory", merged)
                if let saved = try? await NanoMuseCloud.putDoc("memory", content: merged, device: NanoMuseHub.shared.deviceId, baseRev: remote.rev),
                   who == expectedAccount {
                    recordSaved("memory", saved: saved, fallbackHash: Self.sha256Hex(merged))
                }
            } else if remote.updatedAt >= local.updatedAt {
                writeLocal(name, remote.content)
                let written = readLocal(name).text
                defaults.set(Self.sha256Hex(written), forKey: Keys.hash(name))
            } else if let saved = try? await NanoMuseCloud.putDoc(name, content: local.text, device: NanoMuseHub.shared.deviceId, baseRev: remote.rev),
                      who == expectedAccount {
                recordSaved(name, saved: saved, fallbackHash: hash)
            }
        } catch {
            return
        }
    }

    private func recordSaved(_ name: String, saved: [String: Any], fallbackHash: String) {
        let defaults = UserDefaults.standard
        let rev = (saved["rev"] as? Int) ?? Int((saved["rev"] as? Double) ?? 0)
        let sha = (saved["sha256"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? fallbackHash
        defaults.set(rev, forKey: Keys.rev(name))
        defaults.set(sha, forKey: Keys.hash(name))
        if rev > defaults.integer(forKey: Keys.sinceRev) {
            defaults.set(rev, forKey: Keys.sinceRev)
        }
    }

    private struct LocalDoc {
        let text: String
        let updatedAt: Double
        let untouched: Bool
    }

    private func readLocal(_ name: String) -> LocalDoc {
        switch name {
        case "soul":
            let url = SoulStore.fileURL
            guard FileManager.default.fileExists(atPath: url.path),
                  let parsed = SoulStore.load() else {
                return LocalDoc(text: "", updatedAt: 0, untouched: true)
            }
            let body = parsed.body.replacingOccurrences(of: "\r\n", with: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            let defaultBody = SoulMDParser.parse(SoulStore.defaultContent).body.trimmingCharacters(in: .whitespacesAndNewlines)
            let untouched = body.isEmpty || body == defaultBody
            let mtime = ((try? FileManager.default.attributesOfItem(atPath: url.path)[.modificationDate]) as? Date)?.timeIntervalSince1970 ?? 0
            return LocalDoc(text: body.isEmpty ? "" : "\(body)\n", updatedAt: mtime, untouched: untouched)
        case "user":
            return readPlainFile(NanoMuseSystemFile.user.url)
        case "memory":
            return readPlainFile(NanoMuseSystemFile.memory.url)
        default:
            return LocalDoc(text: "", updatedAt: 0, untouched: true)
        }
    }

    private func readPlainFile(_ url: URL) -> LocalDoc {
        guard FileManager.default.fileExists(atPath: url.path),
              let raw = try? String(contentsOf: url, encoding: .utf8) else {
            return LocalDoc(text: "", updatedAt: 0, untouched: true)
        }
        let norm = raw.replacingOccurrences(of: "\r\n", with: "\n")
        let mtime = ((try? FileManager.default.attributesOfItem(atPath: url.path)[.modificationDate]) as? Date)?.timeIntervalSince1970 ?? 0
        return LocalDoc(text: norm, updatedAt: mtime, untouched: norm.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
    }

    private func writeLocal(_ name: String, _ text: String) {
        let norm = text.replacingOccurrences(of: "\r\n", with: "\n")
        applying = true
        defer { applying = false }
        switch name {
        case "soul":
            var file = SoulStore.load() ?? SoulMDParser.parse(SoulStore.defaultContent)
            file.body = norm.trimmingCharacters(in: .whitespacesAndNewlines)
            try? SoulStore.save(file)
        case "user":
            let url = NanoMuseSystemFile.user.url
            try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try? norm.write(to: url, atomically: true, encoding: .utf8)
            NotificationCenter.default.post(name: .memoryFilesDidChange, object: nil, userInfo: ["fromSync": true])
        case "memory":
            let url = NanoMuseSystemFile.memory.url
            try? FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try? norm.write(to: url, atomically: true, encoding: .utf8)
            NotificationCenter.default.post(name: .memoryFilesDidChange, object: nil, userInfo: ["fromSync": true])
        default:
            break
        }
    }

    private static func sha256Hex(_ text: String) -> String {
        let digest = SHA256.hash(data: Data(text.utf8))
        return digest.map { String(format: "%02x", $0) }.joined()
    }

    private static func mergeMemoryMarkdown(local: String, remote: String) -> String {
        let remoteNorm = remote.replacingOccurrences(of: "\r\n", with: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        let localNorm = local.replacingOccurrences(of: "\r\n", with: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
        if remoteNorm.isEmpty { return localNorm.isEmpty ? "" : "\(localNorm)\n" }
        if localNorm.isEmpty || localNorm == remoteNorm { return "\(remoteNorm)\n" }

        let bulletRegex = try? NSRegularExpression(pattern: "^\\s*(?:[-*•]|\\d+[.)])\\s+(.*)$")
        func extractBody(_ line: String) -> (isBullet: Bool, body: String) {
            let ns = line as NSString
            if let match = bulletRegex?.firstMatch(in: line, range: NSRange(location: 0, length: ns.length)),
               match.numberOfRanges > 1 {
                return (true, ns.substring(with: match.range(at: 1)))
            }
            return (false, line)
        }
        func normKey(_ line: String) -> String {
            let body = extractBody(line).body.trimmingCharacters(in: .whitespacesAndNewlines)
            return body.components(separatedBy: .whitespacesAndNewlines).filter { !$0.isEmpty }.joined(separator: " ").lowercased()
        }

        var seen = Set<String>()
        for line in remoteNorm.components(separatedBy: "\n") where !line.trimmingCharacters(in: .whitespaces).isEmpty {
            seen.insert(normKey(line))
        }
        var additions: [String] = []
        for raw in localNorm.components(separatedBy: "\n") {
            let stripped = raw.trimmingCharacters(in: .whitespaces)
            if stripped.isEmpty || stripped.hasPrefix("#") || stripped.hasPrefix("<!--") { continue }
            let key = normKey(stripped)
            if !key.isEmpty && !seen.contains(key) {
                seen.insert(key)
                let (isBullet, _) = extractBody(stripped)
                additions.append(isBullet ? stripped : "- \(stripped)")
            }
        }
        if additions.isEmpty { return "\(remoteNorm)\n" }
        return "\(remoteNorm)\n\(additions.joined(separator: "\n"))\n"
    }
}
