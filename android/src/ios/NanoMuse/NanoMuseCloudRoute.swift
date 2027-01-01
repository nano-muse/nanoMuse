import Foundation

/// Only the instance created at sign-in uses the selected relay's fixed chat protocol.
/// A provider with the same label or server can still be someone's own configuration.
struct NanoMuseCloudRoute {
    let instanceID: String?
    let relay: String

    @MainActor static var current: Self {
        Self(instanceID: NanoMuseCloud.instanceID, relay: NanoMuseCloud.baseURL)
    }

    func restored(_ config: ProviderConfig) -> ProviderConfig {
        guard let index = config.instances.firstIndex(where: { $0.id == instanceID }) else { return config }
        let instance = restored(config.instances[index])
        guard instance != config.instances[index] else { return config }
        var result = config
        result.instances[index] = instance
        return result
    }

    func restored(_ instance: ProviderInstance) -> ProviderInstance {
        guard !instance.id.isEmpty, instance.id == instanceID else { return instance }
        // The OpenAI adapter strips a trailing /v1 before appending its own. If that
        // segment belongs to the deployment, pass the entire API path verbatim.
        let appendV1 = !relay.hasSuffix("/v1")
        let base = appendV1 ? relay : relay + "/v1"
        let sameEndpoint = instance.customBaseURL == base && instance.appendV1Suffix == appendV1
            && !instance.azureMode
        if sameEndpoint, instance.providerType == .openAI, instance.credentialType == .apiKey {
            return instance
        }
        return ProviderInstance(
            id: instance.id, label: instance.label, providerType: .openAI, credentialType: .apiKey,
            isEnabled: instance.isEnabled, createdAt: instance.createdAt,
            customBaseURL: base, appendV1Suffix: appendV1,
            imageEndpointMode: instance.imageEndpointMode,
            imageEndpointResolved: sameEndpoint ? instance.imageEndpointResolved : nil,
            customUserAgent: instance.customUserAgent
        )
    }
}
