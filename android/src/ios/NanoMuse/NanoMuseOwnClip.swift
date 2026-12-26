//
//  NanoMuseOwnClip.swift
//  nanoMuse
//
//  A clip of the person's own as the face (#324). One short video from the
//  photo library plays muted in a loop wherever the face moves: for the mood
//  at rest, and for every other mood too, since there is only the one clip.
//  The stills keep their place where a still is shown: a drawn face's mood
//  pictures sit under the clip until its first frame is on screen; with no
//  drawn face the clip's own first frame is the still.
//
//  The clip lives next to the stills as `avatar/own-clip.mp4` with its first
//  frame in `avatar/own-clip.png`, and nowhere else: it is never part of the
//  profile the relay holds (NanoMuseProfileSync reads NanoMuseFaceStore only)
//  and does not follow the account to another device. It survives a new drawn
//  face and a reset to the dragon; only "Default face" removes it.
//  Android: avatar/OwnClip.kt, ui/avatar/OwnClipChooser.kt.
//

import AVFoundation
import ImageIO
import PhotosUI
import SwiftUI
import UIKit
import UniformTypeIdentifiers

@MainActor
final class NanoMuseOwnClip: ObservableObject {
    static let shared = NanoMuseOwnClip()

    /// The longest clip taken, in whole seconds; a clip that rounds down to this is fine.
    nonisolated static let maxSeconds = 15
    /// The largest file taken.
    nonisolated static let maxBytes: Int64 = 30 * 1024 * 1024
    /// The video codecs the system player decodes here, as the four-character codes of the format
    /// description: H.264 in both of its sample entries (Android takes the one MIME type
    /// `video/avc`, the desktop `avc1` and `avc3`) and HEVC.
    nonisolated static let codecs: Set<String> = ["avc1", "avc3", "hvc1", "hev1"]
    /// The containers taken: MP4, QuickTime (MOV), and M4V, as uniform type identifiers.
    nonisolated static let containers: Set<String> = {
        var set: Set<String> = [UTType.mpeg4Movie.identifier, UTType.quickTimeMovie.identifier, "public.mpeg-4"]
        if let m4v = UTType(filenameExtension: "m4v")?.identifier { set.insert(m4v) }
        return set
    }()

    /// The uniform type identifier for animated GIF clips.
    nonisolated static let gifType = UTType.gif.identifier

    enum Kind: Equatable {
        case video, gif
    }

    enum Refusal: Equatable {
        case format, tooLong, tooLarge
    }

    /// What a look at a picked file found; a nil field is one that could not be read.
    struct Probe: Equatable {
        var container: String?
        var codec: String?
        var durationMs: Int64?
        var bytes: Int64?
    }

    /// A clip that passed the checks and was copied in, waiting for "Use" or "Cancel".
    struct Pending: Identifiable {
        let id = UUID()
        let url: URL
        let poster: UIImage?
        let durationMs: Int64
        let bytes: Int64
        var kind: Kind = .video
        var mood: NanoMuseMood? = nil
    }

    enum Outcome {
        case ready(Pending)
        case refused(Refusal, Probe)
        case failed(String)
    }

    /// The rule, apart from the phone: the format first (an unreadable file is a format problem,
    /// whatever its size), then the length, then the size. Nil means the clip is taken.
    nonisolated static func check(_ p: Probe) -> Refusal? {
        guard let codec = p.codec, let duration = p.durationMs else { return .format }
        if codec == gifType {
            if let container = p.container, container != gifType { return .format }
        } else {
            if !codecs.contains(codec) { return .format }
            if let container = p.container, !containers.contains(container) { return .format }
        }
        if duration <= 0 { return .format }
        if duration >= Int64(maxSeconds + 1) * 1000 { return .tooLong }
        if let bytes = p.bytes, bytes > maxBytes { return .tooLarge }
        return nil
    }

    // MARK: State

