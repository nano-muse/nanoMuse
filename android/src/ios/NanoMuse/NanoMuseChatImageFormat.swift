import Foundation

/// Identify the bytes of an existing chat image without changing its name or re-encoding it.
enum NanoMuseChatImageFormat: String {
    case jpg, png, gif, webp

    var mimeType: String { self == .jpg ? "image/jpeg" : "image/\(rawValue)" }

    init?(_ data: Data) {
        if data.starts(with: [0xff, 0xd8, 0xff]) {
            self = .jpg
        } else if data.starts(with: [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]) {
            self = .png
        } else if data.starts(with: "GIF87a".utf8) || data.starts(with: "GIF89a".utf8) {
            self = .gif
        } else if data.starts(with: "RIFF".utf8) && data.dropFirst(8).starts(with: "WEBP".utf8) {
            self = .webp
        } else {
            return nil
        }
    }

    /// Sync also carries audio, video and documents. Only correct an image declaration.
    static func mimeType(for data: Data, declared: String) -> String {
        guard declared.lowercased().hasPrefix("image/") else { return declared }
        return Self(data)?.mimeType ?? declared
    }
}
