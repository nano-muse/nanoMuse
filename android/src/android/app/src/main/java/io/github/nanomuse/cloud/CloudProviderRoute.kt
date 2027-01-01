package io.github.nanomuse.cloud

import com.openminis.app.data.model.ProviderConfig
import com.openminis.app.data.model.ProviderCredential
import com.openminis.app.data.model.ProviderInstance
import com.openminis.app.data.model.ProviderType

/** Only the account's provider follows the relay selected at sign-in. Names and hosts can be shared. */
internal class CloudProviderRoute(val instanceId: String, base: String) {
    // The relay root serves /healthz. If its deployment prefix ends in /v1, effectiveBaseURL
    // would mistake that prefix for the API version and skip the API's own /v1.
    private val providerBase = if (base.endsWith("/v1")) "$base/v1" else base

    fun restore(instance: ProviderInstance): ProviderInstance {
        if (instance.id != instanceId) return instance
        if (instance.providerType == ProviderType.openAI &&
            instance.credentialType == ProviderCredential.apiKey &&
            instance.customBaseURL == providerBase && instance.appendV1Suffix &&
            !instance.useResponsesAPI && !instance.azureMode
        ) return instance
        val restored = instance.copy(
            providerType = ProviderType.openAI,
            credentialType = ProviderCredential.apiKey,
            customBaseURL = providerBase,
            appendV1Suffix = true,
            useResponsesAPI = false,
            azureMode = false,
        )
        if (restored.effectiveBaseURL != instance.effectiveBaseURL) {
            restored.imageEndpointResolved = null
        }
        return restored
    }

    fun restore(config: ProviderConfig): ProviderConfig {
        val index = config.instances.indexOfFirst { it.id == instanceId }
        if (index < 0) return config
        val current = config.instances[index]
        val restored = restore(current)
        if (current === restored) return config
        return config.copy(instances = config.instances.toMutableList().also { it[index] = restored })
    }
}
