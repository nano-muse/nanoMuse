//
//  NanoMuseSpaces.swift
//  nanoMuse
//
//  Named spaces under workspace/spaces/<name>/index.html. Scanned across the
//  current account's visible sessions, opened via the existing minis://workspace
//  resolution and in-app HTML preview container. Android: library/SpaceIndex.kt.
//

import Foundation

struct NanoMuseSpace: Identifiable, Hashable, Sendable {
    let sessionId: String
    let sessionTitle: String?
    let name: String
    let title: String
    let url: URL
    let modified: Date

    var id: String { "\(sessionId)/\(name)" }
    var minisURLString: String { "minis://workspace/spaces/\(name)/index.html" }
    var minisURL: URL? { URL(string: minisURLString) }
}

enum NanoMuseSpaces {
    static let directoryName = "spaces"
    static let entryFileName = "index.html"
    static let maxNameLength = 64
    static let maxTitleLength = 80
    static let maxTitleReadBytes = 32 * 1024
    static let maxEntries = 500

    /// Concise prompt rule injected next to the workspace / minis:// instructions.
    static let promptSentence =
        "Spaces: for a reusable mini-app or dashboard the user can return to, save it to " +
        "/var/minis/workspace/spaces/<name>/index.html (<name>: lowercase letters, digits and " +
        "hyphens, with a <title>) and link [Title](minis://workspace/spaces/<name>/index.html); " +
        "it also appears in Library → Spaces."

    /// Valid space directory name: ASCII lowercase letters, digits and hyphens,
    /// starting and ending with a letter or digit, up to `maxNameLength` bytes.
    static func isValidName(_ name: String) -> Bool {
        let bytes = Array(name.utf8)
        guard !bytes.isEmpty, bytes.count <= maxNameLength else { return false }
        guard isAsciiAlphaNum(bytes[0]), isAsciiAlphaNum(bytes[bytes.count - 1]) else { return false }
        for b in bytes {
            if !isAsciiAlphaNum(b) && b != 45 { return false }
        }
        return true
    }

    private static func isAsciiAlphaNum(_ b: UInt8) -> Bool {
        (b >= 97 && b <= 122) || (b >= 48 && b <= 57)
    }

    /// Extract the first `<title>...</title>` outside HTML comments, decode common
    /// entities, normalize whitespace and cap length to `maxTitleLength`.
    static func extractTitle(from html: String, maxLength: Int = maxTitleLength) -> String? {
        let clean = stripHTMLComments(html)
        guard let raw = firstTitleBody(in: clean) else { return nil }
        let decoded = decodeEntities(raw)
        let normalized = normalizeTitle(decoded)
        guard !normalized.isEmpty else { return nil }
        return truncateTitle(normalized, maxLength: maxLength)
    }

    /// Read at most `maxBytes` bytes of `fileURL` and extract `<title>`. Returns nil
    /// on I/O errors or when no non-empty title is found.
    static func readTitle(from fileURL: URL, maxBytes: Int = maxTitleReadBytes) -> String? {
        guard let handle = try? FileHandle(forReadingFrom: fileURL) else { return nil }
        defer { try? handle.close() }
        guard let data = try? handle.read(upToCount: maxBytes), !data.isEmpty else { return nil }
        let text = String(data: data, encoding: .utf8) ?? String(decoding: data, as: UTF8.self)
        return extractTitle(from: text)
    }

    /// True if `url` itself is a symbolic link (uses lstat without following the link).
    static func isSymbolicLink(_ url: URL) -> Bool {
        if let attrs = try? FileManager.default.attributesOfItem(atPath: url.path),
           (attrs[.type] as? FileAttributeType) == .typeSymbolicLink {
            return true
        }
        let values = try? url.resourceValues(forKeys: [.isSymbolicLinkKey])
        return values?.isSymbolicLink == true
    }

