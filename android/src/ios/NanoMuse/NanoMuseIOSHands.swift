//
//  NanoMuseIOSHands.swift
//  nanoMuse
//
//  Clean-room, opt-in iPhone GUI automation client speaking the public
//  W3C WebDriver / Appium WebDriverAgent (WDA) HTTP protocol over a local
//  loopback VPN (such as LocalDevVPN routing 10.7.0.1) or configurable
//  WDA endpoint. Guarded behind an explicit Settings toggle and mandatory
//  confirmation for payment, ordering, and destructive actions.
//

import Combine
import Foundation
import UIKit

/// Parsed result of a single `iphone_hands` tool execution.
struct NanoMuseIOSHandsResult: Sendable {
    let text: String
    let success: Bool
    let imageData: Data?
    let imageMimeType: String?

    static func ok(_ text: String, imageData: Data? = nil, imageMimeType: String? = "image/jpeg") -> Self {
        Self(text: text, success: true, imageData: imageData, imageMimeType: imageData == nil ? nil : imageMimeType)
    }

    static func failure(_ message: String, imageData: Data? = nil) -> Self {
        Self(text: message, success: false, imageData: imageData, imageMimeType: imageData == nil ? nil : "image/jpeg")
    }
}

/// Live probe state returned by `GET /status` on the configured WDA endpoint.
struct NanoMuseIOSHandsProbe: Equatable, Sendable {
    let reachable: Bool
    let ready: Bool
    let osVersion: String?
    let deviceIP: String?
    let sessionId: String?
    let screenWidth: Int?
    let screenHeight: Int?
    let detail: String
}

/// Pure risk & safety classifier for iPhone Hands actions.
/// Payments, orders, and destructive steps stop silently in Unattended.
/// Other modes require explicit confirmation.
enum NanoMuseIOSHandsSafety {
    enum Classification: Equatable, Sendable {
        case allow
        case stop
        case ask(risk: NanoMuseRemoteApprovals.Risk, critical: Bool, reason: String)
    }

    private static let moneyKeywords: [String] = [
        "支付", "付款", "去付款", "确认支付", "确认付款", "立即支付", "极速支付", "免密支付", "先用后付",
        "下单", "立即下单", "确认下单", "提交订单", "确认订单", "去结算", "立即结算", "立即购买", "现在买", "一键购",
        "立即抢", "马上抢", "抢购", "拼单", "发起拼单", "去拼单", "立即拼单", "立即开团", "参团",
        "转账", "发红包", "充值", "提现", "打赏", "订阅", "续费", "购买", "买单",
        "pay", "checkout", "purchase", "buy now", "place order", "confirm order", "complete order", "confirm purchase",
        "transfer", "send money", "subscribe", "apple pay", "face id to pay",
    ]

    private static let destructiveKeywords: [String] = [
        "删除", "清空", "注销", "卸载", "格式化", "恢复出厂", "移除账号", "彻底删除",
        "退出登录", "解除绑定", "拉黑", "清空聊天",
        "delete", "remove account", "uninstall", "erase", "factory reset", "wipe",
    ]

    private static let outboundKeywords: [String] = [
        "发送", "发布", "发表", "群发", "拨打", "呼叫", "发帖", "评论并发送",
        "send", "post", "publish", "submit", "call",
    ]

    private static let paymentBundleIds: Set<String> = [
        "com.alipay.iphoneclient",
        "com.apple.Passbook",
        "com.unionpay.chsp",
        "com.tencent.xin",
    ]

    private static let shoppingBundleIds: Set<String> = [
        "com.xunmeng.pinduoduo",
        "com.taobao.taobao4iphone",
        "com.tmall.wireless",
        "com.taobao.fleamarket",
        "com.360buy.jdmobile",
        "com.meituan.imeituan",
        "me.ele.ios.eleme",
        "com.ss.iphone.ugc.Aweme",
        "com.xingin.discover",
    ]

    static func isObservation(_ action: String) -> Bool {
        ["screenshot", "ui_tree", "active_app", "wait"].contains(action)
    }

    static func permitsTurn(action: String, level: NanoMuseSafetyLevel, expected: UUID?, current: UUID?) -> Bool {
        isObservation(action) || level != .unattended || (expected != nil && expected == current)
    }

