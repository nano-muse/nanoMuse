import Foundation
import UserNotifications
import XCTest
@testable import Minis

final class NanoMuseProactiveDefaultsTests: XCTestCase {
    private func withDefaults<T>(_ body: (UserDefaults) throws -> T) rethrows -> T {
        let suite = "nanomuse-proactive-defaults-" + UUID().uuidString
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        return try body(defaults)
    }

    func testUnsetPreparationAndDeadlineRemindersAreEnabledWithoutWritingAChoice() {
        withDefaults { defaults in
            XCTAssertTrue(NanoMuseFeedChatIndex.preparationEnabled(in: defaults))
            XCTAssertTrue(NanoMuseFeedChatIndex.allowsChatCheckIn(in: defaults))
            XCTAssertTrue(NanoMuseGoalDeadline.notificationsEnabled(in: defaults))
            XCTAssertNil(defaults.object(forKey: NanoMuseFeedChatIndex.setting))
            XCTAssertNil(defaults.object(forKey: NanoMuseGoalDeadline.notifyPreference))
            XCTAssertNil(defaults.object(forKey: NanoMuseCalendarWatch.selection))
        }
    }

    func testExplicitFalseAndTrueSurviveReloadAndAccountPreferenceRestore() throws {
        try withDefaults { defaults in
            let keys = [NanoMuseFeedChatIndex.setting, NanoMuseGoalDeadline.notifyPreference]
            for value in [false, true] {
                for key in keys {
                    XCTAssertTrue(NanoMuseAccountData.isAccountPref(key))
                    defaults.set(value, forKey: key)
                }
                let saved = defaults.dictionaryRepresentation().filter { NanoMuseAccountData.isAccountPref($0.key) }
                let data = try PropertyListSerialization.data(fromPropertyList: saved, format: .binary, options: 0)
                // A different account has no choice. Reading its defaults must not change the saved account.
                for key in keys { defaults.removeObject(forKey: key) }
                XCTAssertTrue(NanoMuseFeedChatIndex.preparationEnabled(in: defaults))
                XCTAssertTrue(NanoMuseGoalDeadline.notificationsEnabled(in: defaults))
                let restored = try XCTUnwrap(PropertyListSerialization.propertyList(from: data, options: [], format: nil) as? [String: Any])
                for (key, choice) in restored where NanoMuseAccountData.isAccountPref(key) {
                    defaults.set(choice, forKey: key)
                }
                XCTAssertEqual(NanoMuseFeedChatIndex.preparationEnabled(in: defaults), value)
                XCTAssertEqual(NanoMuseFeedChatIndex.allowsChatCheckIn(in: defaults), value)
                XCTAssertEqual(NanoMuseGoalDeadline.notificationsEnabled(in: defaults), value)
            }
            defaults.set(false, forKey: NanoMuseChatOutreach.preference)
            XCTAssertTrue(NanoMuseFeedChatIndex.preparationEnabled(in: defaults))
            XCTAssertFalse(NanoMuseFeedChatIndex.allowsChatCheckIn(in: defaults))
        }
    }

    func testNotificationDefaultDoesNotGrantSystemPermissionOrOverrideOptOuts() {
        withDefaults { defaults in
            for status in [UNAuthorizationStatus.notDetermined, .denied] {
                XCTAssertFalse(NanoMuseDeadlineNotifications.permitsNotification(authorization: status, in: defaults))
            }
            for status in [UNAuthorizationStatus.authorized, .provisional, .ephemeral] {
                XCTAssertTrue(NanoMuseDeadlineNotifications.permitsNotification(authorization: status, in: defaults))
                for key in [NanoMuseGoalDeadline.notifyPreference, NanoMuseGoalDeadline.preference, "nanomuse.shell.enabled"] {
                    defaults.set(false, forKey: key)
                    XCTAssertFalse(NanoMuseDeadlineNotifications.permitsNotification(authorization: status, in: defaults), key)
                    defaults.removeObject(forKey: key)
                }
            }
        }
    }

    func testDefaultPreparationDoesNotPromoteOldCheckInEvidence() throws {
        let now = Date()
        let oldCheckIn = NanoMuseFeedChatContext.Reference(session: "main", message: "check-in-only", at: now, mainOnly: true)
        let selectedPreparation = NanoMuseFeedChatContext.Reference(session: "side", message: "already-selected", at: now)
        let newComposer = NanoMuseFeedChatContext.Reference(session: "side", message: "new-send", at: now)
        // The same JSON is used by the account index before and after an upgrade or restore.
        let data = try JSONEncoder().encode([oldCheckIn, selectedPreparation])
        var restored = try JSONDecoder().decode([NanoMuseFeedChatContext.Reference].self, from: data)
        XCTAssertEqual(NanoMuseFeedChatContext.forPreparation(restored), [selectedPreparation])
        restored.append(newComposer)
        XCTAssertEqual(NanoMuseFeedChatContext.forPreparation(restored), [selectedPreparation, newComposer])
        XCTAssertEqual(restored.filter { $0.session == "main" }, [oldCheckIn], "Existing chat check-ins keep their own evidence.")
    }

    @MainActor
    func testTurningOffDefaultPreparationClearsEvidenceAndRejectsAnInFlightSend() throws {
        let defaults = UserDefaults.standard
        let index = "nanomuse.feed.chat.references"
        let keys = [NanoMuseFeedChatIndex.setting, NanoMuseChatOutreach.preference, index]
        let saved = defaults.dictionaryRepresentation().filter { keys.contains($0.key) }
        defer {
            for key in keys { defaults.removeObject(forKey: key) }
            for (key, value) in saved { defaults.set(value, forKey: key) }
            NanoMuseFeedChatIndex.invalidate()
        }
        for key in keys { defaults.removeObject(forKey: key) }
        XCTAssertTrue(NanoMuseFeedChatIndex.enabled)
        XCTAssertNil(NanoMuseFeedChatIndex.ticket(session: nil, memory: false))
        let pendingSend = try XCTUnwrap(NanoMuseFeedChatIndex.ticket(session: nil, memory: true))
        let reference = NanoMuseFeedChatContext.Reference(session: "main", message: "earlier-send", at: Date())
        defaults.set(try JSONEncoder().encode([reference]), forKey: index)

        NanoMuseFeedChatIndex.setEnabled(false)
        XCTAssertFalse(NanoMuseFeedChatIndex.enabled)
        XCTAssertFalse(NanoMuseFeedChatIndex.allowsChatCheckIn())
        XCTAssertNil(defaults.object(forKey: index))
        XCTAssertNil(NanoMuseFeedChatIndex.ticket(session: nil, memory: true))

        NanoMuseFeedChatIndex.setEnabled(true)
        let newSend = try XCTUnwrap(NanoMuseFeedChatIndex.ticket(session: nil, memory: true))
        XCTAssertNotEqual(pendingSend.generation, newSend.generation)
        NanoMuseFeedChatIndex.record(pendingSend, session: "main", message: "late-send")
        XCTAssertNil(defaults.object(forKey: index))

        // Account changes invalidate the same ticket before any new account can record it.
        NanoMuseFeedChatIndex.invalidate()
        NanoMuseFeedChatIndex.record(newSend, session: "main", message: "previous-account-send")
        XCTAssertNil(defaults.object(forKey: index))
    }
}