    /// Verifies that `fileURL` is a regular, non-symlink file located strictly at
    /// `<workspace>/spaces/<name>/index.html` with no symlinked `spaces` or `<name>` parent.
    static func isSafeSpaceFile(_ fileURL: URL, inWorkspace workspace: URL, name: String) -> Bool {
        guard isValidName(name) else { return false }
        let fm = FileManager.default
        let spacesDir = workspace.appendingPathComponent(directoryName, isDirectory: true)
        let spaceDir = spacesDir.appendingPathComponent(name, isDirectory: true)
        if isSymbolicLink(spacesDir) || isSymbolicLink(spaceDir) || isSymbolicLink(fileURL) {
            return false
        }
        guard let attrs = try? fm.attributesOfItem(atPath: fileURL.path),
              (attrs[.type] as? FileAttributeType) == .typeRegular else {
            return false
        }
        let workspaceReal = workspace.standardizedFileURL.resolvingSymlinksInPath()
        let expectedReal = workspaceReal
            .appendingPathComponent(directoryName, isDirectory: true)
            .appendingPathComponent(name, isDirectory: true)
            .appendingPathComponent(entryFileName, isDirectory: false)
            .path
        let fileReal = fileURL.standardizedFileURL.resolvingSymlinksInPath().path
        return fileReal == expectedReal && fileReal.hasPrefix(workspaceReal.path + "/")
    }

    /// Scan a single workspace directory for `spaces/<name>/index.html`.
    static func scanWorkspace(
        _ workspace: URL,
        sessionId: String,
        sessionTitle: String? = nil,
        maxEntries: Int = maxEntries
    ) -> [NanoMuseSpace] {
        var candidates: [Candidate] = []
        collectCandidates(inWorkspace: workspace, sessionId: sessionId, sessionTitle: sessionTitle, into: &candidates)
        return finalize(candidates, maxEntries: maxEntries)
    }

    /// Scan every visible session in `titles` under `base` (C12: current account only).
    static func scan(
        base: URL = AIChatViewModel.minisPersistentBase,
        titles: [String: String],
        maxEntries: Int = maxEntries
    ) -> [NanoMuseSpace] {
        let fm = FileManager.default
        guard let sessions = try? fm.contentsOfDirectory(
            at: base,
            includingPropertiesForKeys: [.isDirectoryKey, .isSymbolicLinkKey],
            options: [.skipsHiddenFiles]
        ) else {
            return []
        }
        var candidates: [Candidate] = []
        for dir in sessions {
            let sid = dir.lastPathComponent
            guard let title = titles[sid] else { continue }
            if isSymbolicLink(dir) { continue }
            let workspace = dir.appendingPathComponent("workspace", isDirectory: true)
            if isSymbolicLink(workspace) { continue }
            collectCandidates(
                inWorkspace: workspace,
                sessionId: sid,
                sessionTitle: title.isEmpty ? nil : title,
                into: &candidates
            )
        }
        return finalize(candidates, maxEntries: maxEntries)
    }

    /// Resolve a space through the existing `minis://workspace/spaces/<name>/index.html`
    /// pipeline against its owning session workspace and verify containment.
    static func resolveOpenURL(for space: NanoMuseSpace) -> URL? {
        guard isValidName(space.name), let minisURL = space.minisURL else { return nil }
        guard let resolved = resolveMinisFileURL(url: minisURL, sessionId: space.sessionId) else {
            return nil
        }
        let workspace = AIChatViewModel.minisWorkspacePersistentDir(for: space.sessionId)
        guard isSafeSpaceFile(resolved, inWorkspace: workspace, name: space.name) else {
            return nil
        }
        return resolved
    }

    // MARK: - Internals

    private struct Candidate {
        let sessionId: String
        let sessionTitle: String?
        let name: String
        let url: URL
        let modified: Date
    }

    private static func collectCandidates(
        inWorkspace workspace: URL,
        sessionId: String,
        sessionTitle: String?,
        into out: inout [Candidate]
    ) {
        let fm = FileManager.default
        let spacesDir = workspace.appendingPathComponent(directoryName, isDirectory: true)
        guard !isSymbolicLink(spacesDir) else { return }
        guard let spacesAttrs = try? fm.attributesOfItem(atPath: spacesDir.path),
              (spacesAttrs[.type] as? FileAttributeType) == .typeDirectory else {
            return
        }
        guard let children = try? fm.contentsOfDirectory(
            at: spacesDir,
            includingPropertiesForKeys: [.isDirectoryKey, .isSymbolicLinkKey],
            options: [.skipsHiddenFiles]
        ) else {
            return
        }
        for child in children {
            let name = child.lastPathComponent
            guard isValidName(name), !isSymbolicLink(child) else { continue }
            guard let childAttrs = try? fm.attributesOfItem(atPath: child.path),
                  (childAttrs[.type] as? FileAttributeType) == .typeDirectory else {
                continue
            }
            let indexURL = child.appendingPathComponent(entryFileName, isDirectory: false)
            guard isSafeSpaceFile(indexURL, inWorkspace: workspace, name: name) else { continue }
            let modified = (try? fm.attributesOfItem(atPath: indexURL.path)[.modificationDate] as? Date) ?? .distantPast
            out.append(Candidate(
                sessionId: sessionId,
                sessionTitle: sessionTitle,
                name: name,
                url: indexURL,
                modified: modified
            ))
        }
    }

