import XCTest
@testable import Minis

@MainActor
final class NanoMuseAppLanguageTests: XCTestCase {
    func testConfigWriterUpdatesTheActiveBundleAndCanReturnToSystem() throws {
        let suite = "NanoMuseAppLanguageTests-" + UUID().uuidString
        let defaults = try XCTUnwrap(UserDefaults(suiteName: suite))
        let oldBundle = Bundle.main.languageBundle
        let oldAppleLanguages = UserDefaults.standard.object(forKey: "AppleLanguages")
        defer {
            Bundle.main.languageBundle = oldBundle
            UserDefaults.standard.set(oldAppleLanguages, forKey: "AppleLanguages")
            defaults.removePersistentDomain(forName: suite)
        }
        let field = NanoMuseAppLanguageField(defaults: defaults)
        Bundle.setLanguage("en")
        defaults.set("en", forKey: "appLanguage")

        try field.write(.string("zh-CN"))
        XCTAssertEqual(try field.read(), .string("zh-Hans"))
        XCTAssertEqual(Bundle.main.languageBundle?.bundlePath,
                       Bundle.main.path(forResource: "zh-Hans", ofType: "lproj"))
        XCTAssertEqual(UserDefaults.standard.stringArray(forKey: "AppleLanguages"), ["zh-Hans"])
        XCTAssertEqual(AppBundle.current.bundlePath, Bundle.main.languageBundle?.bundlePath)
        XCTAssertEqual(AppLocalized("Settings"), "设置")

        // Invalid values must leave both the persisted selection and live bundle alone.
        for value in [ConfigValue.string("xx"), .bool(true), .string("en-US/private")] {
            XCTAssertThrowsError(try field.write(value))
            XCTAssertEqual(try field.read(), .string("zh-Hans"))
            XCTAssertEqual(Bundle.main.languageBundle?.bundlePath,
                           Bundle.main.path(forResource: "zh-Hans", ofType: "lproj"))
        }

        try field.write(.string("en"))
        XCTAssertEqual(try field.read(), .string("en"))
        XCTAssertEqual(AppLocalized("Settings"), "Settings")

        try field.write(.string(""))
        XCTAssertEqual(try field.read(), .string(""))
        XCTAssertNil(Bundle.main.languageBundle)
        XCTAssertNil(UserDefaults.standard.object(forKey: "AppleLanguages"))
        XCTAssertEqual(AppBundle.current.bundlePath, Bundle.main.bundlePath)
    }
}