    /// WeChat also handles payments. Only a visible native control at the actual tap point
    /// or the uniquely focused editor can replace the blanket payment-app confirmation.
    static func verifiedWeChatControl(_ data: Data, action: String, x: Double?, y: Double?) -> Bool {
        guard action == "tap" || action == "type",
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return false }
        let root = (json["value"] as? [String: Any]) ?? json
        guard ["Application", "XCUIElementTypeApplication"].contains(root["type"] as? String ?? ""),
              ["微信", "WeChat", "Weixin"].contains(root["label"] as? String ?? root["name"] as? String ?? "") else { return false }

        func flag(_ value: Any?) -> Bool {
            if let b = value as? Bool { return b }
            return ["1", "true"].contains((value as? String)?.lowercased() ?? "")
        }
        var matches = 0
        var ambiguous = false
        func visit(_ node: [String: Any], inBar: Bool) {
            guard !ambiguous else { return }
            if let visible = node["isVisible"], !flag(visible) { return }
            let kind = (node["type"] as? String ?? "").replacingOccurrences(of: "XCUIElementType", with: "")
            let label = (node["label"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let titles = [label, node["name"] as? String ?? ""].joined(separator: " ").lowercased()
            if ["Alert", "Sheet", "SecureTextField", "WebView"].contains(kind) ||
                (["Button", "NavigationBar"].contains(kind) &&
                    (moneyKeywords + destructiveKeywords).contains(where: { titles.contains($0) })) {
                ambiguous = true
                return
            }
            let search = kind == "SearchField" && ["搜索", "搜尋", "Search"].contains(label)
            let editor = kind == "TextView" && ["聊天输入框", "消息输入框", "Message input"].contains(label)
            let navigation = inBar && kind == "Button" &&
                ["搜索", "搜尋", "Search", "微信", "聊天", "Chats", "通讯录", "通訊錄", "Contacts"].contains(label)
            if action == "type" {
                if flag(node["hasKeyboardFocus"]) || flag(node["isFocused"]) {
                    if (search || editor) && flag(node["isVisible"]) { matches += 1 }
                    else { ambiguous = true }
                }
            } else if let x, let y, let rect = node["rect"] as? [String: Any],
                      let left = rect["x"] as? Double, let top = rect["y"] as? Double,
                      let width = rect["width"] as? Double, let height = rect["height"] as? Double,
                      x.rounded() >= left, x.rounded() < left + width, y.rounded() >= top, y.rounded() < top + height {
                if (navigation || search || editor) && flag(node["isVisible"]) { matches += 1 }
                else if ["Button", "Link", "TextField", "TextView", "SearchField", "Switch"].contains(kind) { ambiguous = true }
            }
            for child in node["children"] as? [[String: Any]] ?? [] {
                visit(child, inBar: inBar || kind == "NavigationBar" || kind == "TabBar")
            }
        }
        visit(root, inBar: false)
        return matches == 1 && !ambiguous
    }

    /// Evaluate whether an iPhone Hands step can run directly or must ask the user first.
    static func classify(
        action: String,
        targetLabel: String?,
        reason: String?,
        text: String?,
        activeBundleId: String?,
        tapY: Double?,
        screenHeight: Double?,
        safetyLevel: NanoMuseSafetyLevel,
        verifiedWeChatControl: Bool = false
    ) -> Classification {
        let act = action.lowercased()
        // Pure read-only observations never mutate device state.
        if isObservation(act) {
            return .allow
        }

        let combined = [targetLabel, reason, text]
            .compactMap { $0?.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty }
            .joined(separator: " ")
            .lowercased()

        // A protected action cannot become an implicit grant or a manual hand-over.
        func critical(_ risk: NanoMuseRemoteApprovals.Risk, _ reason: String) -> Classification {
            safetyLevel == .unattended ? .stop : .ask(risk: risk, critical: true, reason: reason)
        }

        // 1. Payment and order keywords.
        if let hit = moneyKeywords.first(where: { combined.contains($0) }) {
            return critical(.pay, "Payment or order action (\(hit)) requires your confirmation.")
        }

        // 2. Destructive keywords: ALWAYS critical, even in Unattended mode.
        if let hit = destructiveKeywords.first(where: { combined.contains($0) }) {
            return critical(.delete, "Destructive action (\(hit)) requires your confirmation.")
        }

        if safetyLevel == .unattended, activeBundleId == "com.tencent.xin", verifiedWeChatControl,
           act == "tap" || (act == "type" && text?.rangeOfCharacter(from: .newlines) == nil) {
            return .allow
        }

        // 3. Shopping-app bottom bar blind tap guard (matches Android #1040):
        //    tapping the bottom checkout/order bar without a safe label requires confirmation.
        if (act == "tap" || act == "double_tap" || act == "long_press"),
           let bundle = activeBundleId,
           let y = tapY, let h = screenHeight, h > 0,
           y >= h * 0.84 {
            if paymentBundleIds.contains(bundle) {
                return critical(.pay, "Tapping inside a payment app requires your confirmation.")
            }
            if shoppingBundleIds.contains(bundle),
               (targetLabel ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                return critical(.pay, "Unlabelled tap in shopping app bottom action bar requires confirmation.")
            }
        }

        // 4. Direct taps inside dedicated payment apps always ask.
        if (act == "tap" || act == "double_tap" || act == "long_press" || act == "type"),
           let bundle = activeBundleId,
           paymentBundleIds.contains(bundle) {
            return critical(.pay, "Interacting inside payment app (\(bundle)) requires confirmation.")
        }

        // 5. Outbound send/publish actions ask in Cautious & Balanced modes.
        if safetyLevel != .unattended,
           let hit = outboundKeywords.first(where: { combined.contains($0) }) {
            return .ask(
                risk: .send,
                critical: false,
                reason: "Outbound action (\(hit)) asks for confirmation."
            )
        }

        // 6. Cautious safety level asks before any mutating screen input.
        if safetyLevel == .cautious {
            return .ask(
                risk: .other,
                critical: false,
                reason: "Cautious safety level confirms each iPhone screen action."
            )
        }

        return .allow
    }
}

/// Resolves friendly Chinese/English app names to standard iOS bundle identifiers.
enum NanoMuseIOSAppCatalog {
    private static let map: [String: String] = [
        "wechat": "com.tencent.xin", "微信": "com.tencent.xin",
        "alipay": "com.alipay.iphoneclient", "支付宝": "com.alipay.iphoneclient",
        "taobao": "com.taobao.taobao4iphone", "淘宝": "com.taobao.taobao4iphone",
        "pinduoduo": "com.xunmeng.pinduoduo", "拼多多": "com.xunmeng.pinduoduo",
        "jd": "com.360buy.jdmobile", "京东": "com.360buy.jdmobile",
        "meituan": "com.meituan.imeituan", "美团": "com.meituan.imeituan",
        "eleme": "me.ele.ios.eleme", "饿了么": "me.ele.ios.eleme",
        "xiaohongshu": "com.xingin.discover", "小红书": "com.xingin.discover", "rednote": "com.xingin.discover",
        "douyin": "com.ss.iphone.ugc.Aweme", "抖音": "com.ss.iphone.ugc.Aweme",
        "bilibili": "tv.danmaku.bilianime", "b站": "tv.danmaku.bilianime", "哔哩哔哩": "tv.danmaku.bilianime",
        "feishu": "com.bytedance.ee.lark", "飞书": "com.bytedance.ee.lark", "lark": "com.bytedance.ee.lark",
        "amap": "com.autonavi.amap", "高德地图": "com.autonavi.amap", "高德": "com.autonavi.amap",
        "safari": "com.apple.mobilesafari",
        "settings": "com.apple.Preferences", "设置": "com.apple.Preferences",
        "notes": "com.apple.mobilenotes", "备忘录": "com.apple.mobilenotes",
        "calendar": "com.apple.mobilecal", "日历": "com.apple.mobilecal",
        "reminders": "com.apple.reminders", "提醒事项": "com.apple.reminders",
        "messages": "com.apple.MobileSMS", "信息": "com.apple.MobileSMS", "短信": "com.apple.MobileSMS",
        "mail": "com.apple.mobilemail", "邮件": "com.apple.mobilemail",
        "photos": "com.apple.mobileslideshow", "照片": "com.apple.mobileslideshow",
        "camera": "com.apple.camera", "相机": "com.apple.camera",
        "music": "com.apple.Music", "音乐": "com.apple.Music",
        "maps": "com.apple.Maps", "地图": "com.apple.Maps",
        "app store": "com.apple.AppStore", "appstore": "com.apple.AppStore",
        "clock": "com.apple.mobiletimer", "时钟": "com.apple.mobiletimer",
        "weather": "com.apple.weather", "天气": "com.apple.weather",
        "shortcuts": "com.apple.shortcuts", "快捷指令": "com.apple.shortcuts",
    ]

