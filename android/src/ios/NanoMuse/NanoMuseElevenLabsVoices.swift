import Foundation

/// Account voices for the ElevenLabs template. Do not offer the public library as defaults.
enum NanoMuseElevenLabsVoices {
    private static let hosts = [
        "api.elevenlabs.io", "api.us.elevenlabs.io", "api.eu.residency.elevenlabs.io",
        "api.in.residency.elevenlabs.io", "api.sg.residency.elevenlabs.io",
    ]
    private static let retired: Set<String> = [
        "21m00Tcm4TlvDq8ikWAM", "pNInz6obpgDQGcFmaJgB", "EXAVITQu4vr4xnSDxMaL", "ErXwobaYiN019PkySvjV",
    ]

    static func retiredSeed(_ entry: ModelEntry) -> Bool {
        !entry.isCustom && entry.baseModel.provider == "elevenlabs" && retired.contains(entry.baseModel.id)
    }

    static func voice(id: String, name: String) -> LLMModel {
        LLMModel(id: id, displayName: name.isEmpty ? id : name, provider: "elevenlabs",
                 modalityOverride: [.textInput, .audioOutput])
    }

    static func endpoint(_ baseURL: String?) -> URL? {
        guard var base = baseURL?.trimmingCharacters(in: .whitespacesAndNewlines) else { return nil }
        while base.hasSuffix("/") { base.removeLast() }
        if base.hasSuffix("/v1") { base.removeLast(3) }
        base = base.lowercased()
        guard hosts.contains(where: { base == "https://\($0)" }) else { return nil }
        return URL(string: "\(base)/v2/voices?voice_type=non-default&include_custom_rates=false&include_total_count=false&page_size=100")
    }

    private final class NoRedirects: NSObject, URLSessionTaskDelegate, Sendable {
        func urlSession(_ session: URLSession, task: URLSessionTask,
                        willPerformHTTPRedirection response: HTTPURLResponse,
                        newRequest request: URLRequest) async -> URLRequest? {
            nil
        }
    }

    static func fetch(_ endpoint: URL, apiKey: String) async throws -> [LLMModel] {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 15
        config.urlCache = nil
        let session = URLSession(configuration: config, delegate: NoRedirects(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        return try await list(endpoint) { url in
            var request = URLRequest(url: url)
            request.setValue(apiKey, forHTTPHeaderField: "xi-api-key")
            let (data, response) = try await session.data(for: request)
            guard let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else {
                throw URLError(.badServerResponse)
            }
            return data
        }
    }

    private struct Page: Decodable {
        struct Voice: Decodable {
            let voice_id: String
            let name: String?
            let category: String?
        }
        let voices: [Voice]
        let has_more: Bool
        let next_page_token: String?
    }

    /// Fetch every page before replacing a saved list. Keep the old one if a page is missing.
    static func list(_ endpoint: URL, read: (URL) async throws -> Data) async throws -> [LLMModel] {
        var result: [LLMModel] = []
        var ids = Set<String>()
        var tokens = Set<String>()
        var url = endpoint
        while true {
            let data = try await read(url)
            let page = try JSONDecoder().decode(Page.self, from: data)
            for voice in page.voices {
                let id = voice.voice_id.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !id.isEmpty, !retired.contains(id), voice.category != "premade",
                      ids.insert(id).inserted else { continue }
                let name = voice.name?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                result.append(Self.voice(id: id, name: name))
            }
            if !page.has_more { return result }
            guard let token = page.next_page_token, !token.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                  tokens.insert(token).inserted, tokens.count < 50,
                  var parts = URLComponents(url: endpoint, resolvingAgainstBaseURL: false) else {
                throw URLError(.cannotParseResponse)
            }
            parts.queryItems = (parts.queryItems ?? []) + [URLQueryItem(name: "next_page_token", value: token)]
            parts.percentEncodedQuery = parts.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%2B")
            guard let next = parts.url else { throw URLError(.badURL) }
            url = next
        }
    }
}
