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

    func testPaymentAndOrderAlwaysRequireApprovalEvenInUnattended() {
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
        guard case let .ask(risk, critical, _) = verdict else {
            return XCTFail("Expected critical approval for order tap, got \(verdict)")
        }
        XCTAssertEqual(risk, .pay)
        XCTAssertTrue(critical)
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
