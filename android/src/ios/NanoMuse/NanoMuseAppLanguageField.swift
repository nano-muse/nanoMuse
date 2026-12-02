import Foundation

/// The approved minis-config path uses the same bundle switch as the Settings picker.
struct NanoMuseAppLanguageField: ConfigField {
    let path = "appearance.language"
    let displayName = "App language"
    let description = "Supported language code (zh-Hans, en, ja, etc.) or empty for system. "
        + "Regional aliases such as zh-CN and en-US are normalized."
    let valueSchema: ConfigValueSchema = .string(maxLength: 16)
    let access: ConfigAccess = .readwrite
    let risk: ConfigRisk = .normal
    let revertable = true
    var defaults: UserDefaults = .standard

    @MainActor
    func read() throws -> ConfigValue {
        .string(defaults.string(forKey: NanoMuseAppLanguage.preferenceKey) ?? "")
    }

    @MainActor
    func write(_ value: ConfigValue) throws {
        try valueSchema.validate(value)
        guard case .string(let raw) = value else {
            throw ConfigError.typeMismatch(expected: "string")
        }
        do {
            try NanoMuseAppLanguage.write(
                raw,
                defaults: defaults,
                localizations: NanoMuseAppLanguage.availableLocalizations(),
                prepareForRemount: { ViewModelCache.shared.suspendAllForTreeRemount() },
                setLanguage: Bundle.setLanguage
            )
        } catch NanoMuseAppLanguage.WriteError.unsupportedLanguage {
            throw ConfigError.invalidValue("Unsupported app language")
        }
    }
}
