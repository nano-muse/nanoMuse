// Background window control for macOS: AX-first actions + SkyLight window-targeted event
// routing (`SLEventPostToPid` / `CGEventSetWindowLocation` with public `CGEventPostToPid`
// fallback). Operates directly on a target window without moving the user's physical mouse
// cursor or stealing foreground focus.
//
// PID routing and SkyLight field stamping follow DSH's MIT-licensed Cua Driver adaptation.

import AppKit
import ApplicationServices
import CoreGraphics
import Darwin
import Foundation

// MARK: - SkyLight / PID Event Poster

final class PIDEventPoster {
    static let shared = PIDEventPoster()

    private typealias PostToPIDFn = @convention(c) (pid_t, CGEvent) -> Void
    private typealias SetWindowLocationFn = @convention(c) (CGEvent, CGFloat, CGFloat) -> Void
    private typealias SetIntegerFieldFn = @convention(c) (CGEvent, UInt32, Int64) -> Void

    private let library: UnsafeMutableRawPointer?
    private let postToPID: PostToPIDFn?
    private let setWindowLocation: SetWindowLocationFn?
    private let setIntegerField: SetIntegerFieldFn?

    var supportsWindowRouting: Bool {
        setWindowLocation != nil && setIntegerField != nil
    }

    private init() {
        let lib = dlopen(
            "/System/Library/PrivateFrameworks/SkyLight.framework/SkyLight",
            RTLD_LAZY | RTLD_LOCAL
        )
        self.library = lib
        if let sym = Self.symbol("SLEventPostToPid", library: lib) {
            self.postToPID = unsafeBitCast(sym, to: PostToPIDFn.self)
        } else {
            self.postToPID = nil
        }
        if let sym = Self.symbol("CGEventSetWindowLocation", library: lib) {
            self.setWindowLocation = unsafeBitCast(sym, to: SetWindowLocationFn.self)
        } else {
            self.setWindowLocation = nil
        }
        if let sym = Self.symbol("SLEventSetIntegerValueField", library: lib) {
            self.setIntegerField = unsafeBitCast(sym, to: SetIntegerFieldFn.self)
        } else {
            self.setIntegerField = nil
        }
    }

    deinit {
        if let library {
            dlclose(library)
        }
    }

    func post(_ event: CGEvent, to pid: pid_t) {
        event.timestamp = DispatchTime.now().uptimeNanoseconds
        event.setIntegerValueField(.eventTargetUnixProcessID, value: Int64(pid))
        if let postToPID {
            postToPID(pid, event)
        } else {
            event.postToPid(pid)
        }
    }

    @discardableResult
    func stampWindow(_ event: CGEvent, pid: pid_t, windowID: UInt32, localPoint: CGPoint) -> Bool {
        guard let setWindowLocation, let setIntegerField else {
            return false
        }
        setWindowLocation(event, localPoint.x, localPoint.y)
        setIntegerField(event, 40, Int64(pid))
        for field: UInt32 in [51, 91, 92] {
            setIntegerField(event, field, Int64(windowID))
        }
        return true
    }

    func stamp(_ event: CGEvent, field: UInt32, value: Int64) {
        setIntegerField?(event, field, value)
    }

    private static func symbol(_ name: String, library: UnsafeMutableRawPointer?) -> UnsafeMutableRawPointer? {
        if let library, let address = dlsym(library, name) {
            return address
        }
        return dlsym(UnsafeMutableRawPointer(bitPattern: -2), name)
    }
}

// MARK: - Accessibility Window Helpers

enum AXWindow {
    private typealias AXWindowFn = @convention(c) (AXUIElement, UnsafeMutablePointer<CGWindowID>) -> AXError

    private static let axLock = NSLock()
    private static var manualEnabledPids: Set<pid_t> = []
    private static let windowIDFn: AXWindowFn? = {
        let handle = dlopen(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices",
            RTLD_LAZY | RTLD_LOCAL
        )
        if let handle, let sym = dlsym(handle, "_AXUIElementGetWindow") {
            return unsafeBitCast(sym, to: AXWindowFn.self)
        }
        if let sym = dlsym(UnsafeMutableRawPointer(bitPattern: -2), "_AXUIElementGetWindow") {
            return unsafeBitCast(sym, to: AXWindowFn.self)
        }
        return nil
    }()

    private static let pressableRoles: Set<String> = [
        "AXButton", "AXLink", "AXMenuItem", "AXCheckBox", "AXRadioButton",
        "AXTab", "AXPopUpButton", "AXMenuButton", "AXSwitch", "AXDisclosureTriangle",
    ]

    private static let interactiveRoles: Set<String> = [
        "AXButton", "AXLink", "AXTextField", "AXTextArea", "AXSecureTextField",
        "AXSearchField", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton",
        "AXComboBox", "AXTab", "AXMenuItem", "AXSlider", "AXDisclosureTriangle",
        "AXIncrementor", "AXSwitch", "AXToolbarButton",
    ]

    private static let editableRoles: Set<String> = [
        "AXTextField", "AXTextArea", "AXSecureTextField", "AXSearchField", "AXComboBox",
    ]

