import Foundation
import UIKit
import UniformTypeIdentifiers

/// Processes NSExtensionItems from the share sheet, saves files to the shared
/// container, and writes a PendingShare for the main app to consume.
final class ShareViewModel {
    private var pendingItems: [PendingShare.Item] = []
    private let inlineTextLimit = 1000

    /// Process all extension items from the share context.
    func processExtensionItems(_ extensionItems: [NSExtensionItem]) async {
        pendingItems.removeAll()

        let fm = FileManager.default
        if let dir = SharedContainerStore.sharedFileDirectory {
            try? fm.createDirectory(at: dir, withIntermediateDirectories: true)
        }

        for extensionItem in extensionItems {
            let countBeforeItem = pendingItems.count
            if let attachments = extensionItem.attachments {
                for provider in attachments {
                    let hasURL = provider.hasItemConformingToTypeIdentifier(UTType.url.identifier)
                    let hasText = provider.hasItemConformingToTypeIdentifier(UTType.plainText.identifier)
                    if hasURL {
                        await processURL(provider)
                        if hasText {
                            // Apps like X / Safari often publish both public.url and public.plain-text
                            // on the same provider; capture non-duplicate tweet/page text as well.
                            await processText(provider)
                        }
                    } else if hasText {
                        await processText(provider)
                    } else if provider.hasItemConformingToTypeIdentifier(UTType.image.identifier) {
                        await processImage(provider)
                    } else if provider.hasItemConformingToTypeIdentifier(UTType.movie.identifier) {
                        await processVideo(provider)
                    } else if provider.hasItemConformingToTypeIdentifier(UTType.item.identifier) {
                        await processFile(provider)
                    }
                }
            }
            if pendingItems.count == countBeforeItem,
               let fallback = extensionItem.attributedContentText?.string.trimmingCharacters(in: .whitespacesAndNewlines),
               !fallback.isEmpty {
                appendTextItem(fallback)
            }
        }
    }

    /// Save pending share and return true on success.
    /// [T-share-buffer-merge] MERGE with any unconsumed previous share instead
    /// of overwriting it. Rapid consecutive shares (user shares screenshot A,
    /// then B a few seconds later, before the main app ran
    /// processPendingShare) used to silently lose A: this save() replaced the
    /// App Group record wholesale. Attachment file names are UUID-suffixed so
    /// the merged item lists never collide on disk. The 300s window matches
    /// checkForPendingShare's staleness cutoff; anything older is abandoned
    /// content whose files the main app will clean up.
    func save() -> Bool {
        guard !pendingItems.isEmpty else { return false }
        var items = pendingItems
        if let existing = SharedContainerStore.loadPendingShare(),
           Date().timeIntervalSince(existing.timestamp) < 300 {
            NSLog("[ShareExt] save: merging %d existing unconsumed items with %d new",
                  existing.items.count, pendingItems.count)
            items = existing.items + items
        }
        let share = PendingShare(items: items, timestamp: Date())
        SharedContainerStore.savePendingShare(share)
        return true
    }

    // MARK: - Processors

    private func processURL(_ provider: NSItemProvider) async {
        guard let item = try? await provider.loadItem(forTypeIdentifier: UTType.url.identifier) else { return }
        let resolvedURL: URL?
        if let url = item as? URL {
            resolvedURL = url
        } else if let nsurl = item as? NSURL {
            resolvedURL = nsurl as URL
        } else if let str = item as? String {
            resolvedURL = URL(string: str.trimmingCharacters(in: .whitespacesAndNewlines))
        } else if let data = item as? Data {
            if let str = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines),
               let u = URL(string: str) {
                resolvedURL = u
            } else if let plist = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [Any],
                      let first = plist.first as? String,
                      let u = URL(string: first) {
                resolvedURL = u
            } else {
                resolvedURL = nil
            }
        } else {
            resolvedURL = nil
        }

        guard let url = resolvedURL else { return }

        // file:// URLs are local files — treat as file attachment, not inline text
        if url.isFileURL {
            await copyFileToShared(from: url)
            return
        }

