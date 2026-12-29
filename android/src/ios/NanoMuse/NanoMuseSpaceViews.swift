import ImageIO
import SwiftUI

/// Library and the drawer share the same account, pins and preview lifecycle.
@MainActor
final class NanoMuseSpaceStore: ObservableObject {
    @Published private(set) var pins: [NanoMuseSpaceID] = []
    @Published var preview: NanoMuseSpacePreview?
    @Published var missing = false
    private var account = ""
    private var generation = 0

    private var storage: NanoMuseSpacePins {
        NanoMuseSpacePins(defaults: .standard, accountDirectory: NanoMuseAccountData.dirName(account))
    }

    init() { reload() }

    func reload() {
        generation += 1
        preview = nil
        missing = false
        account = NanoMuseAccountData.shared.current
        pins = storage.items
    }

    func change(_ id: NanoMuseSpaceID, pin: Bool) {
        guard id.valid, account == NanoMuseAccountData.shared.current, pins.contains(id) != pin else { return }
        if pin { pins.append(id) } else { pins.removeAll { $0 == id } }
        storage.items = pins
    }

    func open(_ id: NanoMuseSpaceID, onMissing: (() async -> Void)? = nil) {
        let files = NanoMuseSpaceFiles(base: AIChatViewModel.minisPersistentBase, id: id)
        let space = NanoMuseSpacePreview(files: files, account: account)
        Task { [generation] in
            let visible = await space.visible()
            guard generation == self.generation else { return }
            guard visible, let link = NanoMuseSpaces.minisURL(name: id.name),
                  let file = resolveMinisFileURL(url: link, sessionId: id.sessionId),
                  file.path == files.page.path,
                  NanoMuseSpaces.contains(workspace: files.workspace, file: file) else {
                missing = true
                await onMissing?()
                return
            }
            preview = space
        }
    }
}

struct NanoMuseSpaceIcon: View {
    let id: NanoMuseSpaceID
    var visible = true
    @State private var image: UIImage?

    var body: some View {
        let size: CGFloat = 30
        // nanoMuse: Use NanoMuseBrandMark's corner radius only for PNGs.
        let shape = image == nil
            ? RoundedRectangle(cornerRadius: 8)
            : RoundedRectangle(cornerRadius: size * 0.27, style: .continuous)
        Color(red: 0.263, green: 0.349, blue: 0.522)
            .frame(width: size, height: size)
            .overlay(alignment: .center) {
                if let image {
                    Image(uiImage: image).resizable().scaledToFill()
                } else {
                    Text(String(id.name.prefix(1))).font(.headline).foregroundStyle(.white)
                }
            }
            .clipShape(shape)
            .accessibilityHidden(true)
            .task(id: visible ? id : nil) {
                image = nil
                guard visible else { return }
                let files = NanoMuseSpaceFiles(base: AIChatViewModel.minisPersistentBase, id: id)
                let icon = await Task.detached(priority: .utility) { Self.decode(files.icon()) }.value
                if !Task.isCancelled { image = icon }
            }
    }

    nonisolated static func decode(_ data: Data?) -> UIImage? {
        guard let data, let source = CGImageSourceCreateWithData(data as CFData, nil),
              CGImageSourceGetType(source) as String? == "public.png",
              CGImageSourceGetStatus(source) == .statusComplete,
              let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
              let width = properties[kCGImagePropertyPixelWidth] as? Int, (1...16384).contains(width),
              let height = properties[kCGImagePropertyPixelHeight] as? Int, (1...16384).contains(height),
              let icon = CGImageSourceCreateThumbnailAtIndex(source, 0, [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceShouldCacheImmediately: true,
                kCGImageSourceThumbnailMaxPixelSize: 160,
              ] as CFDictionary) else { return nil }
        return UIImage(cgImage: icon)
    }
}
