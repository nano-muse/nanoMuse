//
//  NanoMuseTableViewer.swift
//  nanoMuse
//
//  Full-screen Markdown table viewer with portrait / landscape orientation
//  toggle, 2D scrolling, text selection, and copy. Mounted once at the app
//  root so every Markdown table in main chats, side chats, and classic views
//  can open in full screen and rotate to landscape cleanly.
//

import SwiftUI
import UIKit

/// Controls temporary interface-orientation override while viewing a wide table.
@MainActor
enum NanoMuseOrientationLock {
    static var mask: UIInterfaceOrientationMask?

    static func set(_ newMask: UIInterfaceOrientationMask?) {
        mask = newMask
        let effective: UIInterfaceOrientationMask = newMask ?? .allButUpsideDown
        for scene in UIApplication.shared.connectedScenes {
            guard let windowScene = scene as? UIWindowScene else { continue }
            for window in windowScene.windows {
                window.rootViewController?.setNeedsUpdateOfSupportedInterfaceOrientations()
            }
            windowScene.requestGeometryUpdate(.iOS(interfaceOrientations: effective)) { _ in }
        }
    }
}

/// Snapshot of a rendered Markdown table passed to the full-screen viewer.
struct NanoMuseTableSnapshot: Identifiable {
    let id = UUID()
    let headers: [String]
    let rows: [[String]]
    let alignments: [TextAlignment]
    let markdown: String

    var colCount: Int {
        max(headers.count, rows.map(\.count).max() ?? 0)
    }

    var totalRows: Int {
        (headers.isEmpty ? 0 : 1) + rows.count
    }

    private static func plainText(from nodes: [InlineNode]) -> String {
        nodes.map { node -> String in
            switch node {
            case .text(let t): return t
            case .code(let c): return c
            case .emphasis(let ch), .strong(let ch), .strikethrough(let ch): return plainText(from: ch)
            case .link(_, let ch), .image(_, let ch): return plainText(from: ch)
            case .softBreak: return " "
            case .lineBreak: return "\n"
            case .html(let h): return h
            case .inlineMath(let latex): return latex
            }
        }.joined()
    }

    static func from(_ attachment: TableAttachment) -> NanoMuseTableSnapshot? {
        let colCount = max(attachment.alignments.count, attachment.rows.map { $0.cells.count }.max() ?? 0)
        guard colCount > 0, !attachment.rows.isEmpty else { return nil }
        let clean: (String) -> String = { raw in
            raw.replacingOccurrences(of: "\u{200B}", with: "")
                .replacingOccurrences(of: "\u{200A}", with: "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
        }
        let matrix: [[String]] = attachment.rows.map { row in
            (0..<colCount).map { idx in
                idx < row.cells.count ? clean(plainText(from: row.cells[idx].content)) : ""
            }
        }
        let headers = matrix.first ?? []
        let body = Array(matrix.dropFirst())
        let aligns: [TextAlignment] = (0..<colCount).map { idx in
            guard idx < attachment.alignments.count else { return .leading }
            switch attachment.alignments[idx] {
            case .center: return .center
            case .right: return .trailing
            default: return .leading
            }
        }
        let escapeCell: (String) -> String = {
            $0.replacingOccurrences(of: "|", with: "\\|")
                .replacingOccurrences(of: "\n", with: " ")
        }
        var mdLines: [String] = []
        mdLines.append("| " + headers.map(escapeCell).joined(separator: " | ") + " |")
        mdLines.append("| " + (0..<colCount).map { _ in "---" }.joined(separator: " | ") + " |")
        for row in body {
            mdLines.append("| " + row.map(escapeCell).joined(separator: " | ") + " |")
        }
        return NanoMuseTableSnapshot(
            headers: headers,
            rows: body,
            alignments: aligns,
            markdown: mdLines.joined(separator: "\n")
        )
    }
}

/// Shared presenter bus connecting UIKit `TableAttachment` views to SwiftUI's full-screen cover.
@MainActor
final class NanoMuseTableViewerBus: ObservableObject {
    static let shared = NanoMuseTableViewerBus()
    @Published var active: NanoMuseTableSnapshot?

    /// Pins a compact top-right expand button on `wrapper` (outside `scrollView`) so it stays
    /// reachable even while scrolling a wide table horizontally.
    nonisolated static func attachExpandButton(to wrapper: UIView, scrollView: UIScrollView, attachment: TableAttachment) {
        MainActor.assumeIsolated {
            let button = UIButton(type: .system)
            let config = UIImage.SymbolConfiguration(pointSize: 12, weight: .medium)
            button.setImage(UIImage(systemName: "arrow.up.left.and.arrow.down.right", withConfiguration: config), for: .normal)
            button.tintColor = UIColor.label.withAlphaComponent(0.78)
            button.backgroundColor = UIColor.secondarySystemBackground.withAlphaComponent(0.88)
            button.layer.cornerRadius = 7
            button.layer.borderWidth = 0.5
            button.layer.borderColor = UIColor.separator.cgColor
            button.accessibilityLabel = AppLocalized("View table full screen")
            button.addAction(UIAction { [weak attachment] _ in
                guard let attachment, let snapshot = NanoMuseTableSnapshot.from(attachment) else { return }
                NanoMuseTableViewerBus.shared.active = snapshot
            }, for: .touchUpInside)

            let btnSize: CGFloat = 28
            let inset: CGFloat = 6
            button.frame = CGRect(
                x: max(inset, wrapper.bounds.width - btnSize - inset),
                y: scrollView.frame.minY + inset,
                width: btnSize,
                height: btnSize
            )
            button.autoresizingMask = [.flexibleLeftMargin, .flexibleBottomMargin]
            wrapper.addSubview(button)
        }
    }
}

struct NanoMuseTableFullscreenView: View {
    let snapshot: NanoMuseTableSnapshot
    let onDismiss: () -> Void

