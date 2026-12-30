import ImageIO
import SwiftUI

/// Library and the drawer share the same account, pins and preview lifecycle.
@MainActor
final class NanoMuseSpaceStore: ObservableObject {
    @Published private(set) var pins: [NanoMuseSpaceID] = []
    @Published var preview: NanoMuseSpacePreview?
    @Published var missing = false
    private(set) var generation = 0
    private var request = 0
    private var account = ""
    private let defaults: UserDefaults

    private var storage: NanoMuseSpacePins {
        NanoMuseSpacePins(defaults: defaults, accountDirectory: NanoMuseAccountData.dirName(account))
    }

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        reload()
    }

    func reload() {
        generation += 1
        preview = nil
        missing = false
        account = NanoMuseAccountData.shared.current
        pins = storage.items
    }

    // A menu can outlive the row that presented it, even across an account switch.
    func current(_ origin: Int) -> Bool {
        origin == generation && account == NanoMuseAccountData.shared.current && !SessionLockStore.shared.appIsLocked
    }

    func change(_ id: NanoMuseSpaceID, pin: Bool, origin: Int) {
        guard current(origin), id.valid, pins.contains(id) != pin else { return }
        if pin && (!NanoMuseSync.shared.shows(id.sessionId) || SessionLockStore.shared.isVisuallyLocked(id.sessionId)) { return }
        if pin { pins.append(id) } else { pins.removeAll { $0 == id } }
        storage.items = pins
    }

    func open(_ id: NanoMuseSpaceID, origin: Int, onMissing: (() async -> Void)? = nil) {
        guard current(origin), id.valid else { return }
        request += 1
        missing = false
        let files = NanoMuseSpaceFiles(base: AIChatViewModel.minisPersistentBase, id: id)
        let space = NanoMuseSpacePreview(files: files, account: account)
        Task { [request] in
            let visible = await space.visible()
            guard request == self.request, current(origin) else { return }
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

/// Do not create the web view or its state bridge until the owning chat is unlocked.
struct NanoMuseSpaceSheet: View {
    let space: NanoMuseSpacePreview
    @ObservedObject private var locks = SessionLockStore.shared

    var body: some View {
        ZStack {
            if space.accessible {
                MinisHTMLPreviewView(fileURL: space.files.page, space: space)
                    .task {
                        let sid = space.id.sessionId
                        guard locks.isProtectionActive(for: sid), locks.idleTimeoutSeconds > 0 else { return }
                        while !Task.isCancelled && locks.isCurrentlyUnlocked(sid) {
                            do { try await Task.sleep(for: .seconds(1)) } catch { return }
                            locks.relockIfIdleExpired(sid)
                        }
                    }
            }
            if !locks.appIsLocked {
                SessionLockGateOverlay(sessionId: space.id.sessionId)
            }
            if locks.appIsLocked || locks.showPrivacyScreen {
                Color(uiColor: .systemBackground).ignoresSafeArea()
            }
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
                let load = Task.detached(priority: .utility) { () -> UIImage? in
                    guard !Task.isCancelled, let data = files.icon(), !Task.isCancelled else { return nil }
                    return Self.decode(data)
                }
                let icon = await withTaskCancellationHandler(operation: { await load.value }, onCancel: { load.cancel() })
                if !Task.isCancelled { image = icon }
            }
    }

    nonisolated static func decode(_ data: Data?) -> UIImage? {
        guard let data, data.count <= NanoMuseSpaceFiles.iconLimit,
              let source = CGImageSourceCreateWithData(data as CFData, [kCGImageSourceShouldCache: false] as CFDictionary),
              CGImageSourceGetType(source) as String? == "public.png",
              CGImageSourceGetStatus(source) == .statusComplete,
              let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
              let width = properties[kCGImagePropertyPixelWidth] as? Int, (1...16384).contains(width),
              let height = properties[kCGImagePropertyPixelHeight] as? Int, (1...16384).contains(height),
              // A very large solid PNG can fit in the file budget but still cost hundreds of MB to decode.
              width * height <= 4096 * 4096,
              let icon = CGImageSourceCreateThumbnailAtIndex(source, 0, [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceShouldCacheImmediately: true,
                kCGImageSourceThumbnailMaxPixelSize: 160,
              ] as CFDictionary) else { return nil }
        return UIImage(cgImage: icon)
    }
}
