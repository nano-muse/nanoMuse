//
//  NanoMuseGeminiSignIn.swift
//  nanoMuse
//
//  Secret-free gate and credential resolver for Google Gemini OAuth on iOS.
//  Google ended consumer Gemini CLI OAuth on June 18, 2026; personal accounts
//  should use a Google AI Studio API key instead. Builds supplying their own
//  Info.plist keys (`GeminiOAuthClientID` / `GeminiOAuthClientSecret`) or users
//  configuring a BYO Google Cloud OAuth Desktop client unlock OAuth sign-in for
//  GCP / Gemini Code Assist Enterprise. Public builds ship empty values (zero
//  secrets in repo) and hide the OAuth tab so users never see a dead button.
//

import Foundation

enum NanoMuseGeminiSignIn {
    private static let keychainInstance = "__nanomuse_gemini_oauth_client__"
    private static let accountClientID = "gemini-oauth-client-id"
    private static let accountClientSecret = "gemini-oauth-client-secret"

    static let missingMessage =
        "Gemini OAuth requires Google Cloud OAuth Desktop client credentials (Google ended consumer Gemini CLI OAuth on June 18, 2026). Add Google Gemini with an AI Studio API key instead."

    static var clientID: String {
        if let saved = ProviderKeychainHelper.loadOAuthString(instanceId: keychainInstance, account: accountClientID)?
            .trimmingCharacters(in: .whitespacesAndNewlines),
           !saved.isEmpty {
            return saved
        }
        return (Bundle.main.infoDictionary?["GeminiOAuthClientID"] as? String)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    }

    static var clientSecret: String {
        if let saved = ProviderKeychainHelper.loadOAuthString(instanceId: keychainInstance, account: accountClientSecret)?
            .trimmingCharacters(in: .whitespacesAndNewlines),
           !saved.isEmpty {
            return saved
        }
        return (Bundle.main.infoDictionary?["GeminiOAuthClientSecret"] as? String)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    }

    static var isAvailable: Bool {
        isConfigured(clientID: clientID, clientSecret: clientSecret)
    }

    static func configure(clientID: String, clientSecret: String) {
        ProviderKeychainHelper.saveOAuthString(
            clientID.trimmingCharacters(in: .whitespacesAndNewlines),
            instanceId: keychainInstance,
            account: accountClientID
        )
        ProviderKeychainHelper.saveOAuthString(
            clientSecret.trimmingCharacters(in: .whitespacesAndNewlines),
            instanceId: keychainInstance,
            account: accountClientSecret
        )
    }

    static func clear() {
        ProviderKeychainHelper.deleteOAuthString(instanceId: keychainInstance, account: accountClientID)
        ProviderKeychainHelper.deleteOAuthString(instanceId: keychainInstance, account: accountClientSecret)
    }

    static func isConfigured(clientID: String, clientSecret: String) -> Bool {
        let id = clientID.trimmingCharacters(in: .whitespacesAndNewlines)
        let secret = clientSecret.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !id.isEmpty, !secret.isEmpty else { return false }
        if secret.lowercased().contains("xxxx") { return false }
        return true
    }
}
