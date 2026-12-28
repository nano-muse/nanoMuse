import XCTest
@testable import Minis

final class NanoMuseSpacesTests: XCTestCase {
    private var tempRoot: URL!

    override func setUpWithError() throws {
        try super.setUpWithError()
        tempRoot = FileManager.default.temporaryDirectory
            .appendingPathComponent("NanoMuseSpacesTests-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tempRoot, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        if let tempRoot {
            try? FileManager.default.removeItem(at: tempRoot)
        }
        try super.tearDownWithError()
    }

    // MARK: - Name validation

    func testValidAndInvalidSpaceNames() {
        for valid in ["a", "0", "budget", "trip-2026", "daily-habit-tracker", String(repeating: "a", count: 64)] {
            XCTAssertTrue(NanoMuseSpaces.isValidName(valid), "expected valid: \(valid)")
        }
        let invalid = [
            "",
            "-",
            "--",
            "-leading",
            "trailing-",
            "UpperCase",
            "camelCase",
            "under_score",
            "has space",
            "dot.name",
            "..",
            ".",
            "a/b",
            "中文",
            "café",
            String(repeating: "a", count: 65),
        ]
        for bad in invalid {
            XCTAssertFalse(NanoMuseSpaces.isValidName(bad), "expected invalid: \(bad)")
        }
    }

    // MARK: - Title extraction

    func testTitleExtractionHandlesEntitiesWhitespaceCommentsAndLength() {
        XCTAssertEqual(
            NanoMuseSpaces.extractTitle(from: "<html><head><title>Trip &amp; Budget</title></head></html>"),
            "Trip & Budget"
        )
        XCTAssertEqual(
            NanoMuseSpaces.extractTitle(from: "<TITLE lang=\"en\">\n  Weekly\t  Review\n</TITLE >"),
            "Weekly Review"
        )
        XCTAssertEqual(
            NanoMuseSpaces.extractTitle(from: "<!-- <title>Ignored</title> --><title>Real &lt;App&gt;</title>"),
            "Real <App>"
        )
        XCTAssertEqual(
            NanoMuseSpaces.extractTitle(from: "<title>Tom &amp;amp; Jerry</title>"),
            "Tom &amp; Jerry"
        )
        XCTAssertEqual(
            NanoMuseSpaces.extractTitle(from: "<titlebar>Not a title</titlebar><title>Actual</title>"),
            "Actual"
        )
        XCTAssertEqual(
            NanoMuseSpaces.extractTitle(from: "<p>İstanbul</p><title>Trip</title>"),
            "Trip"
        )
        XCTAssertNil(NanoMuseSpaces.extractTitle(from: "<html><body>No title here</body></html>"))
        XCTAssertNil(NanoMuseSpaces.extractTitle(from: "<title>   \n\t  </title>"))
        XCTAssertNil(NanoMuseSpaces.extractTitle(from: "<title/>"))

        let longTitle = String(repeating: "x", count: 120)
        let extracted = NanoMuseSpaces.extractTitle(from: "<title>\(longTitle)</title>")
        XCTAssertNotNil(extracted)
        XCTAssertEqual(extracted?.count, NanoMuseSpaces.maxTitleLength)
        XCTAssertTrue(extracted?.hasSuffix("…") == true)
    }

    func testReadTitleSurvivesInvalidUTF8AndMissingFile() throws {
        let missing = tempRoot.appendingPathComponent("does-not-exist.html")
        XCTAssertNil(NanoMuseSpaces.readTitle(from: missing))

        let badBytesFile = tempRoot.appendingPathComponent("mixed.html")
        var data = Data("<title>预算表</title>".utf8)
        data.append(contentsOf: [0xFF, 0xFE, 0x80])
        try data.write(to: badBytesFile)
        XCTAssertEqual(NanoMuseSpaces.readTitle(from: badBytesFile), "预算表")
    }

    // MARK: - Scanning, symlinks, account scope, sorting

    func testScanMissingAndEmptySpacesDirectory() throws {
        let ws = tempRoot.appendingPathComponent("ws", isDirectory: true)
        try FileManager.default.createDirectory(at: ws, withIntermediateDirectories: true)
        XCTAssertTrue(NanoMuseSpaces.scanWorkspace(ws, sessionId: "s1").isEmpty)

        let spaces = ws.appendingPathComponent("spaces", isDirectory: true)
        try FileManager.default.createDirectory(at: spaces, withIntermediateDirectories: true)
        XCTAssertTrue(NanoMuseSpaces.scanWorkspace(ws, sessionId: "s1").isEmpty)
    }

