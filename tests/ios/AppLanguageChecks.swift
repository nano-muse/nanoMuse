import Foundation

@main
private enum AppLanguageChecks {
    @MainActor
    static func main() throws {
        let languages = ["en", "zh-Hans", "zh-Hant", "ja", "ko", "es", "fr", "de", "ru"]
        for code in [""] + languages {
            precondition(NanoMuseAppLanguage.normalizedCode(code, localizations: languages) == code)
        }
        let aliases = [
            "zh-CN": "zh-Hans", "zh_SG": "zh-Hans", "zh": "zh-Hans",
            "zh-TW": "zh-Hant", "zh-HK": "zh-Hant", "zh-MO": "zh-Hant",
            "ZH-hAnS": "zh-Hans", "zh-Hant-CN": "zh-Hant", "zh-Hans-TW": "zh-Hans",
            " en_US ": "en", "ja-JP": "ja", "fr-CA": "fr", "es-419": "es", " \n": "",
        ]
        for (alias, code) in aliases {
            precondition(NanoMuseAppLanguage.normalizedCode(alias, localizations: languages) == code)
        }

        let suite = "NanoMuseAppLanguageChecks-" + UUID().uuidString
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set("en", forKey: NanoMuseAppLanguage.preferenceKey)
        var activeLanguage: String? = "en"
        var prepared = false
        try NanoMuseAppLanguage.write(
            "zh-CN", defaults: defaults, localizations: languages,
            prepareForRemount: { prepared = true },
            setLanguage: {
                precondition(prepared, "Pin running views before changing their language")
                precondition(defaults.string(forKey: "appLanguage") == "en",
                             "Update the bundle before the preference remounts the view")
                activeLanguage = $0
            }
        )
        precondition(activeLanguage == "zh-Hans")
        precondition(defaults.string(forKey: "appLanguage") == "zh-Hans")

        // A repeated write repairs the old defaults-only mismatch without another remount.
        activeLanguage = "en"
        try NanoMuseAppLanguage.write(
            "zh-Hans", defaults: defaults, localizations: languages,
            prepareForRemount: { preconditionFailure("The stored selection did not change") },
            setLanguage: { activeLanguage = $0 }
        )
        precondition(activeLanguage == "zh-Hans")

        for invalid in ["xx", "pt-BR", "Base", "system", "en-Cyrl", "zh-Latn", "en--US",
                        "../en", "en-US/private", String(repeating: "a", count: 17)] {
            do {
                try NanoMuseAppLanguage.write(
                    invalid, defaults: defaults, localizations: languages,
                    prepareForRemount: { preconditionFailure("Invalid language remounted views") },
                    setLanguage: { _ in preconditionFailure("Invalid language changed the bundle") }
                )
                preconditionFailure("Unsupported language was accepted: \(invalid)")
            } catch NanoMuseAppLanguage.WriteError.unsupportedLanguage {
                precondition(defaults.string(forKey: "appLanguage") == "zh-Hans")
                precondition(activeLanguage == "zh-Hans")
            }
        }
        precondition(NanoMuseAppLanguage.normalizedCode("zh-TW", localizations: ["en"]) == nil)

        try NanoMuseAppLanguage.write(
            "", defaults: defaults, localizations: languages,
            prepareForRemount: {}, setLanguage: { activeLanguage = $0 }
        )
        precondition(activeLanguage == nil, "System must clear the explicit bundle override")
        precondition(defaults.string(forKey: "appLanguage") == "")

        for (saved, expected) in [("zh-CN", "zh-Hans"), ("zh-TW", "zh-Hant"),
                                  ("en", "en"), ("", ""), ("unknown", "unknown")] {
            defaults.set(saved, forKey: "appLanguage")
            NanoMuseAppLanguage.restore(
                defaults: defaults, localizations: languages,
                setLanguage: { activeLanguage = $0 }
            )
            precondition(defaults.string(forKey: "appLanguage") == expected)
            let bundleCode = expected.isEmpty || expected == "unknown" ? nil : expected
            precondition(activeLanguage == bundleCode)
        }
        print("App language checks passed")
    }
}
