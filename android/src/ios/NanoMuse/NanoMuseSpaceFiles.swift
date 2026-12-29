import CryptoKit
import Foundation

/// The only persistent reference to a space. Never persist a container URL or use the active chat.
struct NanoMuseSpaceID: Codable, Hashable {
    let sessionId: String
    let name: String

    var valid: Bool {
        !sessionId.isEmpty && sessionId != "." && sessionId != ".." &&
            !sessionId.contains("/") && !sessionId.contains("\\") && !sessionId.contains("\0") &&
            NanoMuseSpaces.validName(name)
    }
}

struct NanoMuseSpacePins {
    let defaults: UserDefaults
    let accountDirectory: String

    private var key: String { "nanomuse.space_pins." + accountDirectory }

    var items: [NanoMuseSpaceID] {
        get {
            guard let data = defaults.data(forKey: key),
                  let pins = try? JSONDecoder().decode([NanoMuseSpaceID].self, from: data) else { return [] }
            var seen = Set<NanoMuseSpaceID>()
            return pins.filter { $0.valid && seen.insert($0).inserted }
        }
        nonmutating set {
            if let data = try? JSONEncoder().encode(newValue) { defaults.set(data, forKey: key) }
        }
    }
}

/// Only a short rename is ordered with retiring the document. The preview never waits for
/// the background JSON work, file reads or temporary writes.
final class NanoMuseSpaceDocument: @unchecked Sendable {
    private let lock = NSLock()
    private var active = true

    func retire() {
        lock.lock()
        defer { lock.unlock() }
        active = false
    }

    func whileActive<T>(_ block: () throws -> T) throws -> T {
        lock.lock()
        defer { lock.unlock() }
        guard active else { throw NanoMuseSpaceFiles.Failure.unavailable }
        return try block()
    }
}

/// File operations are relative to a held directory descriptor. Replacing any component
/// with a link while the page is open cannot redirect a read or an atomic rename.
struct NanoMuseSpaceFiles {
    enum Failure: String, Error {
        case invalidEdit = "invalid_edit"
        case conflict, unavailable, invalidJSON = "invalid_json", tooLarge = "too_large"
        case notRegular = "not_regular_file", invalidRequest = "invalid_request"
    }

    static let stateLimit = 1024 * 1024
    static let iconLimit = 512 * 1024
    let base: URL
    let id: NanoMuseSpaceID

    var workspace: URL { base.appendingPathComponent(id.sessionId).appendingPathComponent("workspace") }
    var page: URL { workspace.appendingPathComponent("spaces/\(id.name)/index.html") }

    func accepts(_ url: URL?, mainFrame: Bool) -> Bool {
        guard mainFrame, let url, url.isFileURL, (url.host ?? "").isEmpty else { return false }
        return url.path == page.path
    }

    private func inSpace<T>(_ action: (Int32) throws -> T) throws -> T {
        guard id.valid else { throw Failure.unavailable }
        let flags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC
        var fd = open(base.path, flags)
        guard fd >= 0 else { throw Failure.unavailable }
        defer { close(fd) }
        for component in [id.sessionId, "workspace", "spaces", id.name] {
            let next = openat(fd, component, flags)
            guard next >= 0 else { throw Failure.unavailable }
            close(fd)
            fd = next
        }
        guard let size = try regularSize("index.html", in: fd), size > 0 else { throw Failure.unavailable }
        return try action(fd)
    }

    private func regularSize(_ name: String, in dir: Int32) throws -> Int64? {
        var info = stat()
        guard fstatat(dir, name, &info, AT_SYMLINK_NOFOLLOW) == 0 else {
            if errno == ENOENT { return nil }
            throw Failure.unavailable
        }
        guard info.st_mode & S_IFMT == S_IFREG, info.st_nlink == 1 else { throw Failure.notRegular }
        return Int64(info.st_size)
    }

    private func read(_ name: String, limit: Int, in dir: Int32) throws -> Data? {
        let fd = openat(dir, name, O_RDONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC)
        guard fd >= 0 else {
            if errno == ENOENT { return nil }
            throw Failure.unavailable
        }
        let file = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        defer { try? file.close() }
        var info = stat()
        guard fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG,
              info.st_nlink == 1 else { throw Failure.notRegular }
        guard info.st_size <= limit else { throw Failure.tooLarge }
        let data = try file.read(upToCount: limit + 1) ?? Data()
        guard data.count <= limit else { throw Failure.tooLarge }
        guard data.count == info.st_size else { throw Failure.unavailable }
        return data
    }

    func icon() -> Data? {
        guard let data = try? inSpace({ try read("icon.png", limit: Self.iconLimit, in: $0) }),
              data.count >= 45, data.starts(with: [137, 80, 78, 71, 13, 10, 26, 10]),
              data.suffix(12).elementsEqual([0, 0, 0, 0, 73, 69, 78, 68, 174, 66, 96, 130]) else { return nil }
        return data
    }

    private func validate(_ data: Data) throws {
        guard data.count <= Self.stateLimit else { throw Failure.tooLarge }
        guard !data.contains(0), !data.starts(with: [0xef, 0xbb, 0xbf]),
              (try? JSONSerialization.jsonObject(with: data, options: .fragmentsAllowed)) != nil else {
            throw Failure.invalidJSON
        }
        // Foundation also accepts trailing commas. A comma outside a string must have a
        // value after it, even if the page bypasses JSON.stringify and posts directly.
        var quoted = false, escaped = false, comma = false
        for byte in data {
            if escaped { escaped = false; continue }
            if quoted && byte == 92 { escaped = true; continue }
            if byte == 34 { quoted.toggle(); comma = false; continue }
            if quoted || byte <= 32 { continue }
            if comma && (byte == 93 || byte == 125) { throw Failure.invalidJSON }
            comma = byte == 44
        }
    }

