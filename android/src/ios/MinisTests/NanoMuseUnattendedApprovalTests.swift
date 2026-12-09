import Foundation
import XCTest
@testable import Minis

final class NanoMuseUnattendedApprovalTests: XCTestCase {
    func testUpgradeKeepsPreviousChoiceUntilThePersonEnablesNewActions() throws {
        let suite = "nanoMuse-unattended-tests-\(UUID().uuidString)"
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }

        XCTAssertEqual(NanoMuseSafetyLevel.choice(in: defaults), .balanced)
        defaults.set("cautious", forKey: NanoMuseSafetyLevel.legacyKey)
        XCTAssertEqual(NanoMuseSafetyLevel.choice(in: defaults), .cautious)
        defaults.set("unattended", forKey: NanoMuseSafetyLevel.legacyKey)
        XCTAssertEqual(NanoMuseSafetyLevel.choice(in: defaults), .unattended)
        XCTAssertFalse(NanoMuseSafetyLevel.allowsNewLocalActions(in: defaults))

        defaults.set("unattended", forKey: NanoMuseSafetyLevel.key)
        XCTAssertTrue(NanoMuseSafetyLevel.allowsNewLocalActions(in: defaults))
        defaults.set("balanced", forKey: NanoMuseSafetyLevel.key)
        XCTAssertEqual(NanoMuseSafetyLevel.choice(in: defaults), .balanced)
        XCTAssertFalse(NanoMuseSafetyLevel.allowsNewLocalActions(in: defaults))
    }

    func testNewLocalBrowserActionsContinueWithoutAStoredGrant() {
        let level = NanoMuseSafetyLevel.unattended
        XCTAssertFalse(level.stopsBrowserAction(.navigate, allowsNewLocalActions: false))
        for action in [BrowserAction.click, .type] {
            XCTAssertTrue(level.stopsBrowserAction(action, allowsNewLocalActions: false))
            XCTAssertFalse(level.stopsBrowserAction(action, allowsNewLocalActions: true))
        }
        for action in [BrowserAction.executeJS, .getCookies, .setCookies] {
            XCTAssertTrue(level.stopsBrowserAction(action, allowsNewLocalActions: true))
            XCTAssertFalse(NanoMuseSafetyLevel.balanced.stopsBrowserAction(action, allowsNewLocalActions: false))
        }
    }

    func testUnattendedSettingsAreLimitedToNormalInterfacePreferences() {
        func item(_ path: String, risk: ConfigRisk = .normal) -> PendingConfigChangeItem {
            PendingConfigChangeItem(id: UUID().uuidString, displayName: "", path: path,
                                    oldDisplay: "", newDisplay: "", verb: "set", risk: risk)
        }
        XCTAssertTrue(NanoMuseSafetyLevel.canApplyUnattendedConfig(item("appearance.theme")))
        XCTAssertTrue(NanoMuseSafetyLevel.canApplyUnattendedConfig(item("chat.inputFontSize")))
        XCTAssertFalse(NanoMuseSafetyLevel.canApplyUnattendedConfig(item("chat.sensitive", risk: .sensitive)))
        XCTAssertFalse(NanoMuseSafetyLevel.canApplyUnattendedConfig(item("providers.add")))
        XCTAssertFalse(NanoMuseSafetyLevel.canApplyUnattendedConfig(item("sync.memory")))
        XCTAssertFalse(NanoMuseSafetyLevel.canApplyUnattendedConfig(item("logs.enabled")))
        XCTAssertFalse(NanoMuseSafetyLevel.canApplyUnattendedConfig(item("permissions.minisConfig", risk: .destructive)))
    }
}