    /// The clip on disk, or nil for none.
    @Published private(set) var clip: URL?
    /// The clip's first frame: the still under it, and in its place when there is no drawn face.
    @Published private(set) var poster: UIImage?
    /// Per-mood clips override the older single clip without changing its file.
    @Published private(set) var moods: [NanoMuseMood: URL] = [:]
    @Published private(set) var moodPosters: [NanoMuseMood: UIImage] = [:]
    /// Bumped whenever the clip is written or removed, so a player on the same path is rebuilt.
    @Published private(set) var version = 0

    /// True if either the default clip or any per-mood clip is installed.
    var hasAnyClip: Bool { clip != nil || !moods.isEmpty }

    private init() {
        // a copy that was never used or cancelled (the app died in between) is of no use now
        Self.clearPending()
        rescan()
    }

    // MARK: Paths

    nonisolated static var clipFile: URL { NanoMuseFaceStore.directory.appendingPathComponent("own-clip.mp4") }
    nonisolated static var gifClipFile: URL { NanoMuseFaceStore.directory.appendingPathComponent("own-clip.gif") }
    nonisolated static var posterFile: URL { NanoMuseFaceStore.directory.appendingPathComponent("own-clip.png") }
    nonisolated static var pendingFile: URL { NanoMuseFaceStore.directory.appendingPathComponent("own-clip.pending.mp4") }
    nonisolated static func pendingFile(for kind: Kind) -> URL {
        let ext = kind == .gif ? "gif" : "mp4"
        return NanoMuseFaceStore.directory.appendingPathComponent("own-clip.pending.\(UUID().uuidString).\(ext)")
    }
    nonisolated static func moodClipFile(_ mood: NanoMuseMood) -> URL {
        NanoMuseFaceStore.directory.appendingPathComponent("own-clip-\(mood.rawValue).mp4")
    }
    nonisolated static func moodGifClipFile(_ mood: NanoMuseMood) -> URL {
        NanoMuseFaceStore.directory.appendingPathComponent("own-clip-\(mood.rawValue).gif")
    }
    nonisolated static func moodPosterFile(_ mood: NanoMuseMood) -> URL {
        NanoMuseFaceStore.directory.appendingPathComponent("own-clip-\(mood.rawValue).png")
    }
    nonisolated static func isGifURL(_ url: URL) -> Bool {
        url.pathExtension.lowercased() == "gif"
    }

    nonisolated private static func clearPending() {
        let fm = FileManager.default
        if let names = try? fm.contentsOfDirectory(atPath: NanoMuseFaceStore.directory.path) {
            for name in names where name.hasPrefix("own-clip.pending.") {
                try? fm.removeItem(at: NanoMuseFaceStore.directory.appendingPathComponent(name))
            }
        }
    }

    nonisolated private static func size(of url: URL) -> Int64? {
        ((try? FileManager.default.attributesOfItem(atPath: url.path))?[.size] as? NSNumber)?.int64Value
    }

    nonisolated private static func modified(of url: URL) -> Date {
        ((try? FileManager.default.attributesOfItem(atPath: url.path))?[.modificationDate] as? Date) ?? .distantPast
    }

    nonisolated private static func resolveClip(video: URL, gif: URL) -> URL? {
        let hasVideo = (size(of: video) ?? 0) > 0
        let hasGif = (size(of: gif) ?? 0) > 0
        switch (hasVideo, hasGif) {
        case (true, true):
            return modified(of: gif) >= modified(of: video) ? gif : video
        case (false, true):
            return gif
        case (true, false):
            return video
        case (false, false):
            return nil
        }
    }

    /// The clip is up to 30 MB the person can pick again: it stays out of the iCloud and
    /// computer backups, with its still and the pending copy. Set on every write, as the
    /// flag belongs to the file, not the path.
    nonisolated private static func keepOutOfBackup(_ url: URL) {
        var target = url
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try? target.setResourceValues(values)
    }

