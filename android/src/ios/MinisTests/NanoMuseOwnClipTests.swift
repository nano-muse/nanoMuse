//
//  NanoMuseOwnClipTests.swift
//  MinisTests
//
//  Tests for animated GIF inspection and own-clip validation rules (#1047).
//

import Foundation
import UniformTypeIdentifiers
import XCTest
@testable import Minis

final class NanoMuseOwnClipTests: XCTestCase {

    func testFailedReplacementKeepsTheClipAndAllowsRetry() throws {
        let fm = FileManager.default
        let dir = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try fm.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: dir) }
        let clip = dir.appendingPathComponent("own-clip.gif")
        let pending = dir.appendingPathComponent("pending.gif")
        let original = gifData()
        let replacement = gifData(frameDelaysCs: [20, 30])
        try original.write(to: clip)
        XCTAssertThrowsError(try NanoMuseOwnClip.installClip(pending, at: clip))
        XCTAssertEqual(try Data(contentsOf: clip), original)
        try replacement.write(to: pending)
        try NanoMuseOwnClip.installClip(pending, at: clip)
        XCTAssertEqual(try Data(contentsOf: clip), replacement)
        XCTAssertFalse(fm.fileExists(atPath: pending.path))
    }

    private func gifData(
        width: Int = 2,
        height: Int = 2,
        frameDelaysCs: [Int] = [10, 10],
        lzwMinCodeSize: UInt8 = 2,
        includeNetscape: Bool = true,
        includeTrailer: Bool = true,
        extraImageDataBytes: Int = 0
    ) -> Data {
        var data = Data()
        data.append(contentsOf: Array("GIF89a".utf8))
        data.append(UInt8(width & 0xFF))
        data.append(UInt8((width >> 8) & 0xFF))
        data.append(UInt8(height & 0xFF))
        data.append(UInt8((height >> 8) & 0xFF))
        data.append(0x80) // Global color table of 2 entries (6 bytes)
        data.append(0x00)
        data.append(0x00)
        data.append(contentsOf: [0, 0, 0, 255, 255, 255])
        if includeNetscape {
            data.append(contentsOf: [0x21, 0xFF, 11])
            data.append(contentsOf: Array("NETSCAPE2.0".utf8))
            data.append(contentsOf: [3, 1, 0, 0, 0])
        }
        for delayCs in frameDelaysCs {
            if delayCs >= 0 {
                data.append(contentsOf: [0x21, 0xF9, 4, 0x00])
                data.append(UInt8(delayCs & 0xFF))
                data.append(UInt8((delayCs >> 8) & 0xFF))
                data.append(contentsOf: [0x00, 0x00])
            }
            data.append(0x2C)
            data.append(contentsOf: [0, 0, 0, 0])
            data.append(UInt8(width & 0xFF))
            data.append(UInt8((width >> 8) & 0xFF))
            data.append(UInt8(height & 0xFF))
            data.append(UInt8((height >> 8) & 0xFF))
            data.append(0x00)
            data.append(lzwMinCodeSize)
            data.append(contentsOf: [2, 0x4C, 0x01])
            var left = extraImageDataBytes
            while left > 0 {
                let chunk = min(left, 255)
                data.append(UInt8(chunk))
                data.append(Data(count: chunk))
                left -= chunk
            }
            data.append(0x00)
        }
        if includeTrailer { data.append(0x3B) }
        return data
    }

    func testCheckAcceptsVideosAndAnimatedGifsWithinLimits() {
        let gif = NanoMuseOwnClip.gifType
        XCTAssertNil(NanoMuseOwnClip.check(.init(container: UTType.mpeg4Movie.identifier, codec: "avc1", durationMs: 8_000, bytes: 4_000_000)))
        XCTAssertNil(NanoMuseOwnClip.check(.init(container: gif, codec: gif, durationMs: 4_000, bytes: 1_500_000)))
        XCTAssertNil(NanoMuseOwnClip.check(.init(container: gif, codec: gif, durationMs: 15_999, bytes: NanoMuseOwnClip.maxBytes)))

        XCTAssertEqual(
            NanoMuseOwnClip.check(.init(container: gif, codec: gif, durationMs: 16_000, bytes: 500_000)),
            .tooLong
        )
        XCTAssertEqual(
            NanoMuseOwnClip.check(.init(container: gif, codec: gif, durationMs: 4_000, bytes: NanoMuseOwnClip.maxBytes + 1)),
            .tooLarge
        )
        XCTAssertEqual(
            NanoMuseOwnClip.check(.init(container: gif, codec: nil, durationMs: nil, bytes: 100_000)),
            .format
        )
        XCTAssertEqual(
            NanoMuseOwnClip.check(.init(container: UTType.mpeg4Movie.identifier, codec: gif, durationMs: 4_000, bytes: 100_000)),
            .format
        )
        XCTAssertEqual(
            NanoMuseOwnClip.check(.init(container: gif, codec: "avc1", durationMs: 4_000, bytes: 100_000)),
            .format
        )
        XCTAssertEqual(
            NanoMuseOwnClip.check(.init(container: gif, codec: gif, durationMs: 0, bytes: 100_000)),
            .format
        )
    }

    func testGifInspectorParsesAnimatedAndNormalizesShortDelays() {
        let animated = gifData(width: 64, height: 48, frameDelaysCs: [5, 8, 12])
        XCTAssertEqual(
            NanoMuseGifInspector.inspect(animated, maxBytes: NanoMuseOwnClip.maxBytes),
            .animated(width: 64, height: 48, frameCount: 3, durationMs: 250, bytes: Int64(animated.count))
        )

        let fast = gifData(frameDelaysCs: [0, 1])
        XCTAssertEqual(
            NanoMuseGifInspector.inspect(fast, maxBytes: NanoMuseOwnClip.maxBytes),
            .animated(width: 2, height: 2, frameCount: 2, durationMs: 200, bytes: Int64(fast.count))
        )
    }

    func testGifInspectorRejectsStaticCorruptBombAndOversized() {
        let staticGif = gifData(frameDelaysCs: [10])
        XCTAssertEqual(
            NanoMuseGifInspector.inspect(staticGif, maxBytes: NanoMuseOwnClip.maxBytes),
            .staticGif(width: 2, height: 2)
        )

        let truncated = gifData().prefix(20)
        XCTAssertEqual(
            NanoMuseGifInspector.inspect(Data(truncated), maxBytes: NanoMuseOwnClip.maxBytes),
            .invalid
        )

        let badLzw = gifData(lzwMinCodeSize: 12)
        XCTAssertEqual(
            NanoMuseGifInspector.inspect(badLzw, maxBytes: NanoMuseOwnClip.maxBytes),
            .invalid
        )

        let bomb = gifData(width: 5000, height: 5000)
        XCTAssertEqual(
            NanoMuseGifInspector.inspect(bomb, maxBytes: NanoMuseOwnClip.maxBytes),
            .invalid
        )

        let large = gifData(extraImageDataBytes: 400)
        XCTAssertEqual(
            NanoMuseGifInspector.inspect(large, maxBytes: 100),
            .tooLarge
        )
    }

    func testGifInspectorURLAndExtensionHelper() throws {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("nm-gif-test-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }

        let animatedURL = dir.appendingPathComponent("ok.gif")
        let animated = gifData(frameDelaysCs: [10, 20])
        try animated.write(to: animatedURL)
        XCTAssertEqual(
            NanoMuseGifInspector.inspect(url: animatedURL, maxBytes: NanoMuseOwnClip.maxBytes),
            .animated(width: 2, height: 2, frameCount: 2, durationMs: 300, bytes: Int64(animated.count))
        )

        let nonGifURL = dir.appendingPathComponent("video.mp4")
        try Data("ftypisom".utf8).write(to: nonGifURL)
        XCTAssertNil(NanoMuseGifInspector.inspect(url: nonGifURL, maxBytes: NanoMuseOwnClip.maxBytes))

        let hugeURL = dir.appendingPathComponent("huge.gif")
        try gifData(extraImageDataBytes: 400).write(to: hugeURL)
        XCTAssertEqual(NanoMuseGifInspector.inspect(url: hugeURL, maxBytes: 100), .tooLarge)

        XCTAssertTrue(NanoMuseOwnClip.isGifURL(animatedURL))
        XCTAssertTrue(NanoMuseOwnClip.isGifURL(dir.appendingPathComponent("UPPER.GIF")))
        XCTAssertFalse(NanoMuseOwnClip.isGifURL(nonGifURL))
    }
}
