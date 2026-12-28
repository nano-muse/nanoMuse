import XCTest
@testable import Minis

final class NanoMuseSpacesTests: XCTestCase {
    func testNamesAndMinisLinks() throws {
        for name in ["catalog", "商品 目录", "2026-家計簿_v2", "cafe\u{301}"] {
            let link = try XCTUnwrap(NanoMuseSpaces.minisURL(name: name))
            XCTAssertEqual(link.scheme, "minis")
            XCTAssertEqual(link.host, "workspace")
            XCTAssertEqual(MinisURLPathDecoding.subPathCandidates(for: link), ["spaces/\(name)/index.html"])
        }
        for name in ["", " ", " a", "a ", ".", "..", ".a", "a/b", "a\\b", "a%2Fb", "a?", "a#", "a\n"] {
            XCTAssertNil(NanoMuseSpaces.minisURL(name: name))
        }
    }

    func testOnlyDirectPagesInTheOriginalWorkspace() throws {
        let fm = FileManager.default
        let base = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? fm.removeItem(at: base) }
        let ws = base.appendingPathComponent("a/workspace")
        let other = base.appendingPathComponent("b/workspace")
        XCTAssertTrue(NanoMuseSpaces.scan(workspace: ws).isEmpty)
        func page(_ workspace: URL, _ name: String, _ text: String) throws -> URL {
            let folder = workspace.appendingPathComponent("spaces/\(name)")
            try fm.createDirectory(at: folder, withIntermediateDirectories: true)
            let file = folder.appendingPathComponent("index.html")
            try Data(text.utf8).write(to: file)
            return file
        }
        let catalog = try page(ws, "目录", "first")
        let second = try page(other, "目录", "second")
        _ = try page(ws, ".hidden", "hidden")
        _ = try page(ws, "nested/app", "nested")
        _ = try page(ws, "empty", "")
        try fm.createSymbolicLink(at: ws.appendingPathComponent("spaces/link"),
                                  withDestinationURL: second.deletingLastPathComponent())
        XCTAssertEqual(NanoMuseSpaces.scan(workspace: ws).map(\.url.path), [catalog.path])
        XCTAssertTrue(NanoMuseSpaces.contains(workspace: ws, file: catalog))
        XCTAssertFalse(NanoMuseSpaces.contains(workspace: other, file: catalog))
        try fm.removeItem(at: catalog)
        XCTAssertFalse(NanoMuseSpaces.contains(workspace: ws, file: catalog))
        try fm.createSymbolicLink(at: catalog, withDestinationURL: second)
        XCTAssertFalse(NanoMuseSpaces.contains(workspace: ws, file: catalog))
        XCTAssertTrue(NanoMuseSpaces.scan(workspace: ws).isEmpty)
    }
}