    /// Reads the folder again: after an import, "Default face", or an account change (C12).
    func rescan() {
        if let url = Self.resolveClip(video: Self.clipFile, gif: Self.gifClipFile) {
            clip = url
            poster = (try? Data(contentsOf: Self.posterFile)).flatMap { UIImage(data: $0) }
        } else {
            clip = nil
            poster = nil
        }
        var next: [NanoMuseMood: URL] = [:]
        var stills: [NanoMuseMood: UIImage] = [:]
        for mood in NanoMuseMood.allCases {
            if let url = Self.resolveClip(video: Self.moodClipFile(mood), gif: Self.moodGifClipFile(mood)) {
                next[mood] = url
                if let data = try? Data(contentsOf: Self.moodPosterFile(mood)),
                   let image = UIImage(data: data) {
                    stills[mood] = image
                }
            }
        }
        moods = next
        moodPosters = stills
    }

    /// "Use": the pending copy becomes the clip, its first frame the still.
    func adopt(_ pending: Pending, mood: NanoMuseMood? = nil) {
        let fm = FileManager.default
        guard fm.fileExists(atPath: pending.url.path) else { return }
        try? fm.createDirectory(at: NanoMuseFaceStore.directory, withIntermediateDirectories: true)
        let destination: URL
        let alternate: URL
        if pending.kind == .gif {
            destination = mood.map(Self.moodGifClipFile) ?? Self.gifClipFile
            alternate = mood.map(Self.moodClipFile) ?? Self.clipFile
        } else {
            destination = mood.map(Self.moodClipFile) ?? Self.clipFile
            alternate = mood.map(Self.moodGifClipFile) ?? Self.gifClipFile
        }
        let still = mood.map(Self.moodPosterFile) ?? Self.posterFile
        var saved = false
        if fm.fileExists(atPath: destination.path) {
            if (try? fm.replaceItemAt(destination, withItemAt: pending.url)) != nil {
                saved = true
            }
        }
        if !saved {
            do {
                if fm.fileExists(atPath: destination.path) {
                    try fm.removeItem(at: destination)
                }
                try fm.moveItem(at: pending.url, to: destination)
                saved = true
            } catch {
                if (try? fm.copyItem(at: pending.url, to: destination)) != nil {
                    try? fm.removeItem(at: pending.url)
                    saved = true
                }
            }
        }
        guard saved else { return }
        try? fm.removeItem(at: alternate)
        Self.keepOutOfBackup(destination)
        if let poster = pending.poster, let png = poster.pngData() {
            try? png.write(to: still, options: .atomic)
            Self.keepOutOfBackup(still)
        } else {
            try? fm.removeItem(at: still)
        }
        version += 1
        rescan()
    }

    /// "Cancel" in the preview: the copy goes.
    nonisolated func discard(_ pending: Pending) {
        try? FileManager.default.removeItem(at: pending.url)
    }

    /// Remove only the default clip while keeping any per-mood clips intact.
    func clearDefaultOnly() {
        let fm = FileManager.default
        try? fm.removeItem(at: Self.clipFile)
        try? fm.removeItem(at: Self.gifClipFile)
        try? fm.removeItem(at: Self.posterFile)
        version += 1
        rescan()
    }

    /// "Default face": back to the drawn face, or the dragon.
    func clear(mood: NanoMuseMood? = nil) {
        let fm = FileManager.default
        if let mood {
            try? fm.removeItem(at: Self.moodClipFile(mood))
            try? fm.removeItem(at: Self.moodGifClipFile(mood))
            try? fm.removeItem(at: Self.moodPosterFile(mood))
        } else {
            try? fm.removeItem(at: Self.clipFile)
            try? fm.removeItem(at: Self.gifClipFile)
            try? fm.removeItem(at: Self.posterFile)
            for state in NanoMuseMood.allCases {
                try? fm.removeItem(at: Self.moodClipFile(state))
                try? fm.removeItem(at: Self.moodGifClipFile(state))
                try? fm.removeItem(at: Self.moodPosterFile(state))
            }
        }
        Self.clearPending()
        version += 1
        rescan()
    }

    // MARK: Looking at a file

