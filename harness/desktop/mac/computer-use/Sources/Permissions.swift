// The two TCC grants, as this process sees them — which is the point: the grant is ours,
// not the Electron app's.

import AppKit
import ApplicationServices
import CoreGraphics
import Darwin
import Foundation
import Security

enum Permissions {
    enum ScreenState: String {
        case granted
        case denied
        case unknown
    }

    /// Detailed Screen Recording verdict: separates TCC preflight from the live
    /// ScreenCaptureKit probe so the desktop shell can break the restart deadlock
    /// (when the user flipped the switch while this helper was already running,
    /// `preflight` is true while SCK still returns userDeclined until restart).
    struct ScreenStatus {
        let state: ScreenState
        let detail: String
        let preflight: Bool
        let live: Bool
        let needsRestart: Bool
    }

    /// The capture layer's verdict is kept this long: `/status` is read every two seconds
    /// and a ScreenCaptureKit listing is a round trip to the window server.
    private static let probeKeep: TimeInterval = 3
    private static var probedAt: Date = .distantPast
    private static var probed: (ScreenState, String) = (.unknown, "")
    private static let lock = NSLock()
    /// Captured once at startup before any launcher exits.
    private static let cachedResponsibleApp: [String: Any]? = resolveResponsibleApp(for: getpid())
    private static let cachedSigningInfo: [String: Any] = resolveSigningInfo()

    /// Screen Recording, truthfully: `CGPreflightScreenCaptureAccess` first (TCC's own
    /// answer, no prompt) — a `false` is `denied`. A `true` is confirmed with the capture
    /// layer on macOS 14 and later (ScreenCapture.probe: `SCShareableContent` throwing
    /// `userDeclined` means the grant is not active in this process yet, whatever the
    /// preflight said). When `preflight == true` and SCK still refuses, `needsRestart` is
    /// true so the Electron shell immediately restarts the helper instead of deadlocking.
    static func screenStatus() -> ScreenStatus {
        guard CGPreflightScreenCaptureAccess() else {
            return ScreenStatus(state: .denied, detail: "", preflight: false, live: false, needsRestart: false)
        }
        let (state, detail) = cachedProbe()
        switch state {
        case .granted:
            return ScreenStatus(state: .granted, detail: "", preflight: true, live: true, needsRestart: false)
        case .denied:
            return ScreenStatus(state: .denied, detail: detail, preflight: true, live: false, needsRestart: true)
        case .unknown:
            return ScreenStatus(state: .unknown, detail: detail, preflight: true, live: false, needsRestart: false)
        }
    }

    static func screenState() -> ScreenState {
        screenStatus().state
    }

    /// The last reason behind an `unknown` or an SCK `denied` ("" when granted outright).
    static func screenDetail() -> String {
        screenStatus().detail
    }

    private static func cachedProbe() -> (ScreenState, String) {
        lock.lock()
        defer { lock.unlock() }
        if Date().timeIntervalSince(probedAt) < probeKeep {
            return probed
        }
        switch ScreenCapture.probe() {
        case .granted:
            probed = (.granted, "")
        case .denied(let text):
            probed = (.denied, text)
        case .unknown(let text):
            probed = (.unknown, text)
        }
        probedAt = Date()
        return probed
    }

    /// Forget the cached verdict (after a `/request`, so the next `/status` reads it afresh).
    static func forgetProbe() {
        lock.lock()
        probedAt = .distantPast
        lock.unlock()
    }

    static func axTrusted() -> Bool {
        AXIsProcessTrusted()
    }

    static func postEventGranted() -> Bool {
        CGPreflightPostEventAccess()
    }

    static func accessibilityGranted() -> Bool {
        AXIsProcessTrusted() && CGPreflightPostEventAccess()
    }