    static func enableManualAX(pid: pid_t) {
        guard AXIsProcessTrusted() else { return }
        axLock.lock()
        let already = manualEnabledPids.contains(pid)
        axLock.unlock()
        if already { return }

        let app = AXUIElementCreateApplication(pid)
        _ = AXUIElementSetMessagingTimeout(app, 0.35)
        var err = AXUIElementSetAttributeValue(app, "AXManualAccessibility" as CFString, kCFBooleanTrue)
        if err == .attributeUnsupported {
            err = AXUIElementSetAttributeValue(app, "AXEnhancedUserInterface" as CFString, kCFBooleanTrue)
        }
        if err == .success || err == .attributeUnsupported {
            axLock.lock()
            manualEnabledPids.insert(pid)
            axLock.unlock()
        }
    }

    static func windowID(of element: AXUIElement) -> UInt32? {
        guard let fn = windowIDFn else { return nil }
        var wid: CGWindowID = 0
        let err = fn(element, &wid)
        return (err == .success && wid != 0) ? wid : nil
    }

    /// Unhide and deminiaturize a window in the background without stealing focus or activating.
    static func show(pid: pid_t, windowID targetID: UInt32) -> Bool {
        guard AXIsProcessTrusted() else { return false }
        let app = AXUIElementCreateApplication(pid)
        _ = AXUIElementSetMessagingTimeout(app, 0.5)
        clearFlagIfSet(app, attribute: "AXHidden")
        if let win = findWindowElement(pid: pid, windowID: targetID, expectedFrame: nil) {
            clearFlagIfSet(win, attribute: "AXMinimized")
            return true
        }
        return false
    }

    /// Hit-test directly inside the target application's accessibility tree (works even when
    /// the window is occluded behind another app!) and trigger `AXPress` / `AXShowMenu`.
    static func axPress(pid: pid_t, screenPoint: CGPoint) -> Bool {
        guard AXIsProcessTrusted() else { return false }
        enableManualAX(pid: pid)
        let app = AXUIElementCreateApplication(pid)
        _ = AXUIElementSetMessagingTimeout(app, 0.4)
        var hit: AXUIElement?
        let err = AXUIElementCopyElementAtPosition(app, Float(screenPoint.x), Float(screenPoint.y), &hit)
        guard err == .success, let leaf = hit else { return false }

        var candidate: AXUIElement? = leaf
        for depth in 0...2 {
            guard let el = candidate else { break }
            _ = AXUIElementSetMessagingTimeout(el, 0.35)
            if boolAttr(el, "AXEnabled") == false {
                return false
            }
            let actions = actionNames(el)
            if actions.contains("AXPress") {
                if depth == 0 || pressableRoles.contains(stringAttr(el, "AXRole") ?? "") {
                    return AXUIElementPerformAction(el, "AXPress" as CFString) == .success
                }
            }
            let role = stringAttr(el, "AXRole") ?? ""
            if (role == "AXPopUpButton" || role == "AXMenuButton") && actions.contains("AXShowMenu") {
                return AXUIElementPerformAction(el, "AXShowMenu" as CFString) == .success
            }
            candidate = elementAttr(el, "AXParent")
        }
        return false
    }

    /// Trigger hover reveal via `AXShowAlternateUI` without moving the user's cursor.
    static func axHover(pid: pid_t, screenPoint: CGPoint) -> Bool {
        guard AXIsProcessTrusted() else { return false }
        enableManualAX(pid: pid)
        let app = AXUIElementCreateApplication(pid)
        _ = AXUIElementSetMessagingTimeout(app, 0.35)
        var hit: AXUIElement?
        guard AXUIElementCopyElementAtPosition(app, Float(screenPoint.x), Float(screenPoint.y), &hit) == .success,
              let el = hit else { return false }
        _ = AXUIElementSetMessagingTimeout(el, 0.35)
        guard actionNames(el).contains("AXShowAlternateUI") else { return false }
        return AXUIElementPerformAction(el, "AXShowAlternateUI" as CFString) == .success
    }

    /// Find an unambiguous Paste (`Cmd+V`) menu item in the app's AX menu bar.
    static func pasteMenuItem(pid: pid_t, maxNodes: Int = 250) -> AXUIElement? {
        guard AXIsProcessTrusted() else { return nil }
        let app = AXUIElementCreateApplication(pid)
        _ = AXUIElementSetMessagingTimeout(app, 0.35)
        guard let menuBar = elementAttr(app, "AXMenuBar") else { return nil }
        var stack: [(AXUIElement, Int)] = [(menuBar, 0)]
        var visited = 0
        var found: AXUIElement?
        while let (node, depth) = stack.popLast(), visited < maxNodes {
            visited += 1
            guard depth <= 5 else { continue }
            _ = AXUIElementSetMessagingTimeout(node, 0.2)
            if stringAttr(node, "AXRole") == "AXMenuItem",
               stringAttr(node, "AXMenuItemCmdChar")?.lowercased() == "v" {
                if let mods = numberAttr(node, "AXMenuItemCmdModifiers"), mods == 0,
                   actionNames(node).contains("AXPress") {
                    if found != nil { return nil } // ambiguous
                    found = node
                }
            }
            for child in childrenAttr(node) {
                stack.append((child, depth + 1))
            }
        }
        return found
    }