    @State private var isLandscape = false
    @Environment(\.colorScheme) private var scheme

    private var allRows: [[String]] {
        (snapshot.headers.isEmpty ? [] : [snapshot.headers]) + snapshot.rows
    }

    private var columnWidths: [CGFloat] {
        let cols = snapshot.colCount
        guard cols > 0 else { return [] }
        let font = UIFont.systemFont(ofSize: 14, weight: .semibold)
        var widths = Array(repeating: CGFloat(72), count: cols)
        for row in allRows {
            for col in 0..<min(cols, row.count) {
                let text = row[col] as NSString
                let measured = text.size(withAttributes: [.font: font]).width + 28
                widths[col] = min(max(widths[col], ceil(measured)), 360)
            }
        }
        return widths
    }

    var body: some View {
        let border = Color(uiColor: .separator)
        let headerBg = Color(uiColor: .secondarySystemBackground)
        let widths = columnWidths

        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Button(action: dismissCleanly) {
                    Image(systemName: "xmark")
                        .font(.system(size: 16, weight: .medium))
                        .frame(width: 36, height: 36)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(Text(AppLocalized("Close")))

                Text(AppLocalized("Table"))
                    .font(.headline)
                Text("\(snapshot.totalRows) × \(snapshot.colCount)")
                    .font(.caption)
                    .foregroundStyle(.secondary)

                Spacer()

                if UIDevice.current.userInterfaceIdiom == .phone {
                    Button {
                        isLandscape.toggle()
                        NanoMuseOrientationLock.set(isLandscape ? .landscapeRight : .portrait)
                    } label: {
                        Image(systemName: "rotate.right")
                            .font(.system(size: 16, weight: .medium))
                            .frame(width: 36, height: 36)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(Text(isLandscape ? AppLocalized("Switch to portrait") : AppLocalized("Switch to landscape")))
                }

                Button {
                    UIPasteboard.general.string = snapshot.markdown
                    MinisToast.show(AppLocalized("Table copied"))
                } label: {
                    Image(systemName: "doc.on.doc")
                        .font(.system(size: 15, weight: .medium))
                        .frame(width: 36, height: 36)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(Text(AppLocalized("Copy")))
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(ChatColors.background)

            Divider()

            ScrollView([.horizontal, .vertical], showsIndicators: true) {
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(Array(allRows.enumerated()), id: \.offset) { rowIndex, row in
                        let isHeader = rowIndex == 0 && !snapshot.headers.isEmpty
                        HStack(alignment: .top, spacing: 0) {
                            ForEach(0..<snapshot.colCount, id: \.self) { col in
                                let cell = col < row.count ? row[col] : ""
                                let align = col < snapshot.alignments.count ? snapshot.alignments[col] : .leading
                                let frameAlign: Alignment = align == .center ? .center : (align == .trailing ? .trailing : .leading)
                                Text(cell)
                                    .font(.system(size: 14, weight: isHeader ? .semibold : .regular))
                                    .multilineTextAlignment(align)
                                    .textSelection(.enabled)
                                    .frame(width: widths[col], alignment: frameAlign)
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 10)
                                    .overlay(alignment: .trailing) {
                                        if col < snapshot.colCount - 1 {
                                            Rectangle().fill(border).frame(width: 0.5)
                                        }
                                    }
                            }
                        }
                        .background(isHeader ? headerBg : (rowIndex % 2 == 1 && scheme == .light ? Color.black.opacity(0.015) : Color.clear))
                        .overlay(alignment: .bottom) {
                            if rowIndex < allRows.count - 1 {
                                Rectangle().fill(border).frame(height: 0.5)
                            }
                        }
                    }
                }
                .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                .overlay(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .strokeBorder(border, lineWidth: 0.5)
                )
                .padding(14)
            }
        }
        .background(ChatColors.background.ignoresSafeArea())
        .onDisappear {
            NanoMuseOrientationLock.set(nil)
        }
    }

    private func dismissCleanly() {
        NanoMuseOrientationLock.set(nil)
        onDismiss()
    }
}

struct NanoMuseTableViewerPresenter: ViewModifier {
    @ObservedObject private var bus = NanoMuseTableViewerBus.shared

    func body(content: Content) -> some View {
        content.fullScreenCover(item: $bus.active) { snapshot in
            NanoMuseTableFullscreenView(snapshot: snapshot) {
                bus.active = nil
            }
        }
    }
}

extension View {
    func nanoMuseTableViewerPresenter() -> some View {
        modifier(NanoMuseTableViewerPresenter())
    }
}
