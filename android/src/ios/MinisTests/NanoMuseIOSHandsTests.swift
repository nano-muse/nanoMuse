import XCTest
@testable import Minis

final class NanoMuseIOSHandsTests: XCTestCase {

    @MainActor
    func testNormalizedBaseURL() {
        let expectedDefault = NanoMuseIOSHands.defaultEndpoint
        XCTAssertEqual(NanoMuseIOSHands.normalizedBaseURL("10.7.0.1:8100")?.absoluteString, "http://10.7.0.1:8100")
        XCTAssertEqual(NanoMuseIOSHands.normalizedBaseURL("http://10.7.0.1:8100///")?.absoluteString, "http://10.7.0.1:8100")
        XCTAssertEqual(NanoMuseIOSHands.normalizedBaseURL("   ")?.absoluteString, expectedDefault)
        XCTAssertNil(NanoMuseIOSHands.normalizedBaseURL("ftp://10.7.0.1:8100"))
    }

    func testAppCatalogResolvesChineseAndEnglishNames() {
        XCTAssertEqual(NanoMuseIOSAppCatalog.resolveBundleId("微信"), "com.tencent.xin")
        XCTAssertEqual(NanoMuseIOSAppCatalog.resolveBundleId("Settings"), "com.apple.Preferences")
        XCTAssertEqual(NanoMuseIOSAppCatalog.resolveBundleId("拼多多"), "com.xunmeng.pinduoduo")
        XCTAssertEqual(NanoMuseIOSAppCatalog.resolveBundleId("com.example.custom"), "com.example.custom")
    }

    func testPaymentAndOrderStopSilentlyInUnattended() {
        let verdict = NanoMuseIOSHandsSafety.classify(
            action: "tap",
            targetLabel: "立即拼单",
            reason: "checkout",
            text: nil,
            activeBundleId: "com.xunmeng.pinduoduo",
            tapY: 800,
            screenHeight: 852,
            safetyLevel: .unattended
        )
        XCTAssertEqual(verdict, .stop)
        let balanced = NanoMuseIOSHandsSafety.classify(
            action: "tap", targetLabel: "立即拼单", reason: "checkout", text: nil,
            activeBundleId: "com.xunmeng.pinduoduo", tapY: 800, screenHeight: 852, safetyLevel: .balanced
        )
        guard case .ask(.pay, true, _) = balanced else { return XCTFail("Balanced must still ask") }
    }

    func testUnlabelledBottomBarTapInShoppingAppRequiresApproval() {
        let verdict = NanoMuseIOSHandsSafety.classify(
            action: "tap",
            targetLabel: "",
            reason: "continue",
            text: nil,
            activeBundleId: "com.xunmeng.pinduoduo",
            tapY: 790,
            screenHeight: 852,
            safetyLevel: .balanced
        )
        guard case let .ask(risk, critical, _) = verdict else {
            return XCTFail("Expected approval for unlabelled shopping bottom bar tap")
        }
        XCTAssertEqual(risk, .pay)
        XCTAssertTrue(critical)
    }

    func testReadOnlyObservationsAlwaysAllowed() {
        XCTAssertEqual(
            NanoMuseIOSHandsSafety.classify(
                action: "screenshot",
                targetLabel: nil,
                reason: nil,
                text: nil,
                activeBundleId: "com.alipay.iphoneclient",
                tapY: nil,
                screenHeight: 852,
                safetyLevel: .cautious
            ),
            .allow
        )
    }

    func testOnlyCurrentDirectTurnCanMutateInUnattended() {
        let turn = UUID()
        for action in ["tap", "type", "swipe", "press_button", "launch_app"] {
            XCTAssertTrue(NanoMuseIOSHandsSafety.permitsTurn(action: action, level: .unattended, expected: turn, current: turn))
            XCTAssertFalse(NanoMuseIOSHandsSafety.permitsTurn(action: action, level: .unattended, expected: nil, current: nil))
            XCTAssertFalse(NanoMuseIOSHandsSafety.permitsTurn(action: action, level: .unattended, expected: turn, current: UUID()))
            XCTAssertFalse(NanoMuseIOSHandsSafety.permitsTurn(action: action, level: .unattended, expected: turn, current: nil))
        }
        XCTAssertTrue(NanoMuseIOSHandsSafety.permitsTurn(action: "screenshot", level: .unattended, expected: nil, current: nil))
    }