    nonisolated private static func fourCC(_ code: FourCharCode) -> String {
        let bytes: [UInt8] = [
            UInt8((code >> 24) & 0xff), UInt8((code >> 16) & 0xff), UInt8((code >> 8) & 0xff), UInt8(code & 0xff),
        ]
        return String(bytes: bytes, encoding: .ascii) ?? String(code)
    }

    /// Looks at the file without copying it: the size from the file system, animated GIF blocks
    /// via NanoMuseGifInspector when the file carries a GIF header, otherwise the container, length
    /// and first video track codec from AVFoundation.
    nonisolated static func probe(_ url: URL) async -> Probe {
        let bytes = size(of: url)
        if let gif = NanoMuseGifInspector.inspect(url: url, maxBytes: maxBytes) {
            switch gif {
            case .animated(_, _, _, let durationMs, let inspectedBytes):
                return Probe(container: gifType, codec: gifType, durationMs: durationMs, bytes: bytes ?? inspectedBytes)
            case .tooLarge:
                return Probe(container: gifType, codec: gifType, durationMs: 1_000, bytes: bytes ?? (maxBytes + 1))
            case .staticGif, .invalid:
                return Probe(container: gifType, codec: nil, durationMs: nil, bytes: bytes)
            }
        }
        let container = UTType(filenameExtension: url.pathExtension)?.identifier
        let asset = AVURLAsset(url: url)
        var durationMs: Int64?
        if let duration = try? await asset.load(.duration), duration.isNumeric {
            durationMs = Int64((duration.seconds * 1000).rounded())
        }
        var codec: String?
        if let tracks = try? await asset.loadTracks(withMediaType: .video), let track = tracks.first,
           let descriptions = try? await track.load(.formatDescriptions), let description = descriptions.first {
            codec = fourCC(CMFormatDescriptionGetMediaSubType(description))
        }
        return Probe(container: container, codec: codec, durationMs: durationMs, bytes: bytes)
    }

    /// The clip's first frame, no larger than 512 px on a side.
    nonisolated static func firstFrame(_ url: URL) async -> UIImage? {
        let generator = AVAssetImageGenerator(asset: AVURLAsset(url: url))
        generator.appliesPreferredTrackTransform = true
        generator.maximumSize = CGSize(width: 512, height: 512)
        guard let result = try? await generator.image(at: .zero) else { return nil }
        return UIImage(cgImage: result.image)
    }

    /// Verifies ImageIO can decode at least the first two frames of a GIF and returns the
    /// first frame scaled down to at most 512 px on a side.
    nonisolated static func gifFirstFrame(_ url: URL) -> UIImage? {
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              CGImageSourceGetCount(source) >= 2 else { return nil }
        let options: [CFString: Any] = [kCGImageSourceShouldCache: false]
        guard let first = CGImageSourceCreateImageAtIndex(source, 0, options as CFDictionary),
              CGImageSourceCreateImageAtIndex(source, 1, options as CFDictionary) != nil else {
            return nil
        }
        return scaledImage(first, maxSide: 512)
    }

    nonisolated private static func scaledImage(_ cgImage: CGImage, maxSide: Int) -> UIImage {
        let w = cgImage.width
        let h = cgImage.height
        guard w > 0, h > 0 else { return UIImage(cgImage: cgImage) }
        let longest = max(w, h)
        guard longest > maxSide else { return UIImage(cgImage: cgImage) }
        let scale = Double(maxSide) / Double(longest)
        let outW = max(1, Int((Double(w) * scale).rounded()))
        let outH = max(1, Int((Double(h) * scale).rounded()))
        let bitmapInfo = CGImageAlphaInfo.premultipliedLast.rawValue | CGBitmapInfo.byteOrder32Big.rawValue
        guard let ctx = CGContext(
            data: nil,
            width: outW,
            height: outH,
            bitsPerComponent: 8,
            bytesPerRow: 0,
            space: CGColorSpaceCreateDeviceRGB(),
            bitmapInfo: bitmapInfo
        ) else {
            return UIImage(cgImage: cgImage)
        }
        ctx.interpolationQuality = .high
        ctx.draw(cgImage, in: CGRect(x: 0, y: 0, width: outW, height: outH))
        return UIImage(cgImage: ctx.makeImage() ?? cgImage)
    }

