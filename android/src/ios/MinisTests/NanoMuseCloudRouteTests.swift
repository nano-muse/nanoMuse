import XCTest
@testable import Minis

final class NanoMuseCloudRouteTests: XCTestCase {
    func testRestoresOnlySignedInInstanceAndKeepsModelSelections() {
        let relay = "https://relay.example.org"
        let own = ProviderInstance(
            label: "nanoMuse Cloud", providerType: .openAIResponses, credentialType: .apiKey,
            customBaseURL: relay, appendV1Suffix: false, azureMode: true
        )
        let old = ProviderInstance(
            label: "My account", providerType: .openAIResponses, credentialType: .apiKey,
            isEnabled: false, customBaseURL: "https://old.example.org", appendV1Suffix: false,
            imageEndpointMode: .imagesGenerations, imageEndpointResolved: .chatCompletions,
            customUserAgent: "Custom", azureMode: true
        )
        let entry = ModelEntry(providerInstanceId: old.id, model: .gpt4oMini)
        let group = ModelGroup(name: "My models", memberEntryIds: [entry.id])
        var config = ProviderConfig.empty
        config.instances = [own, old]
        config.modelEntries = [entry]
        config.modelGroups = [group]
        config.defaultPrimaryGroupId = group.id

        XCTAssertEqual(NanoMuseCloudRoute(instanceID: nil, relay: relay).restored(config), config)
        let route = NanoMuseCloudRoute(instanceID: old.id, relay: relay)
        let repaired = route.restored(config)
        let expected = ProviderInstance(
            id: old.id, label: old.label, providerType: .openAI, credentialType: .apiKey,
            isEnabled: false, createdAt: old.createdAt, customBaseURL: relay, appendV1Suffix: true,
            imageEndpointMode: .imagesGenerations, customUserAgent: "Custom"
        )
        config.instances = [own, expected]
        XCTAssertEqual(repaired, config)
        XCTAssertEqual(route.restored(repaired), repaired)
    }

    func testChatAndModelPathsIncludeTheWholeRelayRoot() {
        for relay in ["https://relay.example.org", "https://relay.example.org/app", "https://relay.example.org/app/v1"] {
            let old = ProviderInstance(
                label: "Account", providerType: .openAI, credentialType: .apiKey,
                customBaseURL: relay, appendV1Suffix: false, imageEndpointResolved: .imagesGenerations
            )
            let instance = NanoMuseCloudRoute(instanceID: old.id, relay: relay).restored(old)
            let base = instance.resolvedBaseURL(default: "")
            let version = base.appendV1 ? "/v1" : ""
            XCTAssertEqual(URLBuilding.join(base.url, version, "/models"), relay + "/v1/models")
            XCTAssertEqual(URLBuilding.join(base.url, version, "/chat/completions"), relay + "/v1/chat/completions")
            XCTAssertNil(instance.imageEndpointResolved)
        }
    }

    func testSameServerKeepsProbedImageEndpointWhenOnlyChatFormatWasWrong() {
        let relay = "https://relay.example.org"
        let old = ProviderInstance(
            label: "Account", providerType: .openAIResponses, credentialType: .apiKey,
            customBaseURL: relay, imageEndpointResolved: .imagesGenerations
        )
        let instance = NanoMuseCloudRoute(instanceID: old.id, relay: relay).restored(old)
        XCTAssertEqual(instance.providerType, .openAI)
        XCTAssertEqual(instance.imageEndpointResolved, .imagesGenerations)
    }
}