    func testWeChatExceptionRequiresNativeEvidenceAndDoesNotCoverMoneyOrDeletion() throws {
        let search: [String: Any] = [
            "type": "XCUIElementTypeSearchField", "label": "搜索", "isVisible": "1", "hasKeyboardFocus": true,
            "rect": ["x": 20, "y": 100, "width": 250, "height": 40],
        ]
        func tree(_ controls: [[String: Any]]) throws -> Data {
            try JSONSerialization.data(withJSONObject: ["value": [
                "type": "XCUIElementTypeApplication", "label": "微信", "children": controls,
            ]])
        }
        let data = try tree([search])
        let verified = NanoMuseIOSHandsSafety.verifiedWeChatControl(data, action: "tap", x: 120, y: 115)
        XCTAssertTrue(verified)
        XCTAssertFalse(NanoMuseIOSHandsSafety.verifiedWeChatControl(data, action: "tap", x: 120, y: 200))
        XCTAssertFalse(NanoMuseIOSHandsSafety.verifiedWeChatControl(data, action: "double_tap", x: 120, y: 115))
        XCTAssertTrue(NanoMuseIOSHandsSafety.verifiedWeChatControl(data, action: "type", x: nil, y: nil))
        var unfocused = search
        unfocused["hasKeyboardFocus"] = false
        let unfocusedData = try tree([unfocused])
        XCTAssertFalse(NanoMuseIOSHandsSafety.verifiedWeChatControl(unfocusedData, action: "type", x: nil, y: nil))
        var hidden = search
        hidden["isVisible"] = "0"
        let hiddenData = try tree([hidden])
        XCTAssertFalse(NanoMuseIOSHandsSafety.verifiedWeChatControl(hiddenData, action: "tap", x: 120, y: 115))
        let payment = try tree([search, ["type": "XCUIElementTypeButton", "label": "确认支付", "isVisible": true]])
        XCTAssertFalse(NanoMuseIOSHandsSafety.verifiedWeChatControl(payment, action: "tap", x: 120, y: 115))
        func verdict(_ label: String, _ evidence: Bool, bundle: String = "com.tencent.xin",
                     action: String = "tap", text: String? = nil) -> NanoMuseIOSHandsSafety.Classification {
            NanoMuseIOSHandsSafety.classify(
                action: action, targetLabel: label, reason: "search", text: text, activeBundleId: bundle,
                tapY: 115, screenHeight: 852, safetyLevel: .unattended, verifiedWeChatControl: evidence
            )
        }
        XCTAssertEqual(verdict("搜索", verified), .allow)
        XCTAssertEqual(verdict("搜索", verified, action: "type", text: "hello"), .allow)
        for result in [verdict("搜索", false), verdict("搜索", verified, bundle: "com.alipay.iphoneclient"),
                       verdict("转账", verified), verdict("支付", verified), verdict("提交订单", verified),
                       verdict("发红包", verified), verdict("删除", verified), verdict("搜索", verified, action: "type", text: "hello\n")] {
            XCTAssertEqual(result, .stop)
        }
    }

    func testHierarchyParserSummarizesVisibleNodes() throws {
        let sample: [String: Any] = [
            "value": [
                "type": "XCUIElementTypeApplication",
                "label": "Settings",
                "isVisible": "1",
                "rect": ["x": 0, "y": 0, "width": 393, "height": 852],
                "children": [
                    [
                        "type": "XCUIElementTypeButton",
                        "label": "Wi-Fi",
                        "isVisible": "1",
                        "rect": ["x": 20, "y": 100, "width": 350, "height": 44],
                    ],
                    [
                        "type": "XCUIElementTypeButton",
                        "label": "HiddenButton",
                        "isVisible": "0",
                        "rect": ["x": 0, "y": 0, "width": 100, "height": 40],
                    ],
                ],
            ]
        ]
        let data = try JSONSerialization.data(withJSONObject: sample)
        let text = NanoMuseWDAHierarchyParser.summarizeJSON(data)
        XCTAssertTrue(text.contains("[Button] \"Wi-Fi\" center=(195,122)"))
        XCTAssertFalse(text.contains("HiddenButton"))
    }
}
