import XCTest
@testable import Minis

final class NanoMuseElevenLabsVoicesTests: XCTestCase {
    private let base = "https://api.elevenlabs.io"

    func testAccountVoicesAndPagination() async throws {
        let endpoint = try XCTUnwrap(NanoMuseElevenLabsVoices.endpoint(base))
        XCTAssertEqual(NanoMuseElevenLabsVoices.endpoint(base + "/v1/"), endpoint)
        XCTAssertNil(NanoMuseElevenLabsVoices.endpoint("https://api.elevenlabs.io.example"))
        var pages = 0
        let voices = try await NanoMuseElevenLabsVoices.list(endpoint) { url in
            XCTAssertEqual(url.path, "/v2/voices")
            XCTAssertTrue(url.absoluteString.contains("voice_type=non-default"))
            XCTAssertTrue(url.absoluteString.contains("include_custom_rates=false"))
            pages += 1
            if pages == 1 {
                return Data("""
                {"voices":[{"voice_id":"EXAVITQu4vr4xnSDxMaL","name":"Sarah"},
                  {"voice_id":"old","name":"Default","category":"premade"},
                  {"voice_id":"spoken","name":"My narrator"}],"has_more":true,"next_page_token":"A+B/="}
                """.utf8)
            }
            XCTAssertTrue(url.absoluteString.contains("next_page_token=A%2BB"))
            return Data("""
            {"voices":[{"voice_id":"spoken","name":"My narrator"},
              {"voice_id":"second","name":"Other narrator"}],"has_more":false}
            """.utf8)
        }
        XCTAssertEqual(pages, 2)
        XCTAssertEqual(voices.map(\.id), ["spoken", "second"])
        XCTAssertEqual(voices.first?.displayName, "My narrator")
        XCTAssertTrue(voices.allSatisfy { $0.modalityOverride == [.textInput, .audioOutput] })
    }

    func testIncompleteRefreshDoesNotPublishAnIntermediateList() async throws {
        let endpoint = try XCTUnwrap(NanoMuseElevenLabsVoices.endpoint(base))
        do {
            _ = try await NanoMuseElevenLabsVoices.list(endpoint) { _ in
                Data(#"{"voices":[{"voice_id":"one","name":"One"}],"has_more":true,"next_page_token":"same"}"#.utf8)
            }
            XCTFail("A repeated cursor must abort the refresh.")
        } catch let error as URLError {
            XCTAssertEqual(error.code, .cannotParseResponse)
        }
    }

    @MainActor
    func testOnlySeedsRetireAndSynthesisNeedsAnExplicitVoice() throws {
        XCTAssertEqual(VoiceProviderTemplate.template(forBaseURL: base)?.mockModels.count, 0)
        let manual = NanoMuseElevenLabsVoices.voice(id: "custom", name: "")
        XCTAssertTrue(VoiceDirection.output.isVoiceModel(manual))
        XCTAssertEqual(manual.displayName, "custom")
        let provider = ElevenLabsVoiceProvider(providerId: "voice", baseURL: base)
        for id in ["21m00Tcm4TlvDq8ikWAM", "pNInz6obpgDQGcFmaJgB", "EXAVITQu4vr4xnSDxMaL", "ErXwobaYiN019PkySvjV"] {
            let model = LLMModel(id: id, displayName: "Old", provider: "elevenlabs", modalityOverride: .audioOutput)
            var entry = ModelEntry(providerInstanceId: "voice", model: model)
            XCTAssertTrue(NanoMuseElevenLabsVoices.retiredSeed(entry))
            entry.isCustom = true
            XCTAssertFalse(NanoMuseElevenLabsVoices.retiredSeed(entry))
        }
        let request = VoiceOutputRequest(input: "Read this.", model: "custom", voice: "other")
        XCTAssertEqual(try provider.buildVoiceOutputRequest(request).url?.path, "/v1/text-to-speech/custom")
        let other = VoiceOutputRequest(input: "Read this.", voice: "other")
        XCTAssertEqual(try provider.buildVoiceOutputRequest(other).url?.path, "/v1/text-to-speech/other")
        XCTAssertThrowsError(try provider.buildVoiceOutputRequest(VoiceOutputRequest(input: "No selection")))
    }
}