    private static func finalize(_ candidates: [Candidate], maxEntries: Int) -> [NanoMuseSpace] {
        guard maxEntries > 0 else { return [] }
        let sorted = candidates.sorted { a, b in
            if a.modified != b.modified { return a.modified > b.modified }
            if a.name != b.name { return a.name < b.name }
            return a.sessionId < b.sessionId
        }
        return sorted.prefix(maxEntries).map { c in
            let title = readTitle(from: c.url) ?? c.name
            return NanoMuseSpace(
                sessionId: c.sessionId,
                sessionTitle: c.sessionTitle,
                name: c.name,
                title: title,
                url: c.url,
                modified: c.modified
            )
        }
    }

    private static func stripHTMLComments(_ html: String) -> String {
        guard html.contains("<!--") else { return html }
        var out = ""
        out.reserveCapacity(html.count)
        var cursor = html.startIndex
        while cursor < html.endIndex {
            guard let start = html.range(of: "<!--", range: cursor..<html.endIndex) else {
                out.append(contentsOf: html[cursor...])
                break
            }
            out.append(contentsOf: html[cursor..<start.lowerBound])
            if let end = html.range(of: "-->", range: start.upperBound..<html.endIndex) {
                cursor = end.upperBound
            } else {
                break
            }
        }
        return out
    }

    private static func firstTitleBody(in html: String) -> String? {
        var cursor = html.startIndex
        while cursor < html.endIndex,
              let openStart = html.range(of: "<title", options: .caseInsensitive, range: cursor..<html.endIndex) {
            let afterTag = openStart.upperBound
            guard afterTag < html.endIndex else { return nil }
            let boundary = html[afterTag]
            if boundary != ">" && !boundary.isWhitespace && boundary != "/" {
                cursor = afterTag
                continue
            }
            guard let openEnd = html.range(of: ">", range: afterTag..<html.endIndex) else { return nil }
            // Skip self-closing `<title/>`
            if openEnd.lowerBound > afterTag, html[html.index(before: openEnd.lowerBound)] == "/" {
                cursor = openEnd.upperBound
                continue
            }
            var closeCursor = openEnd.upperBound
            while closeCursor < html.endIndex,
                  let closeStart = html.range(of: "</title", options: .caseInsensitive, range: closeCursor..<html.endIndex) {
                let afterClose = closeStart.upperBound
                guard let closeEnd = html.range(of: ">", range: afterClose..<html.endIndex) else { return nil }
                let trailing = html[afterClose..<closeEnd.lowerBound]
                if trailing.allSatisfy({ $0.isWhitespace }) {
                    return String(html[openEnd.upperBound..<closeStart.lowerBound])
                }
                closeCursor = closeEnd.upperBound
            }
            return nil
        }
        return nil
    }

    private static func decodeEntities(_ text: String) -> String {
        guard text.contains("&") else { return text }
        var out = text
        let entities: [(String, String)] = [
            ("&lt;", "<"),
            ("&gt;", ">"),
            ("&quot;", "\""),
            ("&#39;", "'"),
            ("&apos;", "'"),
            ("&nbsp;", " "),
            ("&amp;", "&"),
        ]
        for (entity, replacement) in entities {
            out = out.replacingOccurrences(of: entity, with: replacement)
        }
        return out
    }

    private static func normalizeTitle(_ text: String) -> String {
        var out = ""
        out.reserveCapacity(text.count)
        var lastWasSpace = true
        for scalar in text.unicodeScalars {
            let v = scalar.value
            if scalar.properties.isWhitespace || v == 0x00A0 {
                if !lastWasSpace {
                    out.append(" ")
                    lastWasSpace = true
                }
            } else if v < 0x20 || v == 0x7F {
                continue
            } else {
                out.unicodeScalars.append(scalar)
                lastWasSpace = false
            }
        }
        if out.last == " " { out.removeLast() }
        return out
    }

    private static func truncateTitle(_ text: String, maxLength: Int) -> String {
        guard maxLength > 0 else { return "" }
        guard text.count > maxLength else { return text }
        if maxLength == 1 { return "…" }
        let clipped = String(text.prefix(maxLength - 1)).trimmingCharacters(in: .whitespaces)
        return clipped + "…"
    }
}