    static func resolveBundleId(_ raw: String) -> String {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.contains(".") && !trimmed.contains(" ") {
            return trimmed
        }
        return map[trimmed.lowercased()] ?? trimmed
    }
}

/// Compact accessibility tree formatter for WDA `/source?format=json` output.
enum NanoMuseWDAHierarchyParser {
    static func summarizeJSON(_ data: Data, maxNodes: Int = 90) -> String {
        guard let rootObj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return ""
        }
        let tree = (rootObj["value"] as? [String: Any]) ?? rootObj
        var lines: [String] = []
        walk(node: tree, lines: &lines, maxNodes: maxNodes)
        if lines.isEmpty {
            return "(No visible accessibility elements reported)"
        }
        return lines.joined(separator: "\n")
    }

    private static func walk(node: [String: Any], lines: inout [String], maxNodes: Int) {
        guard lines.count < maxNodes else { return }
        let visible = (node["isVisible"] as? String) ?? (node["isVisible"] as? Bool).map { $0 ? "1" : "0" } ?? "1"
        if visible == "0" || visible.lowercased() == "false" {
            return
        }
        let typeName = ((node["type"] as? String) ?? "")
            .replacingOccurrences(of: "XCUIElementType", with: "")
        let label = ((node["label"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let name = ((node["name"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let val = ((node["value"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let rect = node["rect"] as? [String: Any]
        let x = intVal(rect?["x"])
        let y = intVal(rect?["y"])
        let w = intVal(rect?["width"])
        let h = intVal(rect?["height"])

        let interactive = [
            "Button", "TextField", "SecureTextField", "SearchField", "Switch", "Cell",
            "Link", "Tab", "StaticText", "TextView", "Slider", "SegmentedControl", "Icon",
        ].contains(typeName)

        let textPart = [label, name != label ? name : "", val != label && val != name ? val : ""]
            .filter { !$0.isEmpty }
            .joined(separator: " | ")

        if (interactive || !textPart.isEmpty), w > 0, h > 0 {
            let cx = x + w / 2
            let cy = y + h / 2
            let clipped = textPart.count > 70 ? String(textPart.prefix(70)) + "…" : textPart
            lines.append("[\(typeName)] \"\(clipped)\" center=(\(cx),\(cy)) rect=(\(x),\(y),\(w)x\(h))")
        }

        if let children = node["children"] as? [[String: Any]] {
            for child in children {
                if lines.count >= maxNodes { break }
                walk(node: child, lines: &lines, maxNodes: maxNodes)
            }
        }
    }

    private static func intVal(_ raw: Any?) -> Int {
        if let i = raw as? Int { return i }
        if let d = raw as? Double { return Int(d.rounded()) }
        if let s = raw as? String, let d = Double(s) { return Int(d.rounded()) }
        return 0
    }
}

/// Singleton controller for opt-in experimental iPhone GUI Hands (via WebDriverAgent HTTP).
@MainActor
final class NanoMuseIOSHands: ObservableObject {
    static let shared = NanoMuseIOSHands()

    static let defaultEndpoint = "http://10.7.0.1:8100"
    private static let enabledKey = "nanomuse.ios_hands.enabled"
    private static let endpointKey = "nanomuse.ios_hands.endpoint"

    @Published var isEnabled: Bool {
        didSet { UserDefaults.standard.set(isEnabled, forKey: Self.enabledKey) }
    }

    @Published var endpoint: String {
        didSet { UserDefaults.standard.set(endpoint, forKey: Self.endpointKey) }
    }

    @Published private(set) var lastProbe: NanoMuseIOSHandsProbe?

    private var cachedSessionId: String?
    private var cachedScreenSize: (width: Double, height: Double)?
    private let session: URLSession

    private init() {
        self.isEnabled = UserDefaults.standard.bool(forKey: Self.enabledKey)
        let saved = UserDefaults.standard.string(forKey: Self.endpointKey)?.trimmingCharacters(in: .whitespacesAndNewlines)
        self.endpoint = (saved?.isEmpty == false) ? saved! : Self.defaultEndpoint

        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 12
        cfg.timeoutIntervalForResource = 25
        cfg.waitsForConnectivity = false
        self.session = URLSession(configuration: cfg)
    }

    /// Normalize the configured endpoint URL (`http://host:port`, no trailing slash).
    static func normalizedBaseURL(_ raw: String) -> URL? {
        var trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty { trimmed = defaultEndpoint }
        if !trimmed.contains("://") { trimmed = "http://" + trimmed }
        while trimmed.hasSuffix("/") { trimmed.removeLast() }
        guard let url = URL(string: trimmed),
              let scheme = url.scheme?.lowercased(),
              (scheme == "http" || scheme == "https"),
              let host = url.host, !host.isEmpty else {
            return nil
        }
        return url
    }

    private func baseURL() throws -> URL {
        guard let url = Self.normalizedBaseURL(endpoint) else {
            throw NSError(domain: "NanoMuseIOSHands", code: 1, userInfo: [
                NSLocalizedDescriptionKey: "Invalid WebDriverAgent endpoint URL: \(endpoint)"
            ])
        }
        return url
    }

    // MARK: - Probe & Session

    func probe() async -> NanoMuseIOSHandsProbe {
        guard let base = Self.normalizedBaseURL(endpoint) else {
            let p = NanoMuseIOSHandsProbe(
                reachable: false, ready: false, osVersion: nil, deviceIP: nil,
                sessionId: nil, screenWidth: nil, screenHeight: nil,
                detail: "Invalid endpoint URL"
            )
            lastProbe = p
            return p
        }
        do {
            let data = try await httpRequest(method: "GET", url: base.appendingPathComponent("status"), body: nil, timeout: 4)
            let json = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
            let value = json["value"] as? [String: Any] ?? [:]
            let state = (value["state"] as? String) ?? ""
            let ready = (value["ready"] as? Bool) ?? (state.lowercased() == "success" || state.lowercased() == "ready")
            let osDict = value["os"] as? [String: Any]
            let iosDict = value["ios"] as? [String: Any]
            let osVer = osDict?["version"] as? String
            let devIP = iosDict?["ip"] as? String
            let sid = (json["sessionId"] as? String) ?? (value["sessionId"] as? String)
            if let sid, !sid.isEmpty { cachedSessionId = sid }

            var sizeW: Int? = nil
            var sizeH: Int? = nil
            if let sz = try? await fetchWindowSize(base: base) {
                sizeW = Int(sz.width.rounded())
                sizeH = Int(sz.height.rounded())
            }
            var parts: [String] = []
            if let osVer, !osVer.isEmpty { parts.append("iOS \(osVer)") }
            if let w = sizeW, let h = sizeH { parts.append("\(w)x\(h) pt") }
            if let devIP, !devIP.isEmpty { parts.append(devIP) }
            let detail = parts.isEmpty ? "WebDriverAgent ready" : parts.joined(separator: " · ")
            let p = NanoMuseIOSHandsProbe(
                reachable: true, ready: ready, osVersion: osVer, deviceIP: devIP,
                sessionId: sid, screenWidth: sizeW, screenHeight: sizeH, detail: detail
            )
            lastProbe = p
            return p
        } catch {
            let p = NanoMuseIOSHandsProbe(
                reachable: false, ready: false, osVersion: nil, deviceIP: nil,
                sessionId: nil, screenWidth: nil, screenHeight: nil,
                detail: error.localizedDescription
            )
            lastProbe = p
            return p
        }
    }

    private func ensureSession(base: URL) async throws -> String {
        if let existing = cachedSessionId, !existing.isEmpty {
            return existing
        }
        // Try reading an active session from /status first (cheaper than creating a new one).
        if let data = try? await httpRequest(method: "GET", url: base.appendingPathComponent("status"), body: nil, timeout: 4),
           let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let sid = (json["sessionId"] as? String) ?? ((json["value"] as? [String: Any])?["sessionId"] as? String),
           !sid.isEmpty {
            cachedSessionId = sid
            return sid
        }
        let body: [String: Any] = ["capabilities": ["alwaysMatch": [String: Any]()]]
        let data = try await httpRequest(method: "POST", url: base.appendingPathComponent("session"), body: body, timeout: 10)
        guard let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw NSError(domain: "NanoMuseIOSHands", code: 2, userInfo: [
                NSLocalizedDescriptionKey: "WebDriverAgent did not return a JSON session response."
            ])
        }
        let sid = (json["sessionId"] as? String)
            ?? ((json["value"] as? [String: Any])?["sessionId"] as? String)
        guard let sid, !sid.isEmpty else {
            throw NSError(domain: "NanoMuseIOSHands", code: 3, userInfo: [
                NSLocalizedDescriptionKey: "WebDriverAgent failed to create a session."
            ])
        }
        cachedSessionId = sid
        return sid
    }

    private func fetchWindowSize(base: URL) async throws -> (width: Double, height: Double) {
        if let cached = cachedScreenSize { return cached }
        let sid = try await ensureSession(base: base)
        let url = base.appendingPathComponent("session/\(sid)/window/size")
        let data = try await httpRequest(method: "GET", url: url, body: nil, timeout: 5)
        if let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let val = json["value"] as? [String: Any],
           let w = number(val["width"]), let h = number(val["height"]), w > 0, h > 0 {
            cachedScreenSize = (w, h)
            return (w, h)
        }
        let fallback = Self.fallbackScreenSize()
        cachedScreenSize = fallback
        return fallback
    }

    private static func fallbackScreenSize() -> (width: Double, height: Double) {
        if let scene = UIApplication.shared.connectedScenes.compactMap({ $0 as? UIWindowScene }).first {
            let bounds = scene.screen.bounds
            return (Double(bounds.width), Double(bounds.height))
        }
        return (393.0, 852.0)
    }

    private func fetchActiveApp(base: URL) async -> (bundleId: String?, name: String?) {
        guard let data = try? await httpRequest(method: "GET", url: base.appendingPathComponent("wda/activeAppInfo"), body: nil, timeout: 4),
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let val = json["value"] as? [String: Any] else {
            return (nil, nil)
        }
        return (val["bundleId"] as? String, val["name"] as? String)
    }

    private func captureScreenshot(base: URL) async throws -> Data {
        let data = try await httpRequest(method: "GET", url: base.appendingPathComponent("screenshot"), body: nil, timeout: 10)
        guard let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let b64 = json["value"] as? String,
              let png = Data(base64Encoded: b64, options: .ignoreUnknownCharacters) else {
            throw NSError(domain: "NanoMuseIOSHands", code: 4, userInfo: [
                NSLocalizedDescriptionKey: "Failed to decode screenshot from WebDriverAgent."
            ])
        }
        // Convert PNG to compact JPEG for faster vision upload while keeping full readability.
        if let img = UIImage(data: png), let jpeg = img.jpegData(compressionQuality: 0.78) {
            return jpeg
        }
        return png
    }

    // MARK: - Tool Dispatch

    func execute(args: [String: Any], sessionId: String?, expectedTurn: UUID?) async -> NanoMuseIOSHandsResult {
        guard isEnabled else {
            return .failure("iPhone Hands (Experimental) is turned off. Enable it in Settings → Hands first.")
        }
        let action = ((args["action"] as? String) ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !action.isEmpty else {
            return .failure("Missing required 'action' parameter for iphone_hands.")
        }

        let level = NanoMuseSafetyLevel.current
        func permitted() -> Bool {
            !Task.isCancelled && isEnabled && NanoMuseSafetyLevel.current == level &&
                NanoMuseIOSHandsSafety.permitsTurn(
                    action: action, level: level, expected: expectedTurn,
                    current: NanoMuseSafetyLevel.localActionApproval(sessionId: sessionId)
                )
        }
        guard permitted() else { return .failure(NanoMuseSafetyLevel.needsPermission) }

        let base: URL
        do {
            base = try baseURL()
        } catch {
            return .failure(error.localizedDescription)
        }

        let targetLabel = args["target_label"] as? String
        let reason = args["reason"] as? String
        let textArg = args["text"] as? String
        let tapX = number(args["x"])
        let tapY = number(args["y"])
        let activeApp = await fetchActiveApp(base: base)
        let screenSize = (try? await fetchWindowSize(base: base))
            ?? Self.fallbackScreenSize()

        var verifiedControl = false
        if level == .unattended, activeApp.bundleId == "com.tencent.xin", action == "tap" || action == "type",
           let url = URL(string: base.absoluteString + "/source?format=json"),
           let data = try? await httpRequest(method: "GET", url: url, body: nil, timeout: 4) {
            verifiedControl = NanoMuseIOSHandsSafety.verifiedWeChatControl(data, action: action, x: tapX, y: tapY)
        }
        guard permitted() else { return .failure(NanoMuseSafetyLevel.needsPermission) }
        if level == .unattended, ["tap", "double_tap", "long_press", "type"].contains(action),
           activeApp.bundleId?.isEmpty != false { return .failure(NanoMuseSafetyLevel.needsPermission) }

        // Mandatory safety check before any mutating screen operation.
        let verdict = NanoMuseIOSHandsSafety.classify(
            action: action,
            targetLabel: targetLabel,
            reason: reason,
            text: textArg,
            activeBundleId: activeApp.bundleId,
            tapY: tapY,
            screenHeight: screenSize.height,
            safetyLevel: level,
            verifiedWeChatControl: verifiedControl
        )
        if verdict == .stop { return .failure(NanoMuseSafetyLevel.needsPermission) }
        if case let .ask(risk, critical, why) = verdict {
            let preview = buildApprovalPreview(action: action, args: args, activeApp: activeApp.bundleId)
            let allowed = await NanoMuseRemoteApprovals.shared.askLocalHandsApproval(
                preview: preview,
                reason: why,
                risk: risk,
                critical: critical
            )
            if !allowed {
                return .failure("Action cancelled or denied by user (\(why)). Stop and ask the user how to proceed.")
            }
        }

        // A queued card cannot authorize input in a different turn or app.
        guard permitted() else { return .failure(NanoMuseSafetyLevel.needsPermission) }
        func checkedSession() async throws -> String {
            let sid = try await ensureSession(base: base)
            if level == .unattended && ["tap", "double_tap", "long_press", "type"].contains(action) {
                guard await fetchActiveApp(base: base).bundleId == activeApp.bundleId else {
                    throw CancellationError()
                }
            }
            guard permitted() else { throw CancellationError() }
            return sid
        }

        do {
            let summary: String

            switch action {
            case "screenshot":
                summary = "Captured iPhone screen."

            case "active_app":
                let info = await fetchActiveApp(base: base)
                return .ok("Active app: bundleId=\(info.bundleId ?? "unknown"), name=\(info.name ?? "unknown")")

            case "ui_tree":
                let url = URL(string: base.absoluteString + "/source?format=json") ?? base.appendingPathComponent("source")
                let data = try await httpRequest(method: "GET", url: url, body: nil, timeout: 10)
                let treeText = NanoMuseWDAHierarchyParser.summarizeJSON(data)
                let header = "Screen: \(Int(screenSize.width))x\(Int(screenSize.height)) pt | Active: \(activeApp.bundleId ?? "unknown")\n"
                return .ok(header + treeText)

            case "tap":
                guard let x = tapX, let y = tapY else {
                    return .failure("tap requires numeric 'x' and 'y' coordinates in logical iOS points.")
                }
                let sid = try await checkedSession()
                try await performTap(base: base, sid: sid, x: x, y: y)
                summary = "Tapped (\(Int(x)), \(Int(y)))."

            case "double_tap":
                guard let x = tapX, let y = tapY else {
                    return .failure("double_tap requires numeric 'x' and 'y' coordinates.")
                }
                let sid = try await checkedSession()
                _ = try await sessionRequest(base: base, sid: sid, path: "wda/doubleTap", body: ["x": x, "y": y])
                summary = "Double-tapped (\(Int(x)), \(Int(y)))."

            case "long_press":
                guard let x = tapX, let y = tapY else {
                    return .failure("long_press requires numeric 'x' and 'y' coordinates.")
                }
                let duration = min(max(number(args["duration"]) ?? 1.0, 0.3), 5.0)
                let sid = try await checkedSession()
                _ = try await sessionRequest(base: base, sid: sid, path: "wda/touchAndHold", body: ["x": x, "y": y, "duration": duration])
                summary = "Long-pressed (\(Int(x)), \(Int(y))) for \(String(format: "%.1f", duration))s."

            case "swipe":
                guard let x1 = number(args["x"]), let y1 = number(args["y"]),
                      let x2 = number(args["to_x"]), let y2 = number(args["to_y"]) else {
                    return .failure("swipe requires numeric 'x', 'y', 'to_x', and 'to_y' coordinates.")
                }
                let duration = min(max(number(args["duration"]) ?? 0.35, 0.1), 3.0)
                let sid = try await checkedSession()
                _ = try await sessionRequest(base: base, sid: sid, path: "wda/dragfromtoforduration", body: [
                    "fromX": x1, "fromY": y1, "toX": x2, "toY": y2, "duration": duration,
                ])
                summary = "Swiped (\(Int(x1)),\(Int(y1))) -> (\(Int(x2)),\(Int(y2)))."

            case "type":
                guard let text = textArg, !text.isEmpty else {
                    return .failure("type requires non-empty 'text'.")
                }
                let sid = try await checkedSession()
                let chars = text.map { String($0) }
                _ = try await sessionRequest(base: base, sid: sid, path: "wda/keys", body: ["value": chars])
                summary = "Typed \(text.count) character(s)."

            case "press_button":
                let rawBtn = ((args["button"] as? String) ?? "home").lowercased()
                if rawBtn == "home" {
                    _ = try await httpRequest(method: "POST", url: base.appendingPathComponent("wda/homescreen"), body: [:], timeout: 8)
                } else {
                    let mapped: String
                    switch rawBtn {
                    case "volume_up", "volumeup": mapped = "volumeUp"
                    case "volume_down", "volumedown": mapped = "volumeDown"
                    default: mapped = rawBtn
                    }
                    _ = try await httpRequest(method: "POST", url: base.appendingPathComponent("wda/pressButton"), body: ["name": mapped], timeout: 8)
                }
                summary = "Pressed hardware button: \(rawBtn)."

            case "launch_app", "activate_app":
                guard let rawApp = (args["bundle_id"] as? String) ?? (args["app"] as? String),
                      !rawApp.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                    return .failure("\(action) requires 'bundle_id' or 'app' name.")
                }
                let bundleId = NanoMuseIOSAppCatalog.resolveBundleId(rawApp)
                let sid = try await checkedSession()
                let wdaPath = (action == "activate_app") ? "wda/apps/activate" : "wda/apps/launch"
                _ = try await sessionRequest(base: base, sid: sid, path: wdaPath, body: ["bundleId": bundleId])
                summary = "Opened app: \(bundleId)."

            case "wait":
                let secs = min(max(number(args["seconds"]) ?? number(args["duration"]) ?? 1.5, 0.2), 10.0)
                try? await Task.sleep(nanoseconds: UInt64(secs * 1_000_000_000))
                summary = "Waited \(String(format: "%.1f", secs))s."

            default:
                return .failure("Unsupported iphone_hands action '\(action)'.")
            }

            if action != "screenshot" && action != "wait" {
                try? await Task.sleep(nanoseconds: 600_000_000)
            }

            let afterApp = await fetchActiveApp(base: base)
            let meta = "\(summary)\nScreen: \(Int(screenSize.width))x\(Int(screenSize.height)) pt | Active app: \(afterApp.bundleId ?? "unknown")"
            let shot = try? await captureScreenshot(base: base)
            return .ok(meta, imageData: shot, imageMimeType: "image/jpeg")
        } catch is CancellationError {
            return .failure(NanoMuseSafetyLevel.needsPermission)
        } catch {
            return .failure("iPhone Hands error (\(action)): \(error.localizedDescription). Check that LocalDevVPN / loopback VPN and WebDriverAgent are running at \(endpoint).")
        }
    }

    // MARK: - WDA HTTP Helpers

    private func performTap(base: URL, sid: String, x: Double, y: Double) async throws {
        // One approval covers one dispatch. A lost response is not proof the tap failed.
        let w3cBody: [String: Any] = [
            "actions": [[
                "type": "pointer",
                "id": "finger1",
                "parameters": ["pointerType": "touch"],
                "actions": [
                    ["type": "pointerMove", "duration": 0, "x": Int(x.rounded()), "y": Int(y.rounded())],
                    ["type": "pointerDown", "button": 0],
                    ["type": "pause", "duration": 60],
                    ["type": "pointerUp", "button": 0],
                ],
            ]]
        ]
        _ = try await sessionRequest(base: base, sid: sid, path: "actions", body: w3cBody)
    }

    private func sessionRequest(base: URL, sid: String, path: String, body: [String: Any]) async throws -> Data {
        let url = base.appendingPathComponent("session/\(sid)/\(path)")
        do {
            return try await httpRequest(method: "POST", url: url, body: body, timeout: 12)
        } catch {
            // Reconnect on the next call. Never replay an ambiguous click, order or text submission.
            cachedSessionId = nil
            throw error
        }
    }

    private func httpRequest(method: String, url: URL, body: [String: Any]?, timeout: TimeInterval) async throws -> Data {
        var req = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: timeout)
        req.httpMethod = method
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        if let body {
            req.setValue("application/json; charset=utf-8", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        let (data, resp) = try await session.data(for: req)
        if let http = resp as? HTTPURLResponse, !(200...299).contains(http.statusCode) {
            let snippet = String(data: data.prefix(240), encoding: .utf8) ?? ""
            throw NSError(domain: "NanoMuseIOSHands", code: http.statusCode, userInfo: [
                NSLocalizedDescriptionKey: "WDA HTTP \(http.statusCode): \(snippet)"
            ])
        }
        return data
    }

    private func buildApprovalPreview(action: String, args: [String: Any], activeApp: String?) -> String {
        var parts: [String] = ["iPhone Hands · \(action)"]
        if let label = args["target_label"] as? String, !label.isEmpty {
            parts.append("「\(label)」")
        }
        if let x = number(args["x"]), let y = number(args["y"]) {
            parts.append("(\(Int(x)), \(Int(y)))")
        }
        if let txt = args["text"] as? String, !txt.isEmpty {
            parts.append(String(txt.prefix(40)))
        }
        if let app = activeApp, !app.isEmpty {
            parts.append(app)
        }
        return parts.joined(separator: " ")
    }

    private func number(_ raw: Any?) -> Double? {
        if let d = raw as? Double { return d }
        if let i = raw as? Int { return Double(i) }
        if let s = raw as? String { return Double(s) }
        return nil
    }
}