    /// Extract a compact accessibility node list in the exact schema `nanomuse/phone/screen.py`
    /// and `ComputerAct.assess()` consume, bounded by node count, depth and a strict time budget.
    static func axTree(
        pid: pid_t,
        windowID targetID: UInt32,
        windowFrame: CGRect,
        imageWidth: Int,
        imageHeight: Int,
        maxNodes: Int = 80,
        maxDepth: Int = 10,
        budgetSeconds: TimeInterval = 0.35
    ) -> [[String: Any]] {
        guard AXIsProcessTrusted(),
              windowFrame.width > 0, windowFrame.height > 0,
              imageWidth > 0, imageHeight > 0 else { return [] }
        enableManualAX(pid: pid)
        guard let root = findWindowElement(pid: pid, windowID: targetID, expectedFrame: windowFrame) else {
            return []
        }

        let deadline = Date().addingTimeInterval(budgetSeconds)
        let scaleX = Double(imageWidth) / Double(windowFrame.width)
        let scaleY = Double(imageHeight) / Double(windowFrame.height)
        let batchAttrs: [String] = [
            "AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXHelp",
            "AXValue", "AXPlaceholderValue", "AXIdentifier", "AXEnabled",
            "AXFocused", "AXSelected", "AXPosition", "AXSize", "AXChildren",
        ]

        var queue: [(AXUIElement, Int)] = [(root, 0)]
        var head = 0
        var visited = 0
        let maxVisited = 420
        var nodes: [[String: Any]] = []

        while head < queue.count, nodes.count < maxNodes, visited < maxVisited, Date() < deadline {
            let (el, depth) = queue[head]
            head += 1
            visited += 1
            _ = AXUIElementSetMessagingTimeout(el, 0.12)

            let attrs = batchRead(el, names: batchAttrs)
            let role = stringValue(attrs["AXRole"]) ?? ""
            let subrole = stringValue(attrs["AXSubrole"]) ?? ""
            let isPassword = role == "AXSecureTextField" || subrole == "AXSecureTextField"

            let title = cleanText(stringValue(attrs["AXTitle"]))
            let desc = cleanText(stringValue(attrs["AXDescription"]))
            let help = cleanText(stringValue(attrs["AXHelp"]))
            let placeholder = cleanText(stringValue(attrs["AXPlaceholderValue"]))
            let rawValue = isPassword ? "" : cleanText(controlValue(attrs["AXValue"]))
            let identifier = cleanText(stringValue(attrs["AXIdentifier"]))

            let enabled = boolValue(attrs["AXEnabled"]) ?? true
            let focused = boolValue(attrs["AXFocused"]) ?? false
            let selected = boolValue(attrs["AXSelected"]) ?? false
            let isEditable = editableRoles.contains(role)
            let isInteractive = interactiveRoles.contains(role)
            let isReadable = role == "AXStaticText" || role == "AXHeading" || role == "AXCell" || role == "AXTab"

            if depth > 0,
               let rect = rectValue(position: attrs["AXPosition"], size: attrs["AXSize"]),
               rect.width >= 4, rect.height >= 4 {
                let clipped = rect.intersection(windowFrame)
                let primaryText = title.isEmpty ? (isEditable ? rawValue : (rawValue.isEmpty ? desc : rawValue)) : title
                let hasWords = !primaryText.isEmpty || !desc.isEmpty || !placeholder.isEmpty || !help.isEmpty
                if !clipped.isNull, clipped.width >= 4, clipped.height >= 4,
                   (isInteractive || (isReadable && hasWords)) {
                    let x1 = Int(((Double(clipped.minX - windowFrame.minX)) * scaleX).rounded())
                    let y1 = Int(((Double(clipped.minY - windowFrame.minY)) * scaleY).rounded())
                    let x2 = Int(((Double(clipped.maxX - windowFrame.minX)) * scaleX).rounded())
                    let y2 = Int(((Double(clipped.maxY - windowFrame.minY)) * scaleY).rounded())
                    let cx = max(0, min(imageWidth, (x1 + x2) / 2))
                    let cy = max(0, min(imageHeight, (y1 + y2) / 2))

                    var node: [String: Any] = [
                        "id": "ax-\(nodes.count + 1)",
                        "class": role,
                        "cx": cx,
                        "cy": cy,
                        "box": [
                            max(0, min(imageWidth, x1)),
                            max(0, min(imageHeight, y1)),
                            max(0, min(imageWidth, x2)),
                            max(0, min(imageHeight, y2)),
                        ],
                    ]
                    if !primaryText.isEmpty { node["text"] = primaryText }
                    if !desc.isEmpty && desc != primaryText { node["desc"] = desc }
                    let hint = !placeholder.isEmpty ? placeholder : help
                    if !hint.isEmpty && hint != primaryText && hint != desc { node["hint"] = hint }
                    if !identifier.isEmpty { node["res"] = String(identifier.prefix(60)) }
                    if isInteractive && !isEditable { node["clickable"] = true }
                    if isEditable { node["editable"] = true }
                    if isPassword { node["password"] = true }
                    if focused { node["focused"] = true }
                    if selected { node["selected"] = true }
                    if !enabled { node["disabled"] = true }
                    if role == "AXCheckBox" || role == "AXSwitch" || role == "AXRadioButton" {
                        if let checkedNum = numberValue(attrs["AXValue"]) {
                            node["checked"] = checkedNum != 0
                        }
                    }
                    nodes.append(node)
                }
            }

            if depth < maxDepth, let rawChildren = attrs["AXChildren"] {
                let kids = elementArray(rawChildren)
                for child in kids.prefix(60) {
                    queue.append((child, depth + 1))
                }
            }
        }
        return nodes
    }

    // MARK: - Low-level AX attribute helpers

