import XCTest
@testable import Minis

final class NanoMuseSpacesTests: XCTestCase {
    func testSpaceIconMustDecodeAsPNG() throws {
        let png = try XCTUnwrap(Data(base64Encoded: "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="))
        XCTAssertNotNil(NanoMuseSpaceIcon.decode(png))
        XCTAssertNil(NanoMuseSpaceIcon.decode(png.prefix(8) + Data(count: 50) + png.suffix(12)))
    }

    func testPinsParticipateInAccountCleanup() throws {
        let suite = UUID().uuidString
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let pins = NanoMuseSpacePins(defaults: defaults, accountDirectory: NanoMuseAccountData.dirName(NanoMuseAccountData.local))
        let user = NanoMuseSpacePins(defaults: defaults, accountDirectory: NanoMuseAccountData.dirName("a"))
        pins.items = [NanoMuseSpaceID(sessionId: "local-chat", name: "catalog")]
        let saved = defaults.dictionaryRepresentation().filter { NanoMuseAccountData.isAccountPref($0.key) }
        for key in saved.keys { defaults.removeObject(forKey: key) }
        XCTAssertTrue(pins.items.isEmpty)
        XCTAssertTrue(user.items.isEmpty)
        user.items = [NanoMuseSpaceID(sessionId: "user-chat", name: "catalog")]
        XCTAssertTrue(pins.items.isEmpty)
        for key in defaults.dictionaryRepresentation().keys where NanoMuseAccountData.isAccountPref(key) {
            defaults.removeObject(forKey: key)
        }
        for (key, value) in saved { defaults.set(value, forKey: key) }
        XCTAssertEqual(pins.items.first?.sessionId, "local-chat")
        XCTAssertTrue(user.items.isEmpty)
    }

    @MainActor
    func testAnOldMenuCannotChangePinsAfterAccountReload() async throws {
        let suite = UUID().uuidString
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let id = NanoMuseSpaceID(sessionId: "old-chat", name: "catalog")
        let account = NanoMuseAccountData.dirName(NanoMuseAccountData.shared.current)
        let storage = NanoMuseSpacePins(defaults: defaults, accountDirectory: account)
        storage.items = [id]
        let store = NanoMuseSpaceStore(defaults: defaults)
        let oldMenu = store.generation
        store.reload()
        store.change(id, pin: false, origin: oldMenu)
        XCTAssertEqual(store.pins, [id])
        XCTAssertEqual(storage.items, [id])
        store.change(id, pin: false, origin: store.generation)
        XCTAssertTrue(storage.items.isEmpty)
        store.change(id, pin: true, origin: oldMenu)
        XCTAssertTrue(store.pins.isEmpty)
        XCTAssertTrue(storage.items.isEmpty)
    }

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

    func testNewestVisibleSpaceSurvivesTheLibraryLimit() throws {
        let fm = FileManager.default
        let base = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? fm.removeItem(at: base) }
        let titles = ["a": "Catalog", "b": "Notes"]
        func scan() -> [NanoMuseLibraryEntry] {
            NanoMuseLibraryIndex.scan(titles: titles, spacesOnly: true, base: base)
        }
        let pages = try (0...NanoMuseLibraryIndex.maxEntries).map { i -> URL in
            let sid = i.isMultiple(of: 2) ? "a" : "b"
            let dir = base.appendingPathComponent("\(sid)/workspace/spaces/Page \(i)")
            try fm.createDirectory(at: dir, withIntermediateDirectories: true)
            let page = dir.appendingPathComponent("index.html")
            try Data("page".utf8).write(to: page)
            return page
        }
        let listed = Set(scan().map(\.id))
        XCTAssertEqual(listed.count, NanoMuseLibraryIndex.maxEntries)
        let page = try XCTUnwrap(pages.first { !listed.contains($0.path) })
        try fm.setAttributes([.modificationDate: Date().addingTimeInterval(60)], ofItemAtPath: page.path)
        let hidden = base.appendingPathComponent("hidden/workspace/spaces/Other")
        try fm.createDirectory(at: hidden, withIntermediateDirectories: true)
        try Data("other".utf8).write(to: hidden.appendingPathComponent("index.html"))
        let updated = scan()
        XCTAssertEqual(updated.count, NanoMuseLibraryIndex.maxEntries)
        XCTAssertEqual(updated.first?.url.path, page.path)
        XCTAssertFalse(updated.contains { $0.sessionId == "hidden" })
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