    /// The whole import: a look first, and a clip the rule refuses never reaches the avatar
    /// folder; one it takes is moved there as a pending file, its first frame decoded, and
    /// handed back for the preview. `url` is the picker's temporary copy; it is gone afterwards.
    nonisolated static func importClip(from url: URL) async -> Outcome {
        let probe = await probe(url)
        if let why = check(probe) {
            try? FileManager.default.removeItem(at: url)
            return .refused(why, probe)
        }
        let kind: Kind = probe.codec == gifType ? .gif : .video
        let fm = FileManager.default
        let dst = pendingFile(for: kind)
        do {
            try fm.createDirectory(at: NanoMuseFaceStore.directory, withIntermediateDirectories: true)
            try? fm.removeItem(at: dst)
            do {
                try fm.moveItem(at: url, to: dst)
            } catch {
                try fm.copyItem(at: url, to: dst)
                try? fm.removeItem(at: url)
            }
        } catch {
            try? fm.removeItem(at: url)
            return .failed(error.localizedDescription)
        }
        keepOutOfBackup(dst)
        let poster: UIImage?
        if kind == .gif {
            guard let decoded = gifFirstFrame(dst) else {
                try? fm.removeItem(at: dst)
                return .failed("cannot decode gif")
            }
            poster = decoded
        } else {
            poster = await firstFrame(dst)
        }
        return .ready(Pending(url: dst, poster: poster, durationMs: probe.durationMs ?? 0, bytes: probe.bytes ?? size(of: dst) ?? 0, kind: kind))
    }
}

// MARK: - Picking

/// The picked video or animated GIF as a file: the photo library hands over a copy, kept in the
/// temporary folder with its own extension until the import has looked at it.
struct NanoMuseOwnClipFile: Transferable {
    let url: URL

    nonisolated private static func copyIncoming(_ received: ReceivedTransferredFile, defaultExtension: String) throws -> URL {
        let name = "own-clip-" + String(UUID().uuidString.prefix(8))
        let ext = received.file.pathExtension.isEmpty ? defaultExtension : received.file.pathExtension
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent(ext.isEmpty ? name : name + "." + ext)
        try? FileManager.default.removeItem(at: tmp)
        try FileManager.default.copyItem(at: received.file, to: tmp)
        return tmp
    }

    static var transferRepresentation: some TransferRepresentation {
        FileRepresentation(contentType: .gif) { file in
            SentTransferredFile(file.url)
        } importing: { received in
            Self(url: try copyIncoming(received, defaultExtension: "gif"))
        }
        FileRepresentation(contentType: .movie) { file in
            SentTransferredFile(file.url)
        } importing: { received in
            Self(url: try copyIncoming(received, defaultExtension: ""))
        }
    }
}

/// Picking a clip of one's own: the photo library's video picker, the checks, and the preview
/// sheet with the clip playing in the face's own frame, "Use" and "Cancel". A screen calls
/// `choose()` from a button or a menu and wears `.nanoMuseOwnClipHost(picker)` once.
@MainActor
final class NanoMuseOwnClipPicker: ObservableObject {
    @Published var presented = false
    @Published var filesPresented = false
    @Published var item: PhotosPickerItem?
    @Published var pending: NanoMuseOwnClip.Pending?
    var mood: NanoMuseMood?
    @Published var message: String?
    @Published private(set) var busy = false
    private var readyForPreview: NanoMuseOwnClip.Pending?
    private var previewTask: Task<Void, Never>?

    /// Open the photo library video picker.
    func choose(mood: NanoMuseMood? = nil) {
        previewTask?.cancel()
        if let previous = readyForPreview { NanoMuseOwnClip.shared.discard(previous) }
        readyForPreview = nil
        self.mood = mood
        presented = true
    }

