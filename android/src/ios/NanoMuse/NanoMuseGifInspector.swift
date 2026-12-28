//
//  NanoMuseGifInspector.swift
//  nanoMuse
//
//  Pure GIF87a / GIF89a header and block inspector for NanoMuseOwnClip.
//  Mirrors Android's GifClip.kt: inspects block framing without decompressing
//  LZW pixel streams so static, overlong, oversized, bomb-dimension or
//  truncated GIFs are rejected before decoding frames.
//

import Foundation

enum NanoMuseGifInspector {
    static let maxDimension = 4096
    static let maxFrames = 1000
    static let defaultFrameDelayMs: Int64 = 100
    static let overLimitDurationMs: Int64 = 16_000

    struct Screen: Equatable {
        let width: Int
        let height: Int
    }

    enum Inspection: Equatable {
        case animated(width: Int, height: Int, frameCount: Int, durationMs: Int64, bytes: Int64)
        case staticGif(width: Int, height: Int)
        case tooLarge
        case invalid
    }

    static func isGifMagic(_ data: Data) -> Bool {
        data.withUnsafeBytes { buf in
            guard buf.count >= 6 else { return false }
            return buf[0] == 0x47 && buf[1] == 0x49 && buf[2] == 0x46 && buf[3] == 0x38
                && (buf[4] == 0x37 || buf[4] == 0x39) && buf[5] == 0x61
        }
    }

    /// Matches browser, Skia and Apple ImageIO GIF delay normalization.
    static func normalizedDelayMs(centiseconds: Int) -> Int64 {
        let rawMs = Int64(centiseconds) * 10
        return rawMs <= 10 ? defaultFrameDelayMs : rawMs
    }

    static func normalizedDelaySeconds(_ rawSeconds: Double) -> Double {
        rawSeconds <= 0.011 ? 0.1 : rawSeconds
    }

    static func readScreen(_ data: Data) -> Screen? {
        guard isGifMagic(data) else { return nil }
        return data.withUnsafeBytes { buf in
            guard buf.count >= 13 else { return nil }
            let width = Int(buf[6]) | (Int(buf[7]) << 8)
            let height = Int(buf[8]) | (Int(buf[9]) << 8)
            guard (1...maxDimension).contains(width), (1...maxDimension).contains(height) else {
                return nil
            }
            return Screen(width: width, height: height)
        }
    }

    static func inspect(_ data: Data, maxBytes: Int64) -> Inspection {
        guard let screen = readScreen(data) else { return .invalid }
        let byteCount = Int64(data.count)
        if byteCount > maxBytes {
            return .tooLarge
        }

        return data.withUnsafeBytes { buf in
            var pos = 13
            let end = buf.count

            let screenPacked = buf[10]
            if (screenPacked & 0x80) != 0 {
                let gctBytes = 3 * (1 << (Int(screenPacked & 0x07) + 1))
                guard pos + gctBytes <= end else { return .invalid }
                pos += gctBytes
            }

            func skipSubBlocks() -> Bool {
                while true {
                    guard pos < end else { return false }
                    let size = Int(buf[pos])
                    pos += 1
                    if size == 0 { return true }
                    guard pos + size <= end else { return false }
                    pos += size
                }
            }

            func skipSubBlocksRequireNonEmpty() -> Bool {
                var hadAny = false
                while true {
                    guard pos < end else { return false }
                    let size = Int(buf[pos])
                    pos += 1
                    if size == 0 { return hadAny }
                    hadAny = true
                    guard pos + size <= end else { return false }
                    pos += size
                }
            }

            var frameCount = 0
            var durationMs: Int64 = 0
            var hasPendingGce = false
            var pendingDelayCs = 0

            while pos < end {
                let introducer = buf[pos]
                pos += 1
                if introducer == 0x3B { break }
                if introducer == 0x00 { continue }

                switch introducer {
                case 0x21:
                    guard pos < end else { return .invalid }
                    let label = buf[pos]
                    pos += 1
                    if label == 0xF9 {
                        guard pos < end else { return .invalid }
                        let size = Int(buf[pos])
                        pos += 1
                        if size == 4 {
                            guard pos + 4 <= end else { return .invalid }
                            pendingDelayCs = Int(buf[pos + 1]) | (Int(buf[pos + 2]) << 8)
                            hasPendingGce = true
                            pos += 4
                            guard skipSubBlocks() else { return .invalid }
                        } else if size > 0 {
                            guard pos + size <= end else { return .invalid }
                            pos += size
                            guard skipSubBlocks() else { return .invalid }
                        }
                    } else {
                        guard skipSubBlocks() else { return .invalid }
                    }

                case 0x2C:
                    guard pos + 9 <= end else { return .invalid }
                    let imgW = Int(buf[pos + 4]) | (Int(buf[pos + 5]) << 8)
                    let imgH = Int(buf[pos + 6]) | (Int(buf[pos + 7]) << 8)
                    guard (1...maxDimension).contains(imgW), (1...maxDimension).contains(imgH) else {
                        return .invalid
                    }
                    let imgPacked = buf[pos + 8]
                    pos += 9

                    if (imgPacked & 0x80) != 0 {
                        let lctBytes = 3 * (1 << (Int(imgPacked & 0x07) + 1))
                        guard pos + lctBytes <= end else { return .invalid }
                        pos += lctBytes
                    }

                    guard pos < end else { return .invalid }
                    let lzwMinCodeSize = Int(buf[pos])
                    pos += 1
                    guard (2...11).contains(lzwMinCodeSize) else { return .invalid }
                    guard skipSubBlocksRequireNonEmpty() else { return .invalid }

                    frameCount += 1
                    durationMs += hasPendingGce ? normalizedDelayMs(centiseconds: pendingDelayCs) : defaultFrameDelayMs
                    hasPendingGce = false
                    pendingDelayCs = 0

                    if frameCount > maxFrames {
                        return .animated(
                            width: screen.width,
                            height: screen.height,
                            frameCount: frameCount,
                            durationMs: max(durationMs, overLimitDurationMs),
                            bytes: byteCount
                        )
                    }

                default:
                    return .invalid
                }
            }

            if frameCount == 0 { return .invalid }
            if frameCount < 2 { return .staticGif(width: screen.width, height: screen.height) }
            return .animated(
                width: screen.width,
                height: screen.height,
                frameCount: frameCount,
                durationMs: durationMs,
                bytes: byteCount
            )
        }
    }

    static func inspect(url: URL, maxBytes: Int64) -> Inspection? {
        guard let handle = try? FileHandle(forReadingFrom: url) else { return nil }
        defer { try? handle.close() }
        guard let head = try? handle.read(upToCount: 13), head.count >= 6 else { return nil }
        guard isGifMagic(head) else { return nil }
        guard readScreen(head) != nil else { return .invalid }
        let fileSize = ((try? FileManager.default.attributesOfItem(atPath: url.path))?[.size] as? NSNumber)?.int64Value
        if let fileSize, fileSize > maxBytes {
            return .tooLarge
        }
        guard let data = try? Data(contentsOf: url, options: .mappedIfSafe) else { return .invalid }
        return inspect(data, maxBytes: maxBytes)
    }
}
