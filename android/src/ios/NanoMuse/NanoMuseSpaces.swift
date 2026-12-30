import Foundation

/// Only direct pages in one visible session's workspace. Check each component without following links.
enum NanoMuseSpaces {
    static func validName(_ name: String) -> Bool {
        !name.hasSuffix(" ") && name.range(
            of: #"\A[\p{L}\p{N}][\p{L}\p{N}\p{M} _-]*\z"#, options: .regularExpression
        ) != nil
    }

    static func minisURL(name: String) -> URL? {
        guard validName(name) else { return nil }
        return URL(string: "minis://workspace/spaces/")?
            .appendingPathComponent(name).appendingPathComponent("index.html")
    }

    private static func directory(_ url: URL) -> Bool {
        let attributes = try? FileManager.default.attributesOfItem(atPath: url.path)
        return attributes?[.type] as? FileAttributeType == .typeDirectory
    }

    private static func root(_ workspace: URL) -> URL? {
        let spaces = workspace.appendingPathComponent("spaces", isDirectory: true)
        let session = workspace.deletingLastPathComponent()
        guard directory(session.deletingLastPathComponent()), directory(session),
              directory(workspace), directory(spaces) else { return nil }
        return spaces
    }

    struct Page {
        let url: URL
        let size: Int64
        let modified: Date
    }

    private static func page(_ folder: URL) -> Page? {
        guard validName(folder.lastPathComponent), directory(folder) else { return nil }
        let file = folder.appendingPathComponent("index.html", isDirectory: false)
        guard let attributes = try? FileManager.default.attributesOfItem(atPath: file.path),
              attributes[.type] as? FileAttributeType == .typeRegular,
              let size = attributes[.size] as? NSNumber, size.int64Value > 0 else { return nil }
        return Page(url: file, size: size.int64Value, modified: attributes[.modificationDate] as? Date ?? .distantPast)
    }

    static func scan(workspace: URL) -> [Page] {
        guard let spaces = root(workspace),
              let folders = try? FileManager.default.contentsOfDirectory(
                at: spaces, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles]
              ) else { return [] }
        return folders.compactMap(page)
    }

    static func contains(workspace: URL, file: URL) -> Bool {
        let folder = file.deletingLastPathComponent()
        guard let spaces = root(workspace), folder.deletingLastPathComponent().path == spaces.path else { return false }
        return page(folder)?.url.path == file.path
    }
}
