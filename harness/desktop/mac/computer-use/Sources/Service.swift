// The routes: the bearer token first, then status, request, screenshot, windows, window,
// window/execute, window/show, window/ax, execute, quit.

import CoreGraphics
import Foundation

final class Service {
    private let token: String
    private let version: String

    init(token: String, version: String) {
        self.token = token
        self.version = version
    }

    func handle(_ request: HTTPRequest) -> HTTPResponse {
        guard request.headers["authorization"] == "Bearer \(token)" else {
            return Service.failure(401, "unauthorized", "a bearer token is required")
        }
        let body: [String: Any]
        if request.body.isEmpty {
            body = [:]
        } else if let parsed = (try? JSONSerialization.jsonObject(with: request.body, options: [])) as? [String: Any] {
            body = parsed
        } else {
            return Service.failure(400, "bad_request", "the body must be a JSON object")
        }
        switch (request.method, request.path) {
        case ("GET", "/status"):
            return HTTPResponse(status: 200, body: status())
        case ("POST", "/request"):
            let what = body["what"] as? String ?? ""
            guard what == "screen" || what == "accessibility" else {
                return Service.failure(400, "bad_request", "`what` must be \"screen\" or \"accessibility\"")
            }
            Permissions.request(what)
            if body["pane"] as? Bool == true {
                Permissions.openPane(what, delay: 0.65)
            }
            return HTTPResponse(status: 200, body: status())
        case ("POST", "/screenshot"):
            return screenshot(body)
        case ("GET", "/windows"):
            return windows()
        case ("POST", "/window"):
            return window(body)
        case ("POST", "/window/execute"):
            return windowExecute(body)
        case ("POST", "/window/show"):
            return windowShow(body)
        case ("POST", "/window/ax"):
            return windowAx(body)
        case ("POST", "/execute"):
            return execute(body)
        case ("POST", "/quit"):
            // Finish the current gesture and refuse any new input while the reply is flushed.
            stopInput()
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) {
                exit(0)
            }
            return HTTPResponse(status: 200, body: ["ok": true])
        default:
            return Service.failure(404, "not_found", "no route \(request.method) \(request.path)")
        }
    }

    func stopInput() {
        mouseButtons.stop {
            do { try Mouse.recover() }
            catch { FileHandle.standardError.write(Data("nanoMuse Computer Use: mouse release pending: \(error)\n".utf8)) }
            Keyboard.releaseAll()
        }
    }

    private func status() -> [String: Any] {
        let mainDisplay = CGMainDisplayID()
        let bounds = CGDisplayBounds(mainDisplay)
        // the mode's pixel width is the physical one; CGDisplayPixelsWide is in points on a
        // Retina display (1728 for a 3456-pixel panel), which read as a scale of 1 in 0.1.38
        let pixelsWide = CGDisplayCopyDisplayMode(mainDisplay)?.pixelWidth ?? CGDisplayPixelsWide(mainDisplay)
        let scale = bounds.width > 0 ? Double(pixelsWide) / Double(bounds.width) : 1
        let display: [String: Any] = ["width": Int(bounds.width), "height": Int(bounds.height), "scale": scale]
        let screenStatus = Permissions.screenStatus()
        let axTrusted = Permissions.axTrusted()
        let postEvent = Permissions.postEventGranted()
        let signing = Permissions.signingInfo()
        var out: [String: Any] = [
            // granted / denied / unknown — the capture layer's word on macOS 14+, not the preflight's alone
            "screen": screenStatus.state.rawValue,
            "screen_detail": screenStatus.detail,
            "screen_preflight": screenStatus.preflight,
            "screen_live": screenStatus.live,
            "screen_needs_restart": screenStatus.needsRestart,
            "capture": ScreenCapture.source,
            "accessibility": axTrusted && postEvent,
            "ax_trusted": axTrusted,
            "post_event": postEvent,
            "accessibility_needs_restart": axTrusted && !postEvent,
            "session_locked": Permissions.sessionLocked(),
            "adhoc_signed": (signing["adhoc"] as? Bool) ?? false,
            "cdhash": (signing["cdhash"] as? String) ?? "",
            "bundle_path": Bundle.main.bundlePath,
            "signing": signing,
            "supports_window_input": true,
            "supports_skylight_routing": PIDEventPoster.shared.supportsWindowRouting,
            "pid": Int(getpid()),
            "version": version,
            "display": display,
        ]
        if let responsible = Permissions.responsibleApp() {
            out["responsible_app"] = responsible
        }
        return out
    }

    /// The refusal for a missing Screen Recording grant, with the capture layer's reason when it had one.
    private static func screenDenied(_ detail: String) -> HTTPResponse {
        let base = "Screen Recording is off for nanoMuse Computer Use"
        return Service.failure(403, "screen_denied", detail.isEmpty ? base : "\(base) (\(detail))")
    }

    /// A JSON number as a whole number within bounds (nil when absent or not a number).
    private static func integer(_ value: Any?, min lower: Double, max upper: Double) -> Int? {
        guard let number = Service.number(value), number.isFinite else { return nil }
        return Int(Swift.min(upper, Swift.max(lower, number)))
    }

    private func screenshot(_ body: [String: Any]) -> HTTPResponse {
        // `denied` is refused here; `unknown` (an SCK error that is not a refusal) lets the
        // capture try and report the real error, rather than guessing at the permission
        if Permissions.screenState() == .denied {
            return Service.screenDenied(Permissions.screenDetail())
        }
        let format = body["format"] as? String == "png" ? "png" : "jpeg"
        let quality = min(1, max(0.3, (Service.number(body["quality"]) ?? 80) / 100))
        let maxPixels = Service.integer(body["max_pixels"], min: 10_000, max: 50_000_000) ?? 2_000_000
        let width = Service.integer(body["width"], min: 0, max: 20_000)
        let height = Service.integer(body["height"], min: 0, max: 20_000)
        do {
            let shot = try Screenshot.take(width: width, height: height, maxPixels: maxPixels, format: format, quality: quality)
            let screen: [String: Any] = ["width": shot.screenWidth, "height": shot.screenHeight]
            var reply: [String: Any] = [
                "base64": shot.data.base64EncodedString(),
                "mime": shot.mime,
                "width": shot.width,
                "height": shot.height,
                "screen": screen,
                "scale": shot.scale,
                "capture": ScreenCapture.source,
            ]
            if let front = Permissions.frontmostWindow() {
                reply["active_window"] = front
            }
            return HTTPResponse(status: 200, body: reply)
        } catch Screenshot.Failure.black {
            return Service.failure(403, "screen_denied", "the picture is black — Screen Recording is off for nanoMuse Computer Use")
        } catch Screenshot.Failure.sessionLocked {
            return Service.failure(423, "session_locked", Screenshot.Failure.sessionLocked.description)
        } catch {
            return Service.captureFailure(error)
        }
    }

    /// `GET /windows`: the windows on screen, for the runtime's window mode (front to back).
    private func windows() -> HTTPResponse {
        if Permissions.screenState() == .denied {
            return Service.screenDenied(Permissions.screenDetail())
        }
        do {
            let list = try ScreenCapture.windows()
            return HTTPResponse(status: 200, body: ["windows": list.map { $0.json }, "capture": ScreenCapture.source])
        } catch {
            return Service.captureFailure(error)
        }
    }

    /// `POST /window { id, max_pixels?, format?, quality?, include_ax? }`: one window's own
    /// pixels, its frame, and optionally its compact AX element tree in picture pixels.
    private func window(_ body: [String: Any]) -> HTTPResponse {
        guard let id = Service.integer(body["id"], min: 1, max: Double(UInt32.max)) else {
            return Service.failure(400, "bad_request", "`id` must be a window id from /windows")
        }
        if Permissions.screenState() == .denied {
            return Service.screenDenied(Permissions.screenDetail())
        }
        let format = body["format"] as? String == "jpeg" ? "jpeg" : "png"
        let quality = min(1, max(0.3, (Service.number(body["quality"]) ?? 80) / 100))
        let maxPixels = Service.integer(body["max_pixels"], min: 0, max: 50_000_000) ?? 0
        let includeAX = (body["include_ax"] as? Bool) ?? true
        do {
            let shot = try Screenshot.window(id: UInt32(id), maxPixels: maxPixels, format: format, quality: quality)
            let frame: [String: Any] = ["id": id, "x": shot.originX, "y": shot.originY, "width": shot.screenWidth, "height": shot.screenHeight]
            var reply: [String: Any] = [
                "base64": shot.data.base64EncodedString(),
                "mime": shot.mime,
                "width": shot.width,
                "height": shot.height,
                "window": frame,
                "scale": shot.scale,
                "capture": ScreenCapture.source,
            ]
            if includeAX, Permissions.axTrusted(), let live = BackgroundWindow.lookupWindow(UInt32(id)) {
                let nodes = AXWindow.axTree(
                    pid: live.pid,
                    windowID: live.id,
                    windowFrame: live.frame,
                    imageWidth: shot.width,
                    imageHeight: shot.height
                )
                if !nodes.isEmpty {
                    reply["nodes"] = nodes
                }
            }
            return HTTPResponse(status: 200, body: reply)
        } catch Screenshot.Failure.noWindow(let missing) {
            return Service.failure(404, "no_window", "no window with id \(missing) is on screen")
        } catch Screenshot.Failure.sessionLocked {
            return Service.failure(423, "session_locked", Screenshot.Failure.sessionLocked.description)
        } catch {
            return Service.captureFailure(error)
        }
    }

    /// `POST /window/execute`: background window-targeted input (AX-first + SkyLight PID routing).
    private func windowExecute(_ body: [String: Any]) -> HTTPResponse {
        do {
            let result = try BackgroundWindow.execute(body)
            return HTTPResponse(status: 200, body: result)
        } catch BackgroundWindow.Failure.accessibilityDenied {
            return Service.failure(403, "accessibility_denied", "macOS has not granted nanoMuse Computer Use permission to send input. Check Accessibility for the helper in System Settings.")
        } catch BackgroundWindow.Failure.sessionLocked {
            return Service.failure(423, "session_locked", "macOS screen is locked; unlock the Mac before sending input")
        } catch BackgroundWindow.Failure.noWindow(let missing) {
            return Service.failure(404, "no_window", "no window with id \(missing) is on screen")
        } catch BackgroundWindow.Failure.windowChanged(let text) {
            return Service.failure(409, "window_changed", text)
        } catch BackgroundWindow.Failure.badRequest(let text) {
            return Service.failure(400, "bad_action", text)
        } catch BackgroundWindow.Failure.native(let text) {
            return Service.failure(500, "action_failed", text)
        } catch {
            return Service.failure(500, "action_failed", "\(error)")
        }
    }

    /// `POST /window/show { id }`: restore a hidden/minimized window in the background without activating.
    private func windowShow(_ body: [String: Any]) -> HTTPResponse {
        var req = body
        req["action"] = "show"
        return windowExecute(req)
    }

    /// `POST /window/ax { id, width?, height?, max_nodes? }`: read the window's compact AX tree.
    private func windowAx(_ body: [String: Any]) -> HTTPResponse {
        guard Permissions.axTrusted() else {
            return Service.failure(403, "accessibility_denied", "macOS has not granted nanoMuse Computer Use Accessibility permission.")
        }
        guard let id = Service.integer(body["id"], min: 1, max: Double(UInt32.max)) else {
            return Service.failure(400, "bad_request", "`id` must be a window id from /windows")
        }
        guard let live = BackgroundWindow.lookupWindow(UInt32(id)) else {
            return Service.failure(404, "no_window", "no window with id \(id) is on screen")
        }
        let imgW = Service.integer(body["width"], min: 1, max: 20_000) ?? max(1, Int(live.frame.width))
        let imgH = Service.integer(body["height"], min: 1, max: 20_000) ?? max(1, Int(live.frame.height))
        let maxNodes = Service.integer(body["max_nodes"], min: 1, max: 200) ?? 80
        let nodes = AXWindow.axTree(
            pid: live.pid,
            windowID: live.id,
            windowFrame: live.frame,
            imageWidth: imgW,
            imageHeight: imgH,
            maxNodes: maxNodes
        )
        return HTTPResponse(status: 200, body: ["id": id, "nodes": nodes])
    }

    /// A capture that failed: a refusal from the capture layer is 403 with its words; anything
    /// else is 500 with the error named (`ScreenCaptureKit userDeclined (-3801): …`, `no image
    /// came back from the capture`), which the shell's log and the runtime's error carry on.
    static func captureFailure(_ error: Error) -> HTTPResponse {
        if ScreenCapture.isDenied(error) {
            Permissions.forgetProbe()
            return Service.screenDenied(ScreenCapture.describe(error))
        }
        return Service.failure(500, "screenshot_failed", "no screenshot: \(ScreenCapture.describe(error))")
    }

    private func execute(_ body: [String: Any]) -> HTTPResponse {
        guard Permissions.accessibilityGranted() else {
            return Service.failure(403, "accessibility_denied", "macOS has not granted nanoMuse Computer Use permission to send input. Check Accessibility for the helper in System Settings.")
        }
        do {
            try Input.perform(body)
            return HTTPResponse(status: 200, body: ["ok": true, "note": ""])
        } catch Input.Failure.message(let text) {
            return Service.failure(400, "bad_action", text)
        } catch {
            return Service.failure(500, "action_failed", "\(error)")
        }
    }

    static func failure(_ status: Int, _ error: String, _ message: String) -> HTTPResponse {
        HTTPResponse(status: status, body: ["error": error, "message": message])
    }

    /// A JSON number (or a numeric string) as Double; nil for anything else.
    static func number(_ value: Any?) -> Double? {
        if let number = value as? NSNumber {
            return number.doubleValue
        }
        if let text = value as? String {
            return Double(text)
        }
        return nil
    }
}