        appendInlineTextIfUnique(url.absoluteString)
    }

    /// Copy a local file URL to the shared container as an attachment.
    private func copyFileToShared(from url: URL) async {
        let accessed = url.startAccessingSecurityScopedResource()
        defer { if accessed { url.stopAccessingSecurityScopedResource() } }

        // If it's an image, process through image pipeline for JPEG conversion
        let ext = url.pathExtension.lowercased()
        if ["jpg", "jpeg", "png", "gif", "webp", "heic"].contains(ext),
           let data = try? Data(contentsOf: url),
           let image = UIImage(data: data) {
            let fileName = "shared-image-\(UUID().uuidString.prefix(8)).jpg"
            if let dir = SharedContainerStore.sharedFileDirectory,
               let jpegData = image.jpegData(compressionQuality: 0.85) {
                let fileURL = dir.appendingPathComponent(fileName)
                try? jpegData.write(to: fileURL)
                pendingItems.append(.init(kind: .attachment, value: fileName))
            }
            return
        }

        // General file copy
        let fileName = "shared-\(UUID().uuidString.prefix(8))_\(url.lastPathComponent)"
        if let dir = SharedContainerStore.sharedFileDirectory {
            let destURL = dir.appendingPathComponent(fileName)
            try? FileManager.default.copyItem(at: url, to: destURL)
            pendingItems.append(.init(kind: .attachment, value: fileName))
        }
    }

    private func processText(_ provider: NSItemProvider) async {
        guard let item = try? await provider.loadItem(forTypeIdentifier: UTType.plainText.identifier) else { return }
        let rawText: String?
        if let str = item as? String {
            rawText = str
        } else if let attr = item as? NSAttributedString {
            rawText = attr.string
        } else if let data = item as? Data {
            rawText = String(data: data, encoding: .utf8)
        } else if let url = item as? URL {
            rawText = url.absoluteString
        } else {
            rawText = nil
        }
        guard let text = rawText?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty else { return }
        appendTextItem(text)
    }

    private func appendInlineTextIfUnique(_ text: String) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        if !pendingItems.contains(where: { $0.kind == .inlineText && $0.value == trimmed }) {
            pendingItems.append(.init(kind: .inlineText, value: trimmed))
        }
    }

    private func appendTextItem(_ text: String) {
        if text.count <= inlineTextLimit {
            appendInlineTextIfUnique(text)
        } else {
            let fileName = "shared-text-\(UUID().uuidString.prefix(8)).txt"
            if let dir = SharedContainerStore.sharedFileDirectory {
                let fileURL = dir.appendingPathComponent(fileName)
                try? text.write(to: fileURL, atomically: true, encoding: .utf8)
                pendingItems.append(.init(kind: .attachment, value: fileName))
            }
        }
    }

    private func processImage(_ provider: NSItemProvider) async {
        if let item = try? await provider.loadItem(forTypeIdentifier: UTType.image.identifier) {
            var image: UIImage?
            if let uiImage = item as? UIImage {
                image = uiImage
            } else if let imageData = item as? Data {
                image = UIImage(data: imageData)
            } else if let url = item as? URL, let data = try? Data(contentsOf: url) {
                image = UIImage(data: data)
            }

            if let image {
                let fileName = "shared-image-\(UUID().uuidString.prefix(8)).jpg"
                if let dir = SharedContainerStore.sharedFileDirectory,
                   let jpegData = image.jpegData(compressionQuality: 0.85) {
                    let fileURL = dir.appendingPathComponent(fileName)
                    try? jpegData.write(to: fileURL)
                    pendingItems.append(.init(kind: .attachment, value: fileName))
                }
            }
        }
    }

    private func processVideo(_ provider: NSItemProvider) async {
        guard let item = try? await provider.loadItem(forTypeIdentifier: UTType.movie.identifier),
              let url = item as? URL else { return }

        let accessed = url.startAccessingSecurityScopedResource()
        defer { if accessed { url.stopAccessingSecurityScopedResource() } }

        let ext = url.pathExtension.lowercased()
        let suffix = ext.isEmpty ? "mov" : ext
        let fileName = "shared-video-\(UUID().uuidString.prefix(8)).\(suffix)"
        if let dir = SharedContainerStore.sharedFileDirectory {
            let destURL = dir.appendingPathComponent(fileName)
            try? FileManager.default.copyItem(at: url, to: destURL)
            pendingItems.append(.init(kind: .attachment, value: fileName))
        }
    }

    private func processFile(_ provider: NSItemProvider) async {
        guard let item = try? await provider.loadItem(forTypeIdentifier: UTType.item.identifier),
              let url = item as? URL else { return }

        let accessed = url.startAccessingSecurityScopedResource()
        defer { if accessed { url.stopAccessingSecurityScopedResource() } }

        let fileName = "shared-\(UUID().uuidString.prefix(8))_\(url.lastPathComponent)"
        if let dir = SharedContainerStore.sharedFileDirectory {
            let destURL = dir.appendingPathComponent(fileName)
            try? FileManager.default.copyItem(at: url, to: destURL)
            pendingItems.append(.init(kind: .attachment, value: fileName))
        }
    }
}