    private static func findWindowElement(pid: pid_t, windowID targetID: UInt32, expectedFrame: CGRect?) -> AXUIElement? {
        let app = AXUIElementCreateApplication(pid)
        _ = AXUIElementSetMessagingTimeout(app, 0.35)
        var candidates = childrenAttr(app, name: "AXWindows")
        if let focused = elementAttr(app, "AXFocusedWindow"),
           !candidates.contains(where: { CFEqual($0, focused) }) {
            candidates.append(focused)
        }
        for win in candidates {
            if windowID(of: win) == targetID {
                return win
            }
            for child in childrenAttr(win) where stringAttr(child, "AXRole") == "AXSheet" {
                if windowID(of: child) == targetID {
                    return child
                }
            }
        }
        guard let expected = expectedFrame else { return nil }
        for win in candidates {
            if let rect = rectValue(position: copyAttr(win, "AXPosition"), size: copyAttr(win, "AXSize")),
               abs(rect.origin.x - expected.origin.x) <= 6,
               abs(rect.origin.y - expected.origin.y) <= 6,
               abs(rect.width - expected.width) <= 6,
               abs(rect.height - expected.height) <= 6 {
                return win
            }
        }
        return nil
    }

    private static func clearFlagIfSet(_ element: AXUIElement, attribute: String) {
        guard boolAttr(element, attribute) == true else { return }
        var settable: DarwinBoolean = false
        guard AXUIElementIsAttributeSettable(element, attribute as CFString, &settable) == .success,
              settable.boolValue else { return }
        _ = AXUIElementSetAttributeValue(element, attribute as CFString, kCFBooleanFalse)
    }

    private static func copyAttr(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success else { return nil }
        return value
    }

    private static func batchRead(_ element: AXUIElement, names: [String]) -> [String: CFTypeRef] {
        var output: CFArray?
        let err = AXUIElementCopyMultipleAttributeValues(element, names as CFArray, [], &output)
        if err == .success, let arr = output as? [AnyObject], arr.count == names.count {
            var map: [String: CFTypeRef] = [:]
            for (name, raw) in zip(names, arr) {
                if CFGetTypeID(raw) == CFNullGetTypeID() { continue }
                if CFGetTypeID(raw) == AXValueGetTypeID() {
                    let axVal = unsafeDowncast(raw, to: AXValue.self)
                    if AXValueGetType(axVal) == .axError { continue }
                }
                map[name] = raw
            }
            return map
        }
        // Fallback for elements that do not implement batch attribute reads
        var map: [String: CFTypeRef] = [:]
        for name in names {
            if let v = copyAttr(element, name) {
                map[name] = v
            }
        }
        return map
    }

    private static func stringAttr(_ element: AXUIElement, _ name: String) -> String? {
        stringValue(copyAttr(element, name))
    }

    private static func boolAttr(_ element: AXUIElement, _ name: String) -> Bool? {
        boolValue(copyAttr(element, name))
    }

    private static func numberAttr(_ element: AXUIElement, _ name: String) -> Int? {
        numberValue(copyAttr(element, name))
    }

    private static func elementAttr(_ element: AXUIElement, _ name: String) -> AXUIElement? {
        guard let raw = copyAttr(element, name), CFGetTypeID(raw) == AXUIElementGetTypeID() else { return nil }
        return unsafeDowncast(raw, to: AXUIElement.self)
    }

    private static func childrenAttr(_ element: AXUIElement, name: String = "AXChildren") -> [AXUIElement] {
        guard let raw = copyAttr(element, name) else { return [] }
        return elementArray(raw)
    }

    private static func elementArray(_ raw: CFTypeRef) -> [AXUIElement] {
        guard CFGetTypeID(raw) == CFArrayGetTypeID(), let array = raw as? [AnyObject] else { return [] }
        return array.compactMap { item in
            CFGetTypeID(item) == AXUIElementGetTypeID() ? unsafeDowncast(item, to: AXUIElement.self) : nil
        }
    }

    private static func actionNames(_ element: AXUIElement) -> [String] {
        var names: CFArray?
        guard AXUIElementCopyActionNames(element, &names) == .success, let list = names as? [String] else { return [] }
        return list
    }

    private static func stringValue(_ raw: CFTypeRef?) -> String? {
        guard let raw, CFGetTypeID(raw) == CFStringGetTypeID() else { return nil }
        return raw as? String
    }

    private static func boolValue(_ raw: CFTypeRef?) -> Bool? {
        guard let raw, CFGetTypeID(raw) == CFBooleanGetTypeID() else { return nil }
        return (raw as? NSNumber)?.boolValue
    }

    private static func numberValue(_ raw: CFTypeRef?) -> Int? {
        guard let raw, CFGetTypeID(raw) == CFNumberGetTypeID() else { return nil }
        return (raw as? NSNumber)?.intValue
    }

    private static func controlValue(_ raw: CFTypeRef?) -> String? {
        guard let raw else { return nil }
        if CFGetTypeID(raw) == CFStringGetTypeID() { return raw as? String }
        if CFGetTypeID(raw) == CFNumberGetTypeID() { return (raw as? NSNumber)?.stringValue }
        return nil
    }

    private static func rectValue(position: CFTypeRef?, size: CFTypeRef?) -> CGRect? {
        guard let position, let size,
              CFGetTypeID(position) == AXValueGetTypeID(),
              CFGetTypeID(size) == AXValueGetTypeID() else { return nil }
        let posVal = unsafeDowncast(position, to: AXValue.self)
        let sizeVal = unsafeDowncast(size, to: AXValue.self)
        var pt = CGPoint.zero
        var sz = CGSize.zero
        guard AXValueGetValue(posVal, .cgPoint, &pt),
              AXValueGetValue(sizeVal, .cgSize, &sz),
              pt.x.isFinite, pt.y.isFinite, sz.width.isFinite, sz.height.isFinite else { return nil }
        return CGRect(origin: pt, size: sz)
    }