    /// Open the Files app document picker for MP4 / MOV clips.
    func chooseFromFiles(mood: NanoMuseMood? = nil) {
        previewTask?.cancel()
        if let previous = readyForPreview { NanoMuseOwnClip.shared.discard(previous) }
        readyForPreview = nil
        self.mood = mood
        filesPresented = true
    }

    /// Wait for PhotosPicker's dismissal animation before opening another sheet.
    func presentPreviewWhenPickerCloses() {
        guard !presented, !filesPresented, readyForPreview != nil else { return }
        previewTask?.cancel()
        previewTask = Task { @MainActor [weak self] in
            do {
                try await Task.sleep(for: .milliseconds(350))
            } catch {
                return
            }
            guard let self, !self.presented, !self.filesPresented, let next = self.readyForPreview else { return }
            self.readyForPreview = nil
            self.pending = next
        }
    }

    /// The photo picker returned: look at the file, refuse or preview.
    func handle(_ picked: PhotosPickerItem?) {
        guard let picked else { return }
        item = nil
        let types = picked.supportedContentTypes
        if !types.isEmpty && !types.contains(where: { $0.conforms(to: .gif) || $0.conforms(to: .movie) }) {
            self.message = Self.refusalText(.format, NanoMuseOwnClip.Probe())
            return
        }
        busy = true
        let targetMood = mood
        Task { @MainActor [weak self] in
            guard let self else { return }
            defer { self.busy = false }
            guard let file = try? await picked.loadTransferable(type: NanoMuseOwnClipFile.self) else {
                self.message = AppLocalized("The clip could not be read. Try another one.")
                return
            }
            await self.finishImport(from: file.url, mood: targetMood)
        }
    }

    /// The Files app picker returned a URL: copy to a temporary file, check, and preview.
    func handleFileImport(_ result: Result<URL, Error>) {
        guard case .success(let sourceURL) = result else { return }
        busy = true
        let targetMood = mood
        Task { @MainActor [weak self] in
            guard let self else { return }
            defer { self.busy = false }
            let copied: URL? = await Task.detached(priority: .userInitiated) {
                let accessed = sourceURL.startAccessingSecurityScopedResource()
                defer { if accessed { sourceURL.stopAccessingSecurityScopedResource() } }
                let ext = sourceURL.pathExtension
                let name = "own-clip-\(UUID().uuidString.prefix(8))"
                let tmp = FileManager.default.temporaryDirectory
                    .appendingPathComponent(ext.isEmpty ? name : "\(name).\(ext)")
                try? FileManager.default.removeItem(at: tmp)
                do {
                    try FileManager.default.copyItem(at: sourceURL, to: tmp)
                    return tmp
                } catch {
                    return nil
                }
            }.value
            guard let tmpURL = copied else {
                self.message = AppLocalized("The clip could not be read. Try another one.")
                return
            }
            await self.finishImport(from: tmpURL, mood: targetMood)
        }
    }

    private func finishImport(from url: URL, mood targetMood: NanoMuseMood?) async {
        switch await NanoMuseOwnClip.importClip(from: url) {
        case .ready(var next):
            next.mood = targetMood
            self.readyForPreview = next
            self.presentPreviewWhenPickerCloses()
        case .refused(let why, let probe):
            self.message = Self.refusalText(why, probe)
        case .failed:
            self.message = AppLocalized("The clip could not be read. Try another one.")
        }
    }

    /// The one sentence a refused clip gets, with the limits in it.
    nonisolated static func refusalText(_ why: NanoMuseOwnClip.Refusal, _ probe: NanoMuseOwnClip.Probe) -> String {
        switch why {
        case .format:
            return AppLocalized("That file cannot be used here. Pick an MP4 or MOV with H.264 or HEVC video, or an animated GIF, up to 15 seconds and 30 MB.")
        case .tooLong:
            return String(format: AppLocalized("That clip runs %d seconds. The limit is 15 seconds, and 30 MB."), Int((probe.durationMs ?? 0) / 1000))
        case .tooLarge:
            return String(format: AppLocalized("That clip is %@. The limit is 30 MB, and 15 seconds."),
                          ByteCountFormatter.string(fromByteCount: probe.bytes ?? 0, countStyle: .file))
        }
    }
}

