import Foundation

/// Language changes must update the active bundle before appLanguage remounts the UI.
enum NanoMuseAppLanguage {
    static let preferenceKey = "appLanguage"

    enum WriteError: Error {
        case unsupportedLanguage
    }

    static func availableLocalizations(in bundle: Bundle = .main) -> [String] {
        bundle.localizations.filter { bundle.path(forResource: $0, ofType: "lproj") != nil }
    }

    /// Resolve supported regional aliases to the actual localization directory, without
    /// Foundation's fallback to an unrelated language for an unsupported preference.
    static func normalizedCode(_ raw: String, localizations: [String]) -> String? {
        guard raw.count <= 16 else { return nil }
        let tag = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            .replacingOccurrences(of: "_", with: "-").lowercased()
        if tag.isEmpty { return "" }
        guard tag.range(
            of: "^[a-z]{2,3}(-[a-z]{4})?(-([a-z]{2}|[0-9]{3}))?$",
            options: .regularExpression
        ) != nil else { return nil }

        func packaged(_ code: String) -> String? {
            localizations.first { $0.lowercased() == code }
        }
        if let exact = packaged(tag) { return exact }

        let parts = tag.split(separator: "-").map(String.init)
        let language = parts[0]
        let script = parts.dropFirst().first.flatMap { $0.count == 4 ? $0 : nil }
        let region = parts.dropFirst(script == nil ? 1 : 2).first
        if language == "zh" {
            let chineseScript: String
            if let script {
                guard script == "hans" || script == "hant" else { return nil }
                chineseScript = script
            } else {
                chineseScript = ["tw", "hk", "mo"].contains(region ?? "") ? "hant" : "hans"
            }
            return packaged("zh-" + chineseScript)
        }
        // Other bundled languages have no script variants. Accept their regional forms,
        // but do not silently substitute a different writing system.
        guard script == nil else { return nil }
        return packaged(language)
    }

    /// Older config writes could save an alias which has no matching .lproj directory.
    /// Repair recognized aliases on launch, while leaving unknown saved values untouched.
    @MainActor
    static func restore(
        defaults: UserDefaults,
        localizations: [String],
        setLanguage: (String?) -> Void
    ) {
        let saved = defaults.string(forKey: preferenceKey) ?? ""
        guard let code = normalizedCode(saved, localizations: localizations) else {
            setLanguage(nil)
            return
        }
        setLanguage(code.isEmpty ? nil : code)
        if code != saved {
            defaults.set(code, forKey: preferenceKey)
        }
    }

    @MainActor
    static func write(
        _ raw: String,
        defaults: UserDefaults,
        localizations: [String],
        prepareForRemount: () -> Void,
        setLanguage: (String?) -> Void
    ) throws {
        guard let code = normalizedCode(raw, localizations: localizations) else {
            throw WriteError.unsupportedLanguage
        }
        if (defaults.string(forKey: preferenceKey) ?? "") != code {
            prepareForRemount()
        }
        // Also reconcile the bundle when the saved code is unchanged: older config writes
        // persisted the preference without updating AppLocalized's bundle in this process.
        setLanguage(code.isEmpty ? nil : code)
        defaults.set(code, forKey: preferenceKey)
    }
}