    private static func cleanText(_ raw: String?) -> String {
        guard let raw else { return "" }
        let collapsed = raw
            .replacingOccurrences(of: "\r\n", with: " ")
            .replacingOccurrences(of: "\n", with: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return String(collapsed.prefix(80))
    }
}

// MARK: - Safe Clipboard Paste (Preserves User Clipboard)

enum SafePaste {
    private struct SavedItem {
        let values: [(NSPasteboard.PasteboardType, Data)]
    }

    private static let ownerType = NSPasteboard.PasteboardType("io.github.nanomuse.clipboard-owner")
    private static let maxSavedBytes = 4 * 1024 * 1024

    static func paste(text: String, to pid: pid_t) throws -> String {
        let owner = Data(UUID().uuidString.utf8)
        let savedState: (saved: [SavedItem], expectedCount: Int) = try onMain {
            let pb = NSPasteboard.general
            let saved = snapshot(pb)
            let item = NSPasteboardItem()
            guard item.setString(text, forType: .string), item.setData(owner, forType: ownerType) else {
                throw BackgroundWindow.Failure.native("could not prepare pasteboard item")
            }
            pb.clearContents()
            guard pb.writeObjects([item]) else {
                restore(pb, saved)
                throw BackgroundWindow.Failure.native("could not write text to clipboard")
            }
            return (saved, pb.changeCount)
        }

        defer {
            onMain {
                let pb = NSPasteboard.general
                if pb.changeCount == savedState.expectedCount && pb.data(forType: ownerType) == owner {
                    restore(pb, savedState.saved)
                }
            }
        }

        var method = "pid_paste"
        if let menuItem = AXWindow.pasteMenuItem(pid: pid),
           AXUIElementPerformAction(menuItem, "AXPress" as CFString) == .success {
            method = "ax_paste"
        } else {
            try BackgroundWindow.postHotkey(to: pid, names: ["cmd", "v"])
        }
        // Give the target process time to read the pasteboard before restoring original contents.
        pause(ms: 140)
        return method
    }

    private static func snapshot(_ pb: NSPasteboard) -> [SavedItem] {
        var total = 0
        var out: [SavedItem] = []
        for item in pb.pasteboardItems ?? [] {
            var pairs: [(NSPasteboard.PasteboardType, Data)] = []
            for type in item.types {
                guard let data = item.data(forType: type) else { continue }
                if total + data.count > maxSavedBytes { continue }
                total += data.count
                pairs.append((type, data))
            }
            if !pairs.isEmpty {
                out.append(SavedItem(values: pairs))
            }
        }
        return out
    }

    private static func restore(_ pb: NSPasteboard, _ saved: [SavedItem]) {
        pb.clearContents()
        guard !saved.isEmpty else { return }
        let items: [NSPasteboardItem] = saved.map { original in
            let item = NSPasteboardItem()
            for (type, data) in original.values {
                _ = item.setData(data, forType: type)
            }
            return item
        }
        _ = pb.writeObjects(items)
    }

    private static func onMain<T>(_ work: () throws -> T) rethrows -> T {
        if Thread.isMainThread {
            return try work()
        }
        return try DispatchQueue.main.sync(execute: work)
    }
}

// MARK: - Background Window Execution

enum BackgroundWindow {
    struct LiveWindow {
        let id: UInt32
        let pid: pid_t
        let owner: String
        let title: String
        let frame: CGRect
    }

    enum Failure: Error {
        case badRequest(String)
        case noWindow(UInt32)
        case windowChanged(String)
        case sessionLocked
        case accessibilityDenied
        case native(String)
    }