/// The picker, the preview sheet and the refusal alert, placed once on the screen that offers the clip.
struct NanoMuseOwnClipHost: ViewModifier {
    @ObservedObject var picker: NanoMuseOwnClipPicker

    func body(content: Content) -> some View {
        content
            .photosPicker(isPresented: $picker.presented, selection: $picker.item, matching: .any(of: [.videos, .images]))
            .fileImporter(
                isPresented: $picker.filesPresented,
                allowedContentTypes: [.mpeg4Movie, .quickTimeMovie, .movie, .gif]
            ) { result in
                picker.handleFileImport(result)
            }
            .nmOnChange(of: picker.item) { picked in picker.handle(picked) }
            .nmOnChange(of: picker.presented) { shown in
                if !shown { picker.presentPreviewWhenPickerCloses() }
            }
            .nmOnChange(of: picker.filesPresented) { shown in
                if !shown { picker.presentPreviewWhenPickerCloses() }
            }
            .sheet(item: $picker.pending) { pending in
                NanoMuseOwnClipPreview(
                    pending: pending,
                    onUse: {
                        NanoMuseOwnClip.shared.adopt(pending, mood: pending.mood)
                        picker.pending = nil
                    },
                    onCancel: {
                        NanoMuseOwnClip.shared.discard(pending)
                        picker.pending = nil
                    }
                )
                .presentationDetents([.large])
                .interactiveDismissDisabled()
            }
            .alert(
                AppLocalized("Your own clip"),
                isPresented: Binding(get: { picker.message != nil }, set: { if !$0 { picker.message = nil } })
            ) {
                Button(AppLocalized("OK"), role: .cancel) {}
            } message: {
                Text(picker.message ?? "")
            }
            .overlay {
                if picker.busy {
                    ProgressView()
                        .padding(20)
                        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                }
            }
    }
}

extension View {
    func nanoMuseOwnClipHost(_ picker: NanoMuseOwnClipPicker) -> some View {
        modifier(NanoMuseOwnClipHost(picker: picker))
    }
}

/// The preview: the clip playing in the same round frame the face uses, its length and size,
/// "Use" and "Cancel", and the sentence that it stays on this phone.
struct NanoMuseOwnClipPreview: View {
    let pending: NanoMuseOwnClip.Pending
    var onUse: () -> Void
    var onCancel: () -> Void

    var body: some View {
        VStack(spacing: 14) {
            Text(AppLocalized("Preview")).font(.title3.weight(.semibold))
            Text(AppLocalized("This is how it plays as the face: muted, in a loop, cropped to the circle."))
                .font(.footnote)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
            ZStack {
                Circle().fill(NanoMuseTones.disc)
                // The first frame underneath covers the moment before the player has a picture.
                if let poster = pending.poster {
                    Image(uiImage: poster).resizable().scaledToFill()
                }
                NanoMuseLoopingClipView(url: pending.url, version: 0)
            }
            .frame(width: 148, height: 148)
            .clipShape(Circle())
            .padding(.top, 8)
            .accessibilityLabel(Text(AppLocalized("Preview of your clip")))
            Text(String(format: AppLocalized("%d s · %@"),
                        max(1, Int((pending.durationMs + 500) / 1000)),
                        ByteCountFormatter.string(fromByteCount: pending.bytes, countStyle: .file)))
                .font(.footnote)
                .foregroundStyle(.secondary)
            Spacer(minLength: 0)
            Button {
                onUse()
            } label: {
                Text(AppLocalized("Use"))
                    .font(.body.weight(.semibold))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 12)
            }
            .buttonStyle(.borderedProminent)
            .tint(NanoMuseTones.action)
            Button(AppLocalized("Cancel")) {
                onCancel()
            }
            .frame(maxWidth: .infinity)
            Text(AppLocalized("The clip stays on this phone. It is not uploaded to nanoMuse Cloud or synced to your other devices."))
                .font(.caption)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
        }
        .padding(22)
    }
}