    struct Snapshot {
        let text: String
        let revision: String
    }

    private static func revision(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    private func snapshot(in dir: Int32) throws -> Snapshot {
        guard let data = try read("state.json", limit: Self.stateLimit, in: dir) else {
            return Snapshot(text: "null", revision: "missing")
        }
        try validate(data)
        guard let text = String(data: data, encoding: .utf8) else { throw Failure.invalidJSON }
        return Snapshot(text: text, revision: Self.revision(data))
    }

    func snapshot() throws -> Snapshot { try inSpace { try snapshot(in: $0) } }

    private func create(_ name: String, data: Data, in dir: Int32) throws {
        let fd = openat(dir, name, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0o600)
        guard fd >= 0 else { throw Failure.unavailable }
        let file = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        do {
            try file.write(contentsOf: data)
            try file.close()
        } catch {
            unlinkat(dir, name, 0)
            throw error
        }
    }

    // Both file tools and all preview instances use the same compare-and-replace lock.
    private static let writer = NSLock()

    private func save(expected: String, document: NanoMuseSpaceDocument? = nil,
                      change: (String) throws -> String) throws -> String {
        Self.writer.lock()
        defer { Self.writer.unlock() }
        return try inSpace { dir in
            let current = try snapshot(in: dir)
            guard current.revision == expected else { throw Failure.conflict }
            let text = try change(current.text)
            let data = Data(text.utf8)
            try validate(data)
            let temp = ".state-" + UUID().uuidString
            try create(temp, data: data, in: dir)
            defer { unlinkat(dir, temp, 0) }
            _ = try regularSize("state.json", in: dir)
            func commit() throws {
                guard renameat(dir, temp, dir, "state.json") == 0 else { throw Failure.unavailable }
            }
            if let document { try document.whileActive(commit) } else { try commit() }
            return Self.revision(data)
        }
    }

    func handle(_ request: String, document: NanoMuseSpaceDocument = NanoMuseSpaceDocument()) throws -> String {
        if request == "get" {
            let current = try snapshot()
            let response = current.revision + ":" + current.text
            return try document.whileActive { response }
        }
        guard request.utf8.count <= Self.stateLimit + 69 else { throw Failure.tooLarge }
        guard request.hasPrefix("set:"), let split = request.dropFirst(4).firstIndex(of: ":") else {
            throw Failure.invalidRequest
        }
        let expected = String(request[..<split].dropFirst(4))
        guard (1...64).contains(expected.utf8.count) else { throw Failure.invalidRequest }
        return try save(expected: expected, document: document) { _ in String(request[request.index(after: split)...]) }
    }

    struct AgentResult {
        let success: Bool
        let output: String
    }

    // Only native file tools can create a draft. The page receives its submitted value in JS.
    func agentWrite(expected: String, content: String) -> AgentResult {
        agentSave(expected: expected, draft: content) { _ in content }
    }

    private func agentSave(expected: String, draft: String, change: (String) throws -> String) -> AgentResult {
        do {
            let saved = try save(expected: expected, change: change)
            return AgentResult(success: true, output: "Saved state.json | space_revision=\(saved)")
        } catch Failure.conflict {
            let name = ".state-conflict-" + UUID().uuidString + ".json"
            let recovery: String
            do {
                try inSpace { try create(name, data: Data(draft.utf8), in: $0) }
                recovery = "Draft: /var/minis/workspace/spaces/\(id.name)/\(name)"
            } catch {
                recovery = "Could not save a draft. Keep the original tool arguments."
            }
            return AgentResult(success: false, output: "conflict: state.json changed. \(recovery) Read again and merge before retrying.")
        } catch {
            let code = (error as? Failure)?.rawValue ?? "unavailable"
            return AgentResult(success: false, output: "Error: " + code)
        }
    }

    func agentEdit(expected: String, draft: String, old: String, new: String, all: Bool) -> AgentResult {
        agentSave(expected: expected, draft: draft) { current in
            guard !old.isEmpty, expected != "missing" else { throw Failure.invalidEdit }
            var start = current.startIndex
            var count = 0
            while let range = current.range(of: old, options: .literal, range: start..<current.endIndex) {
                count += 1
                start = range.upperBound
            }
            guard count > 0, all || count == 1 else { throw Failure.invalidEdit }
            guard current.utf8.count + count * (new.utf8.count - old.utf8.count) <= Self.stateLimit else {
                throw Failure.tooLarge
            }
            return current.replacingOccurrences(of: old, with: new, options: .literal)
        }
    }

    static func forAgent(base: URL, sessionId: String?, path: String) -> Self? {
        // Normalize Linux components without resolving /var or symlinks on the host.
        guard path.hasPrefix("/"), path.lowercased().hasSuffix("/state.json") else { return nil }
        var parts: [Substring] = []
        for component in path.split(separator: "/") where component != "." {
            if component == ".." { _ = parts.popLast() } else { parts.append(component) }
        }
        guard parts.count == 6, parts.prefix(4).map({ $0.lowercased() }) == ["var", "minis", "workspace", "spaces"],
              NanoMuseSpaces.validName(String(parts[4])) else { return nil }
        return Self(base: base, id: NanoMuseSpaceID(sessionId: sessionId ?? "", name: String(parts[4])))
    }
}
