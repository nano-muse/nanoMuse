import SwiftUI

/// "Show the agent's steps": whether the tool capsules (a command run, a file read, a page
/// opened…) stay in the chat once a message is finished. On by default since 0.1.37, as on
/// the phone, the web app and the desktop — a stored `false` still wins. While a message is
/// still running its steps show either way, since the phone has no status line under the face
/// to say what it is on. This device only (`@AppStorage`).
enum NanoMuseSteps {
    static let key = "nanomuse.show_steps"
    static let defaultValue = true

    static func storedValue(in defaults: UserDefaults = .standard) -> Bool {
        defaults.object(forKey: key) as? Bool ?? defaultValue
    }

    /// Whether to leave this block out of the chat.
    static func hidden(_ kind: AssistantBlockKind, active: Bool, showSteps: Bool) -> Bool {
        guard !showSteps, !active else { return false }
        switch kind {
        case .shellTool, .fileReadTool, .fileWriteTool, .fileEditTool, .browserTool, .readImageTool, .memoryTool:
            return true
        case .text, .thinking, .info:
            return false
        }
    }

    /// Whether a text block holds anything visible beyond spaces and line breaks.
    /// Providers frequently emit whitespace separators before tool calls; treating them as
    /// blank keeps the chat free of empty grey bubbles and phantom cell spacing.
    static func hasVisibleText(_ text: String) -> Bool {
        !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    /// Blocks that belong in the collection-view snapshot. Filtering before cells are restored
    /// keeps a persisted "off" authoritative across chat resets and process launches, and drops
    /// finalized whitespace-only text separators between tool calls. A trailing blank text block
    /// stays while the turn is active so live streaming can fill and reconfigure that cell once
    /// the first visible character arrives.
    static func visibleBlocks(
        _ blocks: [AssistantBlock],
        active: Bool,
        showSteps: Bool
    ) -> [AssistantBlock] {
        let lastIndex = blocks.count - 1
        return blocks.enumerated().compactMap { index, block in
            if hidden(block.kind, active: active, showSteps: showSteps) { return nil }
            if case .text = block.kind, !hasVisibleText(block.content) {
                if !(active && index == lastIndex) { return nil }
            }
            return block
        }
    }
}

/// The settings row for it, under Settings → Chat.
struct NanoMuseStepsSection: View {
    @AppStorage(NanoMuseSteps.key) private var showSteps: Bool = NanoMuseSteps.defaultValue

    var body: some View {
        Section {
            Toggle(AppLocalized("Show the agent's steps"), isOn: $showSteps)
        } header: {
            Text(AppLocalized("Steps"))
        } footer: {
            Text(AppLocalized("Every tool it used stays as a capsule in the chat. Off, a finished message keeps to the conversation; the steps of a message still running show either way. This device only."))
        }
    }
}