    /// Look up one window in WindowServer (including windows behind others or in other layers).
    static func lookupWindow(_ id: UInt32) -> LiveWindow? {
        guard let rows = CGWindowListCopyWindowInfo(.excludeDesktopElements, kCGNullWindowID) as? [[String: Any]] else {
            return nil
        }
        for row in rows {
            guard let wid = (row[kCGWindowNumber as String] as? NSNumber)?.uint32Value, wid == id else { continue }
            let pid = (row[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value ?? 0
            let bounds = (row[kCGWindowBounds as String] as? [String: Any]).flatMap { CGRect(dictionaryRepresentation: $0 as CFDictionary) } ?? .zero
            return LiveWindow(
                id: wid,
                pid: pid,
                owner: (row[kCGWindowOwnerName as String] as? String) ?? "",
                title: (row[kCGWindowName as String] as? String) ?? "",
                frame: bounds
            )
        }
        return nil
    }

    /// Execute one window-scoped action without moving the physical cursor or activating the target app.
    static func execute(_ body: [String: Any]) throws -> [String: Any] {
        guard Permissions.accessibilityGranted() else {
            throw Failure.accessibilityDenied
        }
        if Permissions.sessionLocked() {
            throw Failure.sessionLocked
        }
        guard let rawID = Service.number(body["id"]), rawID.isFinite, rawID >= 1, rawID <= Double(UInt32.max) else {
            throw Failure.badRequest("`id` must be a valid window id from /windows")
        }
        let windowID = UInt32(rawID)
        let action = (body["action"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        guard !action.isEmpty else {
            throw Failure.badRequest("`action` is required")
        }

        guard let win = lookupWindow(windowID) else {
            throw Failure.noWindow(windowID)
        }
        if let expectedPid = Service.number(body["pid"]), expectedPid > 0, pid_t(Int(expectedPid)) != win.pid {
            throw Failure.windowChanged("window \(windowID) now belongs to a different process; look at the window again")
        }
        if let expected = body["expected_bounds"] as? [Any], expected.count == 4,
           let ex = Service.number(expected[0]), let ey = Service.number(expected[1]),
           let ew = Service.number(expected[2]), let eh = Service.number(expected[3]) {
            let tol = 4.0
            if abs(Double(win.frame.origin.x) - ex) > tol ||
                abs(Double(win.frame.origin.y) - ey) > tol ||
                abs(Double(win.frame.width) - ew) > tol ||
                abs(Double(win.frame.height) - eh) > tol {
                throw Failure.windowChanged("window moved or resized since the last screenshot; look at the window again")
            }
        }

        let coordSpace = (body["coord_space"] as? String) ?? "local"
        let useAX = (body["use_ax"] as? Bool) ?? true

        func localPoint(_ kx: String, _ ky: String) throws -> CGPoint {
            guard let rx = Service.number(body[kx]), let ry = Service.number(body[ky]), rx.isFinite, ry.isFinite else {
                throw Failure.badRequest("\(action) needs \(kx) and \(ky)")
            }
            let lx: Double
            let ly: Double
            if coordSpace == "screen" {
                lx = rx - Double(win.frame.origin.x)
                ly = ry - Double(win.frame.origin.y)
            } else {
                lx = rx
                ly = ry
            }
            guard win.frame.width > 0, win.frame.height > 0 else {
                throw Failure.windowChanged("window \(windowID) has zero size")
            }
            let clampedX = min(max(lx, 0), Double(win.frame.width) - 1)
            let clampedY = min(max(ly, 0), Double(win.frame.height) - 1)
            return CGPoint(x: clampedX, y: clampedY)
        }

        func screenPoint(for local: CGPoint) -> CGPoint {
            CGPoint(x: win.frame.origin.x + local.x, y: win.frame.origin.y + local.y)
        }

        switch action {
        case "show":
            let ok = AXWindow.show(pid: win.pid, windowID: win.id)
            return ["ok": true, "note": ok ? "restored window in background" : "", "method": "ax"]

        case "click", "left_click":
            let local = try localPoint("x", "y")
            let screen = screenPoint(for: local)
            if useAX && AXWindow.axPress(pid: win.pid, screenPoint: screen) {
                return ["ok": true, "note": "pressed through accessibility", "method": "ax"]
            }
            let method = try postClick(win: win, local: local, screen: screen, button: .left, count: 1)
            return ["ok": true, "note": "", "method": method]

        case "double_click", "left_double":
            let local = try localPoint("x", "y")
            let screen = screenPoint(for: local)
            let method = try postClick(win: win, local: local, screen: screen, button: .left, count: 2)
            return ["ok": true, "note": "", "method": method]

        case "right_click", "right_single":
            let local = try localPoint("x", "y")
            let screen = screenPoint(for: local)
            let method = try postClick(win: win, local: local, screen: screen, button: .right, count: 1)
            return ["ok": true, "note": "", "method": method]

        case "middle_click":
            let local = try localPoint("x", "y")
            let screen = screenPoint(for: local)
            let method = try postClick(win: win, local: local, screen: screen, button: .center, count: 1)
            return ["ok": true, "note": "", "method": method]

        case "move", "hover":
            let local = try localPoint("x", "y")
            let screen = screenPoint(for: local)
            if action == "hover" && useAX && AXWindow.axHover(pid: win.pid, screenPoint: screen) {
                return ["ok": true, "note": "hovered through accessibility", "method": "ax"]
            }
            let method = try postMove(win: win, local: local, screen: screen)
            return ["ok": true, "note": "", "method": method]

        case "drag", "left_click_drag":
            let fromLocal = try localPoint("x", "y")
            let toLocal = try localPoint("x2", "y2")
            let method = try postDrag(win: win, fromLocal: fromLocal, toLocal: toLocal)
            return ["ok": true, "note": "", "method": method]

        case "scroll":
            let local = try localPoint("x", "y")
            let screen = screenPoint(for: local)
            let dy = Service.number(body["dy"]) ?? 300
            let dx = Service.number(body["dx"]) ?? 0
            let method = try postScroll(win: win, local: local, screen: screen, dy: dy, dx: dx)
            return ["ok": true, "note": "", "method": method]

        case "type":
            let raw = body["text"] as? String ?? ""
            guard !raw.isEmpty else { throw Failure.badRequest("type needs text") }
            let submit = body["submit"] as? Bool == true || raw.hasSuffix("\n") || raw.hasSuffix("\\n")
            var text = raw
            if text.hasSuffix("\\n") {
                text = String(text.dropLast(2))
            } else if text.hasSuffix("\n") {
                text = String(text.dropLast())
            }
            if body["clear"] as? Bool == true {
                try postHotkey(to: win.pid, names: ["cmd", "a"])
                pause(ms: 40)
            }
            var method = "pid"
            if body["paste"] as? Bool == true {
                method = try SafePaste.paste(text: text, to: win.pid)
            } else {
                try postText(to: win.pid, text: text)
            }
            if submit {
                try postTap(to: win.pid, code: Keys.returnKey)
            }
            return ["ok": true, "note": "", "method": method]

        case "paste":
            let text = body["text"] as? String ?? ""
            guard !text.isEmpty else { throw Failure.badRequest("paste needs text") }
            let method = try SafePaste.paste(text: text, to: win.pid)
            return ["ok": true, "note": "", "method": method]

        case "key", "hotkey":
            let names = (body["keys"] as? [Any] ?? []).map { "\($0)" }
            guard !names.isEmpty else { throw Failure.badRequest("key needs keys") }
            try postHotkey(to: win.pid, names: names)
            return ["ok": true, "note": "", "method": "pid"]

        case "wait":
            let seconds = min(10, max(0.2, Service.number(body["seconds"]) ?? 1))
            pause(ms: Int(seconds * 1000))
            return ["ok": true, "note": "", "method": "wait"]

        default:
            throw Failure.badRequest("unknown window action '\(action)'")
        }
    }

    // MARK: - Window-Directed Pointer & Keyboard Primitives

    private static func makeMouseEvent(
        source: CGEventSource?,
        win: LiveWindow,
        screen: CGPoint,
        local: CGPoint,
        type: CGEventType,
        button: CGMouseButton,
        clickState: Int64,
        subtype: Int64,
        group: Int64,
        number: Int64? = nil
    ) throws -> (CGEvent, Bool) {
        guard let event = CGEvent(
            mouseEventSource: source,
            mouseType: type,
            mouseCursorPosition: screen,
            mouseButton: button
        ) else {
            throw Failure.native("failed to create background pointer event")
        }
        let stamped = PIDEventPoster.shared.stampWindow(event, pid: win.pid, windowID: win.id, localPoint: local)
        if stamped {
            PIDEventPoster.shared.stamp(event, field: 1, value: clickState)
            PIDEventPoster.shared.stamp(event, field: 3, value: Int64(button.rawValue))
            PIDEventPoster.shared.stamp(event, field: 7, value: subtype)
            PIDEventPoster.shared.stamp(event, field: 58, value: group)
            if let number {
                PIDEventPoster.shared.stamp(event, field: 0, value: number)
            }
        } else if type != .mouseMoved {
            event.setIntegerValueField(.mouseEventClickState, value: clickState)
        }
        return (event, stamped)
    }

    private static func postMove(win: LiveWindow, local: CGPoint, screen: CGPoint) throws -> String {
        let source = CGEventSource(stateID: .hidSystemState)
        let group = Int64(bitPattern: DispatchTime.now().uptimeNanoseconds)
        let (move, stamped) = try makeMouseEvent(
            source: source, win: win, screen: screen, local: local,
            type: .mouseMoved, button: .left, clickState: 0, subtype: 3, group: group
        )
        PIDEventPoster.shared.post(move, to: win.pid)
        pause(ms: 15)
        return stamped ? "skylight" : "pid"
    }

    private static func postClick(
        win: LiveWindow,
        local: CGPoint,
        screen: CGPoint,
        button: CGMouseButton,
        count: Int
    ) throws -> String {
        let source = CGEventSource(stateID: .hidSystemState)
        let group = Int64(bitPattern: DispatchTime.now().uptimeNanoseconds)
        let downType: CGEventType
        let upType: CGEventType
        switch button {
        case .left:
            downType = .leftMouseDown
            upType = .leftMouseUp
        case .right:
            downType = .rightMouseDown
            upType = .rightMouseUp
        default:
            downType = .otherMouseDown
            upType = .otherMouseUp
        }

        let (move, stamped) = try makeMouseEvent(
            source: source, win: win, screen: screen, local: local,
            type: .mouseMoved, button: .left, clickState: 0, subtype: 3,
            group: group, number: button == .left ? 2 : nil
        )
        PIDEventPoster.shared.post(move, to: win.pid)
        pause(ms: 15)

        for idx in 1...max(1, count) {
            let (down, _) = try makeMouseEvent(
                source: source, win: win, screen: screen, local: local,
                type: downType, button: button, clickState: Int64(idx), subtype: 3,
                group: group, number: button == .left ? 3 : nil
            )
            let (up, _) = try makeMouseEvent(
                source: source, win: win, screen: screen, local: local,
                type: upType, button: button, clickState: Int64(idx), subtype: 3,
                group: group, number: button == .left ? 3 : nil
            )
            PIDEventPoster.shared.post(down, to: win.pid)
            pause(ms: button == .left ? 20 : 28)
            PIDEventPoster.shared.post(up, to: win.pid)
            if idx < count {
                pause(ms: 80)
            } else {
                pause(ms: 25)
            }
        }
        return stamped ? "skylight" : "pid"
    }

    private static func postDrag(win: LiveWindow, fromLocal: CGPoint, toLocal: CGPoint) throws -> String {
        let source = CGEventSource(stateID: .hidSystemState)
        let group = Int64(bitPattern: DispatchTime.now().uptimeNanoseconds)
        let fromScreen = CGPoint(x: win.frame.origin.x + fromLocal.x, y: win.frame.origin.y + fromLocal.y)
        let (down, stamped) = try makeMouseEvent(
            source: source, win: win, screen: fromScreen, local: fromLocal,
            type: .leftMouseDown, button: .left, clickState: 1, subtype: 0, group: group
        )
        var releaseEvent = try makeMouseEvent(
            source: source, win: win, screen: fromScreen, local: fromLocal,
            type: .leftMouseUp, button: .left, clickState: 1, subtype: 0, group: group
        ).0

        PIDEventPoster.shared.post(down, to: win.pid)
        var needsRelease = true
        defer {
            if needsRelease {
                PIDEventPoster.shared.post(releaseEvent, to: win.pid)
                pause(ms: 40)
            }
        }
        pause(ms: 25)
        let steps = 10
        for index in 1...steps {
            let t = Double(index) / Double(steps)
            let local = CGPoint(
                x: fromLocal.x + (toLocal.x - fromLocal.x) * t,
                y: fromLocal.y + (toLocal.y - fromLocal.y) * t
            )
            let screen = CGPoint(x: win.frame.origin.x + local.x, y: win.frame.origin.y + local.y)
            let (dragged, _) = try makeMouseEvent(
                source: source, win: win, screen: screen, local: local,
                type: .leftMouseDragged, button: .left, clickState: 1, subtype: 0, group: group
            )
            releaseEvent = try makeMouseEvent(
                source: source, win: win, screen: screen, local: local,
                type: .leftMouseUp, button: .left, clickState: 1, subtype: 0, group: group
            ).0
            PIDEventPoster.shared.post(dragged, to: win.pid)
            pause(ms: 16)
        }
        pause(ms: 35)
        PIDEventPoster.shared.post(releaseEvent, to: win.pid)
        needsRelease = false
        pause(ms: 40)
        return stamped ? "skylight" : "pid"
    }

    private static func postScroll(
        win: LiveWindow,
        local: CGPoint,
        screen: CGPoint,
        dy: Double,
        dx: Double
    ) throws -> String {
        let source = CGEventSource(stateID: .hidSystemState)
        let group = Int64(bitPattern: DispatchTime.now().uptimeNanoseconds)
        let (move, stamped) = try makeMouseEvent(
            source: source, win: win, screen: screen, local: local,
            type: .mouseMoved, button: .left, clickState: 0, subtype: 3, group: group
        )
        PIDEventPoster.shared.post(move, to: win.pid)
        pause(ms: 12)

        // Positive dy = scroll down → negative wheel1 in CoreGraphics pixel units.
        var remY = Int32(max(-3000, min(3000, -dy)))
        var remX = Int32(max(-3000, min(3000, -dx)))
        if remY == 0 && remX == 0 {
            return stamped ? "skylight" : "pid"
        }
        while remY != 0 || remX != 0 {
            let stepY = max(-120, min(120, remY))
            let stepX = max(-120, min(120, remX))
            guard let wheel = CGEvent(
                scrollWheelEvent2Source: source,
                units: .pixel,
                wheelCount: 2,
                wheel1: stepY,
                wheel2: stepX,
                wheel3: 0
            ) else {
                throw Failure.native("failed to create background scroll event")
            }
            wheel.location = screen
            _ = PIDEventPoster.shared.stampWindow(wheel, pid: win.pid, windowID: win.id, localPoint: local)
            PIDEventPoster.shared.post(wheel, to: win.pid)
            pause(ms: 10)
            remY -= stepY
            remX -= stepX
        }
        return stamped ? "skylight" : "pid"
    }

    static func postTap(to pid: pid_t, code: CGKeyCode, flags: CGEventFlags = []) throws {
        guard let down = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: true),
              let up = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: false) else {
            throw Failure.native("failed to create background keyboard event")
        }
        down.flags = flags
        up.flags = flags
        PIDEventPoster.shared.post(down, to: pid)
        pause(ms: 8)
        PIDEventPoster.shared.post(up, to: pid)
        pause(ms: 8)
    }

    static func postHotkey(to pid: pid_t, names: [String]) throws {
        var flags: CGEventFlags = []
        var codes: [CGKeyCode] = []
        for name in names {
            let key: Key
            do {
                key = try Keys.lookup(name)
            } catch {
                throw Failure.badRequest("unknown key '\(name)'")
            }
            if let mod = key.modifier {
                flags.insert(mod)
            } else {
                codes.append(key.code)
            }
        }
        let mods = Keys.modifierCodes(flags)
        for mod in mods {
            guard let ev = CGEvent(keyboardEventSource: nil, virtualKey: mod, keyDown: true) else {
                throw Failure.native("failed to create modifier down event")
            }
            ev.flags = flags
            PIDEventPoster.shared.post(ev, to: pid)
            pause(ms: 8)
        }
        for code in codes {
            try postTap(to: pid, code: code, flags: flags)
        }
        for mod in mods.reversed() {
            guard let ev = CGEvent(keyboardEventSource: nil, virtualKey: mod, keyDown: false) else {
                throw Failure.native("failed to create modifier up event")
            }
            ev.flags = []
            PIDEventPoster.shared.post(ev, to: pid)
            pause(ms: 8)
        }
    }

    static func postText(to pid: pid_t, text: String) throws {
        var chunk: [UniChar] = []
        func flush() throws {
            guard !chunk.isEmpty else { return }
            guard let down = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: true),
                  let up = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: false) else {
                throw Failure.native("failed to create unicode keyboard event")
            }
            chunk.withUnsafeBufferPointer { units in
                down.keyboardSetUnicodeString(stringLength: units.count, unicodeString: units.baseAddress)
                up.keyboardSetUnicodeString(stringLength: units.count, unicodeString: units.baseAddress)
            }
            PIDEventPoster.shared.post(down, to: pid)
            pause(ms: 4)
            PIDEventPoster.shared.post(up, to: pid)
            pause(ms: 8)
            chunk.removeAll()
        }
        for ch in text {
            if ch == "\n" || ch == "\r\n" {
                try flush()
                try postTap(to: pid, code: Keys.returnKey)
            } else if ch == "\t" {
                try flush()
                try postTap(to: pid, code: Keys.tab)
            } else {
                let units = Array(String(ch).utf16)
                if chunk.count + units.count > 16 {
                    try flush()
                }
                chunk.append(contentsOf: units)
            }
        }
        try flush()
    }
}
