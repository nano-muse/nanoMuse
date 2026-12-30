import XCTest
@testable import Minis

final class NanoMuseSpaceFilesTests: XCTestCase {
    private func space(_ session: String = "a", base: URL? = nil) throws -> NanoMuseSpaceFiles {
        let fm = FileManager.default
        let root = base ?? fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        if base == nil { addTeardownBlock { try? FileManager.default.removeItem(at: root) } }
        let files = NanoMuseSpaceFiles(base: root, id: NanoMuseSpaceID(sessionId: session, name: "目录"))
        try fm.createDirectory(at: files.page.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data("page".utf8).write(to: files.page)
        return files
    }

    func testFreshDocumentAndStrictJSON() throws {
        let files = try space()
        let state = files.page.deletingLastPathComponent().appendingPathComponent("state.json")
        XCTAssertEqual(try files.handle("get"), "missing:null")
        XCTAssertFalse(FileManager.default.fileExists(atPath: state.path))
        for json in ["null", "false", "12", #""你好""#, "[1]", #"{"n":2,"s":",}"}"#] {
            let saved = try files.handle("set:" + files.snapshot().revision + ":" + json)
            XCTAssertEqual(try files.handle("get"), saved + ":" + json)
            XCTAssertEqual(try Data(contentsOf: state), Data(json.utf8))
        }
        try Data("3".utf8).write(to: state)
        XCTAssertEqual(try files.snapshot().text, "3")
        for bad in ["", "NaN", "01", "true false", "{a:1}", "[1, ]", "/* hi */ 0", "\"a\nb\""] {
            XCTAssertThrowsError(try files.handle("set:" + files.snapshot().revision + ":" + bad), bad)
            XCTAssertEqual(try files.snapshot().text, "3")
        }
        for broken in [Data("{".utf8), Data([34, 255, 34])] {
            try broken.write(to: state)
            XCTAssertThrowsError(try files.snapshot().text) { error in
                XCTAssertEqual(error as? NanoMuseSpaceFiles.Failure, .invalidJSON)
            }
            XCTAssertEqual(try Data(contentsOf: state), broken)
        }
    }

    func testUTF8Limit() throws {
        let files = try space()
        let body = String(repeating: "a", count: NanoMuseSpaceFiles.stateLimit - 3)
        let exact = "\"a" + body + "\""
        let over = "\"界" + body + "\""
        _ = try files.handle("set:missing:" + exact)
        XCTAssertThrowsError(try files.handle("set:" + files.snapshot().revision + ":" + over))
        XCTAssertEqual(try files.snapshot().text, exact)
        try Data(over.utf8).write(to: files.page.deletingLastPathComponent().appendingPathComponent("state.json"))
        XCTAssertThrowsError(try files.snapshot().text)
    }

    func testMainFrameOnlyAndNoPathFromPage() throws {
        let files = try space()
        let other = try space("b", base: files.base)
        XCTAssertTrue(files.accepts(files.page, mainFrame: true))
        XCTAssertFalse(files.accepts(files.page, mainFrame: false))
        XCTAssertFalse(files.accepts(other.page, mainFrame: true))
        XCTAssertFalse(files.accepts(URL(string: "https://example.org/index.html"), mainFrame: true))
        XCTAssertFalse(NanoMuseSpaceID(sessionId: "../b", name: "目录").valid)
        XCTAssertFalse(NanoMuseSpaceID(sessionId: "a", name: "../other").valid)
        _ = try other.handle("set:missing:42")
        for request in ["get:../other", "set:../state.json", "delete", "get:state.json"] {
            XCTAssertThrowsError(try files.handle(request))
        }
        XCTAssertEqual(try other.snapshot().text, "42")
    }

    func testDirectoryLinksAndDeletedSession() throws {
        let fm = FileManager.default
        let files = try space()
        let other = try space("b", base: files.base)
        _ = try other.handle("set:missing:42")
        func rejected() {
            XCTAssertThrowsError(try files.snapshot().text)
            XCTAssertThrowsError(try files.handle("set:missing:1"))
            XCTAssertNil(files.icon())
            XCTAssertEqual(try other.snapshot().text, "42")
        }
        let folder = files.page.deletingLastPathComponent()
        let state = folder.appendingPathComponent("state.json")
        try fm.createDirectory(at: state, withIntermediateDirectories: false)
        rejected()
        try fm.removeItem(at: state)
        try fm.createSymbolicLink(at: state, withDestinationURL: other.page.deletingLastPathComponent().appendingPathComponent("state.json"))
        rejected()
        try fm.removeItem(at: folder)
        try fm.createSymbolicLink(at: folder, withDestinationURL: other.page.deletingLastPathComponent())
        rejected()
        try fm.removeItem(at: files.workspace.deletingLastPathComponent())
        rejected()
    }

    func testLinkedSessionsRootCannotSupplyPagesOrState() throws {
        let files = try space()
        let fm = FileManager.default
        let link = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try fm.createSymbolicLink(at: link, withDestinationURL: files.base)
        defer { try? fm.removeItem(at: link) }
        let alias = NanoMuseSpaceFiles(base: link, id: files.id)
        XCTAssertTrue(NanoMuseSpaces.scan(workspace: alias.workspace).isEmpty)
        XCTAssertFalse(NanoMuseSpaces.contains(workspace: alias.workspace, file: alias.page))
        XCTAssertThrowsError(try alias.handle("set:missing:1"))
    }

    private func agent(_ page: NanoMuseSpaceFiles) throws -> NanoMuseSpaceFiles {
        let path = "/var/minis/workspace/spaces/目录/state.json"
        XCTAssertNil(NanoMuseSpaceFiles.forAgent(base: page.base, sessionId: "a", path: "/var/minis/workspace/state.json"))
        let session = page.id.sessionId
        let alias = "/var/minis/workspace/./spaces/other/../目录/state.json"
        XCTAssertEqual(NanoMuseSpaceFiles.forAgent(base: page.base, sessionId: session, path: alias)?.id, page.id)
        return try XCTUnwrap(NanoMuseSpaceFiles.forAgent(base: page.base, sessionId: session, path: path))
    }

    private func recovery(_ page: NanoMuseSpaceFiles) throws -> URL {
        let files = try FileManager.default.contentsOfDirectory(at: page.page.deletingLastPathComponent(),
                                                               includingPropertiesForKeys: nil)
        let drafts = files.filter { $0.lastPathComponent.hasPrefix(".state-conflict-") }
        XCTAssertEqual(drafts.count, 1)
        return try XCTUnwrap(drafts.first)
    }

    func testPageSavesFirstAndAgentGetsItsWholeDraftBack() throws {
        let page = try space()
        let agent = try agent(page)
        _ = try page.handle("set:missing:0")
        let read = try agent.snapshot()
        let base = try page.handle("get").prefix { $0 != ":" }
        XCTAssertEqual(read.revision, String(base))
        let saved = try page.handle("set:\(base):1")
        let draft = #"{"n":2,"note":"未保存"}"#
        let result = agent.agentWrite(expected: read.revision, content: draft)
        XCTAssertFalse(result.success)
        XCTAssertTrue(result.output.hasPrefix("conflict"))
        let copy = try recovery(page)
        XCTAssertTrue(result.output.contains(copy.lastPathComponent))
        XCTAssertEqual(try Data(contentsOf: copy), Data(draft.utf8))
        XCTAssertEqual(try page.handle("get"), saved + ":1")
        XCTAssertTrue(agent.agentWrite(expected: saved, content: "3").success)
        XCTAssertEqual(try page.snapshot().text, "3")
    }

    func testAgentSavesFirstAndPageCannotRetryOverTheNewRevision() throws {
        let page = try space()
        let agent = try agent(page)
        _ = try page.handle("set:missing:0")
        let base = try page.handle("get").prefix { $0 != ":" }
        let read = try agent.snapshot()
        XCTAssertTrue(agent.agentWrite(expected: read.revision, content: "null").success)
        let draft = #"{"count":3}"#
        for _ in 0..<2 {
            XCTAssertThrowsError(try page.handle("set:\(base):\(draft)")) { error in
                XCTAssertEqual(error as? NanoMuseSpaceFiles.Failure, .conflict)
            }
            let state = page.page.deletingLastPathComponent().appendingPathComponent("state.json")
            XCTAssertEqual(try Data(contentsOf: state), Data("null".utf8))
        }
        let fresh = try page.handle("get").prefix { $0 != ":" }
        XCTAssertNotEqual(base, fresh)
        _ = try page.handle("set:\(fresh):\(draft)")
        XCTAssertEqual(try agent.snapshot().text, draft)
    }

    func testMissingIsDistinctFromJsonNullAndDeletionIsAConflict() throws {
        let page = try space()
        let saved = try page.handle("set:missing:null")
        XCTAssertNotEqual(saved, "missing")
        XCTAssertThrowsError(try page.handle("set:missing:1")) { error in
            XCTAssertEqual(error as? NanoMuseSpaceFiles.Failure, .conflict)
        }
        try FileManager.default.removeItem(at: page.page.deletingLastPathComponent().appendingPathComponent("state.json"))
        XCTAssertThrowsError(try page.handle("set:\(saved):1")) { error in
            XCTAssertEqual(error as? NanoMuseSpaceFiles.Failure, .conflict)
        }
        XCTAssertEqual(try page.handle("get"), "missing:null")
    }

    func testClosingOrReloadingRetiresQueuedRequestsEvenAtTheSameRevision() throws {
        let page = try space()
        let old = NanoMuseSpaceDocument()
        let revision = try page.handle("set:missing:1", document: old)
        old.retire()
        for request in ["get", "set:\(revision):2"] {
            XCTAssertThrowsError(try page.handle(request, document: old)) { error in
                XCTAssertEqual(error as? NanoMuseSpaceFiles.Failure, .unavailable)
            }
        }
        let folder = page.page.deletingLastPathComponent()
        let names = try FileManager.default.contentsOfDirectory(atPath: folder.path)
        XCTAssertEqual(names.sorted(), ["index.html", "state.json"])
        let fresh = NanoMuseSpaceDocument()
        XCTAssertEqual(try page.handle("get", document: fresh), "\(revision):1")
        _ = try page.handle("set:\(revision):3", document: fresh)
        XCTAssertEqual(try agent(page).snapshot().text, "3")
    }

    func testStaleEditIsKeptEvenWhenTheOldStringStillMatches() throws {
        let page = try space()
        let agent = try agent(page)
        let base = try page.handle("set:missing:[1]")
        let saved = try page.handle("set:\(base):[1,2]")
        let patch = #"{"old_string":"1","new_string":"3"}"#
        let result = agent.agentEdit(expected: base, draft: patch, old: "1", new: "3", all: false)
        XCTAssertFalse(result.success)
        XCTAssertTrue(result.output.contains("conflict"))
        XCTAssertEqual(try Data(contentsOf: recovery(page)), Data(patch.utf8))
        XCTAssertEqual(try agent.snapshot().text, "[1,2]")
        XCTAssertTrue(agent.agentEdit(expected: saved, draft: patch, old: "1", new: "3", all: false).success)
        XCTAssertEqual(try agent.snapshot().text, "[3,2]")
    }

    func testIconSizeTypeAndLink() throws {
        let files = try space()
        let png = try XCTUnwrap(Data(base64Encoded: "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="))
        let icon = files.page.deletingLastPathComponent().appendingPathComponent("icon.png")
        XCTAssertNil(files.icon())
        try Data("broken".utf8).write(to: icon)
        XCTAssertNil(files.icon())
        try png.dropLast().write(to: icon)
        XCTAssertNil(files.icon())
        try png.write(to: icon)
        XCTAssertEqual(files.icon(), png)
        try (png + Data(count: NanoMuseSpaceFiles.iconLimit) + png.suffix(12)).write(to: icon)
        XCTAssertNil(files.icon())
        try FileManager.default.removeItem(at: icon)
        let target = files.base.appendingPathComponent("elsewhere")
        try png.write(to: target)
        try FileManager.default.createSymbolicLink(at: icon, withDestinationURL: target)
        XCTAssertNil(files.icon())
    }

    func testPinOrderPersistenceAndAccounts() throws {
        let suite = UUID().uuidString
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let pins = (0..<1000).map { NanoMuseSpaceID(sessionId: "chat\($0)", name: "同名") }
        let storage = NanoMuseSpacePins(defaults: defaults, accountDirectory: "a")
        storage.items = pins + [pins[0], NanoMuseSpaceID(sessionId: "..", name: "other")]
        let reopened = try XCTUnwrap(UserDefaults(suiteName: suite))
        XCTAssertEqual(NanoMuseSpacePins(defaults: reopened, accountDirectory: "a").items, pins)
        XCTAssertTrue(NanoMuseSpacePins(defaults: reopened, accountDirectory: "b").items.isEmpty)
        storage.items = Array(pins.dropFirst())
        XCTAssertEqual(storage.items.first, pins[1])
    }
}
