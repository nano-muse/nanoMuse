//
//  NanoMuseCoreFilesExporter.swift
//  nanoMuse
//
//  One-tap offline local ZIP export of core persona/memory/skills/non-secret configs.
//  Works with zero remote backup destinations configured; API keys, OAuth tokens, and
//  MCP header/env secrets are never written.
//

import Foundation

enum NanoMuseCoreFilesExporter {
    struct ExportResult: Sendable {
        let fileURL: URL
        let fileCount: Int
        let totalBytes: Int64
    }

    private static let maxSkillFileBytes: Int64 = 25 * 1024 * 1024
    private static let redactObjectKeys: Set<String> = ["headers", "env", "environment", "credentials", "secrets"]
    private static let sensitiveKeyTokens = [
        "apikey", "api_key", "api-key", "token", "secret", "password", "passwd",
        "authorization", "auth", "cookie", "credential", "bearer", "privatekey", "private_key",
    ]

    static func defaultFileName(date: Date = Date()) -> String {
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier: "en_US_POSIX")
        fmt.dateFormat = "yyyyMMdd-HHmm"
        return "nanomuse-core-\(fmt.string(from: date)).zip"
    }

    @MainActor
    static func exportZip() async throws -> ExportResult {
        // Snapshot MainActor-owned state first so ZIP I/O runs entirely off the main thread.
        let heartbeat = NanoMuseSystemFile.heartbeat.read()
        let feedPrefs = NanoMuseSystemFile.feed.read()
        let soulURL = SoulStore.fileURL
        let memoryDir = NanoMuseDirs.memory
        let skillsDir = AIChatViewModel.minisSkillsPersistentDir
        let mcpFile = AIChatViewModel.minisMcpServersPersistentDir.appendingPathComponent("servers.json")
        let providerConfigData: Data? = {
            let store = ProviderConfigStore.shared
            guard !store.instances.isEmpty || !store.modelGroups.isEmpty else { return nil }
            let encoder = JSONEncoder()
            encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
            encoder.dateEncodingStrategy = .iso8601
            return try? encoder.encode(store.config)
        }()
        let appVersion = Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0"

        return try await Task.detached(priority: .userInitiated) {
            let fm = FileManager.default
            let outURL = fm.temporaryDirectory.appendingPathComponent(Self.defaultFileName())
            let writer = try BackupZipWriter(url: outURL)
            var entries: [String] = []

            func addData(_ data: Data, name: String) throws {
                if try writer.addData(data, name: name) {
                    entries.append(name)
                }
            }

            func addText(_ text: String, name: String) throws {
                if let data = text.data(using: .utf8) {
                    try addData(data, name: name)
                }
            }

            func addFileIfExists(_ url: URL, name: String) throws {
                guard fm.fileExists(atPath: url.path) else { return }
                if try writer.addFile(at: url, name: name) {
                    entries.append(name)
                }
            }

            // 1. Persona & system Markdown documents at archive root.
            try addFileIfExists(soulURL, name: "SOUL.md")
            try addFileIfExists(memoryDir.appendingPathComponent("GLOBAL.md"), name: "MEMORY.md")
            try addFileIfExists(memoryDir.appendingPathComponent("USER.md"), name: "USER.md")
            try addFileIfExists(memoryDir.appendingPathComponent("AGENT.md"), name: "AGENT.md")
            if !heartbeat.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                try addText(heartbeat, name: "HEARTBEAT.md")
            }
            if !feedPrefs.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                try addText(feedPrefs, name: "feed-preferences.md")
            }

            // 2. Daily memory notes under memoryDir (excluding root persona docs already added).
            let handledTop: Set<String> = ["SOUL.md", "GLOBAL.md", "USER.md", "AGENT.md"]
            if fm.fileExists(atPath: memoryDir.path),
               let enumerator = fm.enumerator(at: memoryDir, includingPropertiesForKeys: [.isRegularFileKey, .fileSizeKey]) {
                let basePath = memoryDir.standardizedFileURL.path
                var files: [URL] = []
                for case let fileURL as URL in enumerator {
                    let vals = try? fileURL.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey])
                    guard vals?.isRegularFile == true else { continue }
                    if Int64(vals?.fileSize ?? 0) > Self.maxSkillFileBytes { continue }
                    files.append(fileURL)
                }
                for fileURL in files.sorted(by: { $0.path < $1.path }) {
                    let full = fileURL.standardizedFileURL.path
                    let rel = full.hasPrefix(basePath + "/") ? String(full.dropFirst(basePath.count + 1)) : fileURL.lastPathComponent
                    if handledTop.contains(rel) { continue }
                    try addFileIfExists(fileURL, name: "daily-memory/\(rel)")
                }
            }

            // 3. Skills directory tree (skipping .git and oversized files).
            if fm.fileExists(atPath: skillsDir.path),
               let enumerator = fm.enumerator(at: skillsDir, includingPropertiesForKeys: [.isRegularFileKey, .isDirectoryKey, .fileSizeKey]) {
                let basePath = skillsDir.standardizedFileURL.path
                var files: [URL] = []
                for case let itemURL as URL in enumerator {
                    if itemURL.lastPathComponent == ".git" {
                        enumerator.skipDescendants()
                        continue
                    }
                    let vals = try? itemURL.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey])
                    guard vals?.isRegularFile == true else { continue }
                    if Int64(vals?.fileSize ?? 0) > Self.maxSkillFileBytes { continue }
                    files.append(itemURL)
                }
                for fileURL in files.sorted(by: { $0.path < $1.path }) {
                    let full = fileURL.standardizedFileURL.path
                    let rel = full.hasPrefix(basePath + "/") ? String(full.dropFirst(basePath.count + 1)) : fileURL.lastPathComponent
                    try addFileIfExists(fileURL, name: "skills/\(rel)")
                }
            }

            // 4. Sanitized non-secret configs.
            if let providerConfigData {
                try addData(providerConfigData, name: "config/providers-public.json")
            }
            if fm.fileExists(atPath: mcpFile.path), let rawMcp = try? Data(contentsOf: mcpFile) {
                let sanitized = Self.sanitizeJSONData(rawMcp)
                try addData(sanitized, name: "config/mcp-servers-sanitized.json")
            }

            // 5. Export manifest.
            let iso = ISO8601DateFormatter().string(from: Date())
            let manifestObj: [String: Any] = [
                "format": "nanomuse-core-export-v1",
                "platform": "ios",
                "appVersion": appVersion,
                "exportedAt": iso,
                "secretsExcluded": true,
                "note": "API keys, OAuth tokens, environment variable values, and MCP header/env secrets are intentionally omitted.",
                "files": entries,
            ]
            if let manifestData = try? JSONSerialization.data(withJSONObject: manifestObj, options: [.prettyPrinted, .sortedKeys]) {
                try addData(manifestData, name: "manifest.json")
            }

            try writer.close()
            let totalBytes = ((try? fm.attributesOfItem(atPath: outURL.path)[.size]) as? NSNumber)?.int64Value ?? 0
            return ExportResult(fileURL: outURL, fileCount: entries.count, totalBytes: totalBytes)
        }.value
    }

    static func sanitizeJSONData(_ data: Data) -> Data {
        guard let obj = try? JSONSerialization.jsonObject(with: data, options: []) else {
            return Data("{}".utf8)
        }
        let clean = sanitizeValue(obj)
        return (try? JSONSerialization.data(withJSONObject: clean, options: [.prettyPrinted, .sortedKeys])) ?? Data("{}".utf8)
    }

    private static func isSensitiveKey(_ key: String) -> Bool {
        let lower = key.lowercased()
        return sensitiveKeyTokens.contains { lower.contains($0) }
    }

    private static func sanitizeValue(_ value: Any) -> Any {
        if let dict = value as? [String: Any] {
            var out: [String: Any] = [:]
            for (k, v) in dict {
                let lower = k.lowercased()
                if redactObjectKeys.contains(lower), let nested = v as? [String: Any] {
                    var redacted: [String: Any] = [:]
                    for nestedKey in nested.keys {
                        redacted[nestedKey] = "[REDACTED]"
                    }
                    out[k] = redacted
                } else if isSensitiveKey(k), !(v is [String: Any]), !(v is [Any]) {
                    out[k] = "[REDACTED]"
                } else {
                    out[k] = sanitizeValue(v)
                }
            }
            return out
        }
        if let arr = value as? [Any] {
            return arr.map(sanitizeValue)
        }
        return value
    }
}