    /// On newer macOS releases, toggling Accessibility on can flip `AXIsProcessTrusted()`
    /// immediately while `CGPreflightPostEventAccess()` stays cached false until restart.
    static func accessibilityNeedsRestart() -> Bool {
        AXIsProcessTrusted() && !CGPreflightPostEventAccess()
    }

    /// Whether the macOS login session is currently locked (screen saver / lock screen).
    static func sessionLocked() -> Bool {
        guard let dict = CGSessionCopyCurrentDictionary() as? [String: Any] else { return false }
        if let locked = dict["CGSSessionScreenIsLocked"] as? NSNumber, locked.boolValue {
            return true
        }
        return false
    }

    /// The process macOS attributes TCC grants to, resolved via libSystem's
    /// `responsibility_get_pid_responsible_for_pid` when present.
    static func responsibleApp() -> [String: Any]? {
        cachedResponsibleApp
    }

    /// Code-signing diagnostics for this helper bundle (`adhoc` is true for local dev builds).
    static func signingInfo() -> [String: Any] {
        cachedSigningInfo
    }

    /// Frontmost application and its front window title without Apple Events / Automation TCC.
    static func frontmostWindow() -> [String: Any]? {
        let appInfo: (pid: pid_t, name: String, bundleID: String)? = {
            let read: () -> (pid_t, String, String)? = {
                guard let front = NSWorkspace.shared.frontmostApplication, !front.isTerminated else { return nil }
                return (front.processIdentifier, front.localizedName ?? "", front.bundleIdentifier ?? "")
            }
            return Thread.isMainThread ? read() : DispatchQueue.main.sync(execute: read)
        }()
        guard let front = appInfo else { return nil }
        var title = ""
        var windowID: UInt32 = 0
        if let rows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] {
            for row in rows {
                let layer = (row[kCGWindowLayer as String] as? NSNumber)?.intValue ?? 0
                let pid = (row[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value ?? 0
                guard layer == 0, pid == front.pid else { continue }
                let bounds = (row[kCGWindowBounds as String] as? [String: Any]).flatMap { CGRect(dictionaryRepresentation: $0 as CFDictionary) } ?? .zero
                guard bounds.width >= 40, bounds.height >= 40 else { continue }
                title = (row[kCGWindowName as String] as? String) ?? ""
                windowID = (row[kCGWindowNumber as String] as? NSNumber)?.uint32Value ?? 0
                break
            }
        }
        return [
            "pid": Int(front.pid),
            "app": front.name,
            "bundle_id": front.bundleID,
            "title": title,
            "window_id": Int(windowID),
        ]
    }

    private static func resolveResponsibleApp(for pid: pid_t) -> [String: Any]? {
        typealias ResolveFn = @convention(c) (pid_t) -> pid_t
        var rpid: pid_t = pid
        if let symbol = dlsym(UnsafeMutableRawPointer(bitPattern: -2), "responsibility_get_pid_responsible_for_pid") {
            let resolve = unsafeBitCast(symbol, to: ResolveFn.self)
            let resolved = resolve(pid)
            if resolved > 0 {
                rpid = resolved
            }
        }
        if let app = NSRunningApplication(processIdentifier: rpid), !app.isTerminated {
            let bundlePath = app.bundleURL?.path ?? ""
            let name = app.localizedName ?? app.bundleURL?.deletingPathExtension().lastPathComponent ?? ""
            return [
                "pid": Int(rpid),
                "name": name,
                "bundle_id": app.bundleIdentifier ?? "",
                "path": bundlePath,
            ]
        }
        let bundle = Bundle.main
        let name = (bundle.object(forInfoDictionaryKey: "CFBundleDisplayName") as? String)
            ?? (bundle.object(forInfoDictionaryKey: "CFBundleName") as? String)
            ?? bundle.bundleURL.deletingPathExtension().lastPathComponent
        return [
            "pid": Int(rpid),
            "name": name,
            "bundle_id": bundle.bundleIdentifier ?? "",
            "path": bundle.bundlePath,
        ]
    }

    private static func resolveSigningInfo() -> [String: Any] {
        var code: SecCode?
        guard SecCodeCopySelf(SecCSFlags(), &code) == errSecSuccess, let selfCode = code else {
            return ["adhoc": false, "team_id": "", "identifier": Bundle.main.bundleIdentifier ?? ""]
        }
        var staticCode: SecStaticCode?
        guard SecCodeCopyStaticCode(selfCode, SecCSFlags(), &staticCode) == errSecSuccess, let sCode = staticCode else {
            return ["adhoc": false, "team_id": "", "identifier": Bundle.main.bundleIdentifier ?? ""]
        }
        var rawInfo: CFDictionary?
        let status = SecCodeCopySigningInformation(sCode, SecCSFlags(rawValue: kSecCSSigningInformation), &rawInfo)
        guard status == errSecSuccess, let info = rawInfo as? [String: Any] else {
            return ["adhoc": false, "team_id": "", "identifier": Bundle.main.bundleIdentifier ?? ""]
        }
        let flags = (info[kSecCodeInfoFlags as String] as? NSNumber)?.uint32Value ?? 0
        let isAdhoc = (flags & SecCodeSignatureFlags.adhoc.rawValue) != 0
        let teamID = (info[kSecCodeInfoTeamIdentifier as String] as? String) ?? ""
        let identifier = (info[kSecCodeInfoIdentifier as String] as? String) ?? (Bundle.main.bundleIdentifier ?? "")
        let cdhashData = info[kSecCodeInfoUnique as String] as? Data
        let cdhash = cdhashData?.map { String(format: "%02x", $0) }.joined() ?? ""
        return [
            "adhoc": isAdhoc,
            "team_id": teamID,
            "identifier": identifier,
            "cdhash": cdhash,
            "bundle_path": Bundle.main.bundlePath,
        ]
    }

    /// The system's own request: its dialog the first time, and this app on the pane's list.
    /// Both calls return at once; the dialog is tccd's. On the main thread, where UI belongs.
    static func request(_ what: String) {
        var triggerSckRegistration = false
        DispatchQueue.main.sync {
            if what == "screen" {
                // Active first: tccd has been seen to show the Screen Recording dialog for a
                // request from a backgrounded process and still leave the process off the
                // pane's list (Omi's PERM-02). This app is started with `open -g`, so it is in
                // the background until it asks; an accessory app is active without a window.
                NSApp.activate(ignoringOtherApps: true)
                // the result is the current grant, which /status reports — the call is for the prompt
                let granted = CGRequestScreenCaptureAccess()
                triggerSckRegistration = !granted
            } else {
                NSApp.activate(ignoringOtherApps: true)
                let options = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
                let trusted = AXIsProcessTrustedWithOptions(options)
                // Only request PostEvent when Accessibility is already trusted but PostEvent stays
                // cached off; firing both prompts back-to-back collides on macOS 15/26/27.
                if trusted && !CGPreflightPostEventAccess() {
                    _ = CGRequestPostEventAccess()
                }
            }
        }
        if triggerSckRegistration {
            ScreenCapture.requestAccess()
        }
        forgetProbe()
    }

    /// System Settings → Privacy & Security, at the pane where the switch is.
    /// When `delay` > 0 (after a `/request` prompt), give macOS a moment to display the native
    /// TCC alert first so System Settings does not immediately cover or race it.
    static func openPane(_ what: String, delay: TimeInterval = 0) {
        let pane = what == "screen" ? "Privacy_ScreenCapture" : "Privacy_Accessibility"
        guard let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(pane)") else { return }
        let open = {
            if what == "screen", screenState() == .granted { return }
            if what == "accessibility", accessibilityGranted() { return }
            _ = NSWorkspace.shared.open(url)
        }
        if delay > 0 {
            DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: open)
        } else {
            DispatchQueue.main.async(execute: open)
        }
    }
}