    func testScanFiltersInvalidEntriesSymlinksAndMissingIndex() throws {
        let fm = FileManager.default
        let ws = tempRoot.appendingPathComponent("ws", isDirectory: true)
        let spaces = ws.appendingPathComponent("spaces", isDirectory: true)
        try fm.createDirectory(at: spaces, withIntermediateDirectories: true)

        // Valid space with title
        try writeSpace(in: ws, name: "budget", html: "<html><title>Monthly Budget</title></html>")
        // Valid space without title (falls back to folder name)
        try writeSpace(in: ws, name: "notes", html: "<html><body>Plain</body></html>")
        // Missing index.html
        try fm.createDirectory(at: spaces.appendingPathComponent("empty-app"), withIntermediateDirectories: true)
        // index.html is a directory
        try fm.createDirectory(
            at: spaces.appendingPathComponent("dir-index/index.html"),
            withIntermediateDirectories: true
        )
        // Invalid directory names
        try writeSpace(in: ws, name: "BadName", html: "<title>Upper</title>")
        try writeSpace(in: ws, name: "bad_name", html: "<title>Underscore</title>")
        try writeSpace(in: ws, name: "-leading", html: "<title>Dash</title>")

        // Symlinked space directory pointing outside workspace
        let outside = tempRoot.appendingPathComponent("outside", isDirectory: true)
        try fm.createDirectory(at: outside, withIntermediateDirectories: true)
        try Data("<title>Escape</title>".utf8).write(to: outside.appendingPathComponent("index.html"))
        try fm.createSymbolicLink(at: spaces.appendingPathComponent("linked-dir"), withDestinationURL: outside)

        // Broken symlink
        try fm.createSymbolicLink(
            at: spaces.appendingPathComponent("broken-link"),
            withDestinationURL: tempRoot.appendingPathComponent("nope")
        )

        // Symlinked index.html inside a valid directory
        let linkedFileDir = spaces.appendingPathComponent("linked-file", isDirectory: true)
        try fm.createDirectory(at: linkedFileDir, withIntermediateDirectories: true)
        try fm.createSymbolicLink(
            at: linkedFileDir.appendingPathComponent("index.html"),
            withDestinationURL: outside.appendingPathComponent("index.html")
        )

        let found = NanoMuseSpaces.scanWorkspace(ws, sessionId: "s1", sessionTitle: "Main")
        XCTAssertEqual(Set(found.map(\.name)), ["budget", "notes"])
        let byName = Dictionary(uniqueKeysWithValues: found.map { ($0.name, $0) })
        XCTAssertEqual(byName["budget"]?.title, "Monthly Budget")
        XCTAssertEqual(byName["budget"]?.minisURLString, "minis://workspace/spaces/budget/index.html")
        XCTAssertEqual(byName["notes"]?.title, "notes")
    }

    func testScanSkipsSymlinkedSpacesRoot() throws {
        let fm = FileManager.default
        let ws = tempRoot.appendingPathComponent("ws", isDirectory: true)
        try fm.createDirectory(at: ws, withIntermediateDirectories: true)
        let outsideSpaces = tempRoot.appendingPathComponent("real-spaces/demo", isDirectory: true)
        try fm.createDirectory(at: outsideSpaces, withIntermediateDirectories: true)
        try Data("<title>Demo</title>".utf8).write(to: outsideSpaces.appendingPathComponent("index.html"))
        try fm.createSymbolicLink(
            at: ws.appendingPathComponent("spaces"),
            withDestinationURL: tempRoot.appendingPathComponent("real-spaces")
        )
        XCTAssertTrue(NanoMuseSpaces.scanWorkspace(ws, sessionId: "s1").isEmpty)
    }

    func testScanRespectsVisibleSessionsAndSortsStably() throws {
        let base = tempRoot.appendingPathComponent("minis", isDirectory: true)
        let wsA = base.appendingPathComponent("s-a/workspace", isDirectory: true)
        let wsB = base.appendingPathComponent("s-b/workspace", isDirectory: true)
        let wsHidden = base.appendingPathComponent("s-hidden/workspace", isDirectory: true)

        let tOld = Date(timeIntervalSince1970: 1_700_000_000)
        let tSame = Date(timeIntervalSince1970: 1_700_001_000)
        let tNew = Date(timeIntervalSince1970: 1_700_002_000)

        try writeSpace(in: wsA, name: "zeta", html: "<title>Zeta</title>", modified: tSame)
        try writeSpace(in: wsA, name: "alpha", html: "<title>Alpha</title>", modified: tSame)
        try writeSpace(in: wsB, name: "alpha", html: "<title>Alpha B</title>", modified: tSame)
        try writeSpace(in: wsB, name: "newest", html: "<title>Newest</title>", modified: tNew)
        try writeSpace(in: wsA, name: "oldest", html: "<title>Oldest</title>", modified: tOld)
        try writeSpace(in: wsHidden, name: "secret", html: "<title>Secret</title>", modified: tNew)

        let found = NanoMuseSpaces.scan(base: base, titles: ["s-a": "Chat A", "s-b": "Chat B"])
        XCTAssertEqual(
            found.map(\.id),
            ["s-b/newest", "s-a/alpha", "s-b/alpha", "s-a/zeta", "s-a/oldest"]
        )
    }

    func testLargeNumberOfSpacesSortsDeterministicallyAndRespectsCap() throws {
        let ws = tempRoot.appendingPathComponent("many", isDirectory: true)
        let sameDate = Date(timeIntervalSince1970: 1_700_000_000)
        for i in (0..<30).reversed() {
            let name = String(format: "space-%03d", i)
            try writeSpace(in: ws, name: name, html: "<title>Space \(i)</title>", modified: sameDate)
        }
        let capped = NanoMuseSpaces.scanWorkspace(ws, sessionId: "s1", maxEntries: 10)
        XCTAssertEqual(capped.count, 10)
        XCTAssertEqual(capped.map(\.name), (0..<10).map { String(format: "space-%03d", $0) })
    }

    func testPromptSentenceMentionsSpacesPathAndMinisLink() {
        XCTAssertTrue(NanoMuseSpaces.promptSentence.contains("/var/minis/workspace/spaces/<name>/index.html"))
        XCTAssertTrue(NanoMuseSpaces.promptSentence.contains("minis://workspace/spaces/<name>/index.html"))
    }

    // MARK: - Helpers

    private func writeSpace(
        in workspace: URL,
        name: String,
        html: String,
        modified: Date? = nil
    ) throws {
        let dir = workspace
            .appendingPathComponent("spaces", isDirectory: true)
            .appendingPathComponent(name, isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let index = dir.appendingPathComponent("index.html", isDirectory: false)
        try Data(html.utf8).write(to: index)
        if let modified {
            try FileManager.default.setAttributes([.modificationDate: modified], ofItemAtPath: index.path)
        }
    }
}
