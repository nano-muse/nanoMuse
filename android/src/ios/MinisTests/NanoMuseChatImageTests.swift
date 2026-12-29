import XCTest
@testable import Minis

final class NanoMuseChatImageTests: XCTestCase {
    private let webp = "UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA"
    private let png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    private let gif = "R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=="

    func testMislabeledUploadsKeepOriginalBytesAndSendTheActualType() throws {
        for (encoded, ext, mime) in [(webp, "jpg", "image/webp"), (png, "gif", "image/png"),
                                     (gif, "png", "image/gif")] {
            let bytes = try XCTUnwrap(Data(base64Encoded: encoded))
            let upload = AIChatViewModel.prepareImageForUpload(bytes, fileExtension: ext, targetMaxBytes: 4096)
            XCTAssertEqual(upload.data, bytes)
            XCTAssertEqual(upload.mimeType, mime)
        }
    }

    func testFailedSizeReductionKeepsTheOriginalFormat() throws {
        let bytes = try XCTUnwrap(Data(base64Encoded: png))
        let upload = AIChatViewModel.prepareImageForUpload(bytes, fileExtension: "jpg", targetMaxBytes: 1)
        XCTAssertEqual(upload.data, bytes)
        XCTAssertEqual(upload.mimeType, "image/png")
    }

    func testReplayCorrectsStaleRecordAndPreservesAttachmentPath() throws {
        let bytes = try XCTUnwrap(Data(base64Encoded: webp))
        let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try bytes.write(to: url)
        defer { try? FileManager.default.removeItem(at: url) }
        let ref = MediaRef(id: "image", relativePath: "photo.jpg", mimeType: "image/jpeg",
                           originalFileName: "photo.jpg", linuxPath: "/var/minis/attachments/photo.jpg")
        let raw = RawMessage(id: "message", sessionId: "chat", role: .user,
                             parts: [.mediaRef(ref)], createdAt: Date())
        let message = raw.toAgentMessage { _ in url }
        guard case .imageData(let data, let mime, let path) = message.parts.first else {
            return XCTFail("The restored message lost its image")
        }
        XCTAssertEqual(data, bytes)
        XCTAssertEqual(mime, "image/webp")
        XCTAssertEqual(path, ref.linuxPath)
    }

    func testOnlyRecognizedImageSignaturesCorrectSyncMetadata() throws {
        let bytes = try XCTUnwrap(Data(base64Encoded: webp))
        XCTAssertEqual(NanoMuseChatImageFormat.mimeType(for: bytes, declared: "image/jpeg"), "image/webp")
        XCTAssertEqual(NanoMuseChatImageFormat.mimeType(for: bytes, declared: "audio/wav"), "audio/wav")
        for invalid in [Data(), Data("RIFF1234WAVE".utf8), Data("GIF89".utf8), Data([0x89, 0x50, 0x4e, 0x47])] {
            XCTAssertNil(NanoMuseChatImageFormat(invalid))
        }
        XCTAssertEqual(NanoMuseChatImageFormat(Data([0xff, 0xd8, 0xff, 0xe0]))?.mimeType, "image/jpeg")
        XCTAssertEqual(NanoMuseChatImageFormat(Data("GIF87a".utf8))?.mimeType, "image/gif")
    }
}
