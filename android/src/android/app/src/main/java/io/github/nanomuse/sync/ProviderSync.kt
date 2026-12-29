package io.github.nanomuse.sync

import android.content.Context
import android.content.SharedPreferences
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.ProcessLifecycleOwner
import com.openminis.app.MinisApp
import com.openminis.app.data.model.LLMModel
import com.openminis.app.data.model.ModelEntry
import com.openminis.app.data.model.ProviderCredential
import com.openminis.app.data.model.ProviderInstance
import com.openminis.app.data.model.ProviderType
import com.openminis.app.data.repository.ProviderRepository
import com.openminis.app.logging.AppLogger
import io.github.nanomuse.cloud.NanoMuseCloud
import io.github.nanomuse.cloud.ProviderCatalogue
import io.github.nanomuse.hub.Hub
import io.github.nanomuse.speech.ElevenLabsVoices
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.net.URI
import java.security.MessageDigest
import java.util.Locale
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit

/**
 * Multi-device sync for own-key API providers via nanoMuse Cloud `/v1/me/providers`
 * and Hub `{"type": "providers"}` frames.
 *
 * Security & scope:
 * - API keys live locally ONLY in [ProviderRepository]'s encryptedPrefs and remotely ONLY inside
 *   AES-256-GCM ciphertext on nanoMuse Cloud; this sync preference file stores only non-secret
 *   revisions, fingerprints, and instance<->syncId links.
 * - Excludes nanoMuse Cloud itself, OAuth/device-code providers, and local loopback URLs
 *   (`localhost`, `127.0.0.0/8`, `::1`, `0.0.0.0`, `*.localhost`).
 * - Degrades quietly (`unsupported = true`) on older relays returning 404/405.
 */
object ProviderSync {
    private const val TAG = "ProviderSync"
    private const val PREFS = "nanomuse_provider_sync"
    private const val KEY_SINCE_REV = "since_rev"
    private const val KEY_ENABLED = "enabled"
    private const val KEY_COUNT = "count"
    private const val PUSH_DELAY_MS = 800L
    private const val MAX_MODELS = 200
    private val SAFE_SLUG_RE = Regex("^[a-z0-9][a-z0-9._:-]{1,63}$")

    private val worker = Executors.newSingleThreadScheduledExecutor { r ->
        Thread(r, "nm-provider-sync").apply { isDaemon = true }
    }
    private val pendingPushes = ConcurrentHashMap<String, ScheduledFuture<*>>()

    @Volatile private var app: Context? = null
    @Volatile private var applying = false

    private val _enabled = MutableStateFlow(true)
    val enabled: StateFlow<Boolean> = _enabled.asStateFlow()

    private val _count = MutableStateFlow(0)
    val count: StateFlow<Int> = _count.asStateFlow()

    private val _unsupported = MutableStateFlow(false)
    val unsupported: StateFlow<Boolean> = _unsupported.asStateFlow()

    private fun prefs(context: Context): SharedPreferences =
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    private fun repo(context: Context): ProviderRepository? =
        (context.applicationContext as? MinisApp)?.providerRepositoryOrNull

    fun init(context: Context) {
        val ctx = context.applicationContext
        app = ctx
        val p = prefs(ctx)
        _enabled.value = p.getBoolean(KEY_ENABLED, true)
        _count.value = p.getInt(KEY_COUNT, 0)
        pullSoon(ctx)
        ProcessLifecycleOwner.get().lifecycle.addObserver(
            LifecycleEventObserver { _, event ->
                if (event == Lifecycle.Event.ON_START) pullSoon(ctx)
            },
        )
    }

    fun forget(context: Context) {
        for (f in pendingPushes.values) f.cancel(false)
        pendingPushes.clear()
        _unsupported.value = false
        _enabled.value = true
        _count.value = 0
        prefs(context).edit().clear().apply()
    }

    fun onFrame(context: Context, frame: JSONObject) {
        val ctx = context.applicationContext
        app = ctx
        val device = frame.optString("device", "")
        if (device.isNotBlank() && device == Hub.deviceId(ctx)) return
        val rev = frame.optInt("rev", 0)
        if (frame.has("enabled")) {
            val nextEnabled = frame.optBoolean("enabled", true)
            _enabled.value = nextEnabled
            if (!nextEnabled) {
                _count.value = 0
                val p = prefs(ctx)
                val edit = p.edit().putBoolean(KEY_ENABLED, false).putInt(KEY_COUNT, 0)
                if (rev > p.getInt(KEY_SINCE_REV, 0)) edit.putInt(KEY_SINCE_REV, rev)
                clearTrackingKeys(p, edit)
                edit.apply()
                return
            } else {
                prefs(ctx).edit().putBoolean(KEY_ENABLED, true).apply()
            }
        }
        val seen = prefs(ctx).getInt(KEY_SINCE_REV, 0)
        if (rev > 0 && rev <= seen) return
        pullSoon(ctx)
    }

    fun pullSoon(context: Context) {
        val ctx = context.applicationContext
        app = ctx
        if (_unsupported.value || !NanoMuseCloud.isSignedIn(ctx)) return
        val expected = NanoMuseCloud.account(ctx)?.accountId ?: return
        worker.execute {
            if (NanoMuseCloud.signedIn.value == false || NanoMuseCloud.account(ctx)?.accountId != expected) return@execute
            runCatching { syncAllBlocking(ctx) }
                .onFailure { AppLogger.warning(TAG, "syncAll failed: ${it.message}") }
        }
    }

    fun changed(instanceId: String) {
        if (applying || _unsupported.value || !_enabled.value) return
        val ctx = app ?: return
        if (!NanoMuseCloud.isSignedIn(ctx)) return
        if (instanceId == NanoMuseCloud.instance(ctx)?.id) return
        pendingPushes.remove(instanceId)?.cancel(false)
        val future = worker.schedule(
            {
                pendingPushes.remove(instanceId)
                runCatching { pushInstanceBlocking(ctx, instanceId) }
                    .onFailure { AppLogger.warning(TAG, "push $instanceId failed: ${it.message}") }
            },
            PUSH_DELAY_MS,
            TimeUnit.MILLISECONDS,
        )
        pendingPushes[instanceId] = future
    }

    fun removed(instanceId: String, snapshot: ProviderInstance? = null) {
        if (applying || _unsupported.value || !_enabled.value) return
        val ctx = app ?: return
        if (!NanoMuseCloud.isSignedIn(ctx)) return
        if (instanceId == NanoMuseCloud.instance(ctx)?.id) return
        pendingPushes.remove(instanceId)?.cancel(false)
        val p = prefs(ctx)
        val knownSyncId = p.getString("sync_$instanceId", null)
            ?: snapshot?.let { computeSyncId(ctx, it) }
            ?: return
        worker.execute {
            runCatching { pushDeletedBlocking(ctx, instanceId, knownSyncId) }
                .onFailure { AppLogger.warning(TAG, "delete $knownSyncId failed: ${it.message}") }
        }
    }

    suspend fun refreshState(context: Context) = withContext(Dispatchers.IO) {
        val ctx = context.applicationContext
        app = ctx
        if (!NanoMuseCloud.isSignedIn(ctx)) return@withContext
        pullBlocking(ctx, force = _unsupported.value)
    }

    suspend fun setEnabled(context: Context, on: Boolean) = withContext(Dispatchers.IO) {
        val ctx = context.applicationContext
        app = ctx
        val res = try {
            NanoMuseCloud.setProvidersSyncEnabled(ctx, on, Hub.deviceId(ctx))
        } catch (e: NanoMuseCloud.CloudException) {
            if (e.status == 404 || e.status == 405) {
                _unsupported.value = true
                return@withContext
            }
            throw e
        }
        _unsupported.value = false
        val nextEnabled = res.optBoolean("enabled", on)
        val nextCount = res.optInt("count", 0)
        val nextRev = res.optInt("rev", 0)
        val p = prefs(ctx)
        val edit = p.edit()
            .putBoolean(KEY_ENABLED, nextEnabled)
            .putInt(KEY_COUNT, nextCount)
        if (nextRev > p.getInt(KEY_SINCE_REV, 0)) edit.putInt(KEY_SINCE_REV, nextRev)
        if (!nextEnabled) clearTrackingKeys(p, edit)
        edit.apply()
        _enabled.value = nextEnabled
        _count.value = nextCount
        if (nextEnabled) {
            syncAllBlocking(ctx)
        }
    }

    suspend fun deleteSynced(context: Context) = withContext(Dispatchers.IO) {
        val ctx = context.applicationContext
        app = ctx
        val res = try {
            NanoMuseCloud.wipeSyncedProviders(ctx, Hub.deviceId(ctx))
        } catch (e: NanoMuseCloud.CloudException) {
            if (e.status == 404 || e.status == 405) {
                _unsupported.value = true
                return@withContext
            }
            throw e
        }
        _unsupported.value = false
        val nextEnabled = res.optBoolean("enabled", _enabled.value)
        val nextRev = res.optInt("rev", 0)
        val p = prefs(ctx)
        val edit = p.edit()
            .putBoolean(KEY_ENABLED, nextEnabled)
            .putInt(KEY_COUNT, 0)
        if (nextRev > p.getInt(KEY_SINCE_REV, 0)) edit.putInt(KEY_SINCE_REV, nextRev)
        // Snapshot current local payload fingerprints so a routine foreground sync does not
        // silently re-upload providers the user just wiped from the cloud.
        clearTrackingKeys(p, edit)
        val r = repo(ctx)
        if (r != null) {
            runBlocking { r.awaitConfigLoaded() }
            for (entry in collectSyncable(ctx, r)) {
                edit.putString("hash_${entry.syncId}", entry.fingerprint)
                edit.putString("inst_${entry.syncId}", entry.instance.id)
                edit.putString("sync_${entry.instance.id}", entry.syncId)
            }
        }
        edit.apply()
        _enabled.value = nextEnabled
        _count.value = 0
    }

    private fun clearTrackingKeys(p: SharedPreferences, edit: SharedPreferences.Editor) {
        for (key in p.all.keys) {
            if (key.startsWith("rev_") || key.startsWith("hash_")) edit.remove(key)
        }
    }

    private fun syncAllBlocking(context: Context) {
        val expectedAccount = NanoMuseCloud.account(context)?.accountId?.takeIf { it.isNotBlank() } ?: return
        if (_unsupported.value || !NanoMuseCloud.isSignedIn(context)) return
        val pulled = pullBlocking(context, force = true)
        if (!pulled || !_enabled.value) return
        if (NanoMuseCloud.account(context)?.accountId != expectedAccount) return
        val r = repo(context) ?: return
        runBlocking { r.awaitConfigLoaded() }
        for (entry in collectSyncable(context, r)) {
            if (!_enabled.value || NanoMuseCloud.account(context)?.accountId != expectedAccount) return
            pushEntryBlocking(context, entry)
        }
    }

    private fun pullBlocking(context: Context, force: Boolean): Boolean {
        val expectedAccount = NanoMuseCloud.account(context)?.accountId?.takeIf { it.isNotBlank() } ?: return false
        val p = prefs(context)
        val since = if (force) 0 else p.getInt(KEY_SINCE_REV, 0)
        val enabledAtStart = _enabled.value
        val reply = try {
            NanoMuseCloud.providers(context, sinceRev = since)
        } catch (e: NanoMuseCloud.CloudException) {
            if (NanoMuseCloud.account(context)?.accountId != expectedAccount) return false
            if (e.status == 404 || e.status == 405) {
                _unsupported.value = true
                AppLogger.info(TAG, "relay does not expose /v1/me/providers yet; skipping")
                return false
            }
            throw e
        }
        // Guard against account switch or sign-out while the network call was in flight.
        if (NanoMuseCloud.account(context)?.accountId != expectedAccount) return false
        _unsupported.value = false
        val remoteEnabled = reply.optBoolean("enabled", true)
        val remoteRev = reply.optInt("rev", 0)
        // A hub notification may have switched sync off in flight. Rev can reset on disable.
        if (_enabled.value != enabledAtStart) return false
        val remoteCount = reply.optInt("count", 0)
        val edit = p.edit()
            .putBoolean(KEY_ENABLED, remoteEnabled)
            .putInt(KEY_COUNT, remoteCount)
        if (force || !remoteEnabled || remoteRev > since) edit.putInt(KEY_SINCE_REV, remoteRev)
        if (!remoteEnabled) clearTrackingKeys(p, edit)
        edit.apply()
        _enabled.value = remoteEnabled
        _count.value = remoteCount
        if (!remoteEnabled) return true

        val r = repo(context) ?: return true
        runBlocking { r.awaitConfigLoaded() }
        val localBySyncId = collectSyncable(context, r).associateBy { it.syncId }

        val arr = reply.optJSONArray("providers") ?: return true
        for (i in 0 until arr.length()) {
            if (!_enabled.value || NanoMuseCloud.account(context)?.accountId != expectedAccount) return false
            val item = arr.optJSONObject(i) ?: continue
            val syncId = item.optString("id", "").trim()
            if (syncId.isEmpty()) continue
            val itemRev = item.optInt("rev", 0)
            val knownRev = p.getInt("rev_$syncId", 0)
            if (itemRev <= knownRev && knownRev > 0) continue

            val deleted = item.optBoolean("deleted", false)
            val remoteMs = item.optLong("updated_at", 0L) * 1000L
            p.edit().putInt("rev_$syncId", itemRev).apply()

            if (deleted) {
                p.edit().remove("hash_$syncId").apply()
                val localInstId = p.getString("inst_$syncId", null) ?: localBySyncId[syncId]?.instance?.id
                val existing = localInstId?.let { r.instance(it) }
                // On first sign-in (`since == 0 && knownRev == 0`), never let an old remote tombstone
                // delete an existing local own-key provider the user configured before signing in.
                if (existing != null && (since > 0 || knownRev > 0)) {
                    applying = true
                    try {
                        r.removeInstance(existing.id)
                    } finally {
                        applying = false
                    }
                    p.edit().remove("inst_$syncId").remove("sync_${existing.id}").apply()
                }
                continue
            }

            val baseUrl = item.optString("base_url", "").trim().trimEnd('/')
            if (baseUrl.isEmpty() || isLoopbackUrl(baseUrl) || hasUserinfo(baseUrl)) continue
            val remoteFingerprint = fingerprintOf(item)
            val existingLocal = localBySyncId[syncId]
            if (existingLocal != null) {
                if (existingLocal.fingerprint == remoteFingerprint) {
                    p.edit()
                        .putString("hash_$syncId", remoteFingerprint)
                        .putString("inst_$syncId", existingLocal.instance.id)
                        .putString("sync_${existingLocal.instance.id}", syncId)
                        .apply()
                    continue
                }
                val lastHash = p.getString("hash_$syncId", null)
                if (knownRev == 0 && lastHash.isNullOrEmpty()) {
                    // First sync with a pre-existing local provider: preserve local credentials
                    // and configuration instead of overwriting them on first sign-in.
                    continue
                }
            }

            applyRemoteItem(context, r, p, syncId, item, remoteFingerprint)
        }
        return true
    }

    private fun applyRemoteItem(
        context: Context,
        r: ProviderRepository,
        p: SharedPreferences,
        syncId: String,
        item: JSONObject,
        remoteFingerprint: String,
    ) {
        val providerSlug = item.optString("provider", "custom").trim().lowercase(Locale.ROOT)
        val protocol = item.optString("protocol", "openai").trim().lowercase(Locale.ROOT)
        val baseUrl = item.optString("base_url", "").trim().trimEnd('/')
        val appendV1 = item.optBoolean("append_v1", baseUrl.lowercase(Locale.ROOT).endsWith("/v1"))
        val apiKey = item.optString("api_key", "").trim()
        val label = item.optString("label", "").trim().ifBlank { hostnameOf(baseUrl).ifBlank { providerSlug } }
        val customUa = item.optString("custom_user_agent", "").trim().takeIf { it.isNotEmpty() }
        val azureMode = item.optBoolean("azure_mode", false)
        val isEnabled = item.optBoolean("enabled", true)
        val customModels = item.optBoolean("custom_models", false)
        val models = jsonStringList(item.optJSONArray("models"))

        val mapping = resolveTargetMapping(providerSlug, protocol, baseUrl, appendV1)
        val cloudId = NanoMuseCloud.instance(context)?.id
        val linkedId = p.getString("inst_$syncId", null)
        val existing = linkedId?.takeIf { it != cloudId }?.let { r.instance(it) }
            ?: r.instances.firstOrNull {
                it.id != cloudId &&
                    it.credentialType == ProviderCredential.apiKey &&
                    computeSyncId(context, it) == syncId
            }

        applying = true
        val targetInstance: ProviderInstance = try {
            if (existing != null) {
                val updated = existing.copy(
                    label = label,
                    isEnabled = isEnabled,
                    customBaseURL = mapping.customBaseURL,
                    appendV1Suffix = mapping.appendV1Suffix,
                    customUserAgent = customUa,
                    useResponsesAPI = mapping.useResponsesAPI,
                    azureMode = azureMode,
                )
                r.updateInstance(updated)
                if (apiKey.isNotEmpty()) r.saveApiKey(updated.id, apiKey)
                updated
            } else {
                val created = ProviderInstance(
                    id = UUID.randomUUID().toString(),
                    label = label,
                    providerType = mapping.providerType,
                    credentialType = ProviderCredential.apiKey,
                    isEnabled = isEnabled,
                    customBaseURL = mapping.customBaseURL,
                    appendV1Suffix = mapping.appendV1Suffix,
                    customUserAgent = customUa,
                    useResponsesAPI = mapping.useResponsesAPI,
                    azureMode = azureMode,
                )
                // Save the credential before publishing the instance so observers see a ready provider.
                if (apiKey.isNotEmpty()) r.saveApiKey(created.id, apiKey)
                r.addInstance(created)
                created
            }
        } finally {
            applying = false
        }

        if (ElevenLabsVoices.isAccount(targetInstance)) {
            // Legacy clients sent the provider's presets too. Fetch the current key's own list.
            r.applySyncedVoices(targetInstance, apiKey, if (customModels) models else emptyList())
        } else if (models.isNotEmpty()) {
            val existingModelIds = r.entriesFor(targetInstance.id).map { it.baseModel.id }.toSet()
            applying = true
            try {
                for (modelId in models) {
                    if (modelId in existingModelIds) continue
                    r.addEntry(
                        ModelEntry(
                            providerInstanceId = targetInstance.id,
                            baseModel = LLMModel(
                                id = modelId,
                                displayName = modelId,
                                provider = targetInstance.providerType.name,
                            ),
                            isCustom = customModels || mapping.customBaseURL != null,
                        ),
                    )
                }
            } finally {
                applying = false
            }
        } else if (targetInstance.isEnabled && r.entriesFor(targetInstance.id).isEmpty()) {
            runCatching { runBlocking { r.refreshModels(targetInstance) } }
        }

        p.edit()
            .putString("hash_$syncId", remoteFingerprint)
            .putString("inst_$syncId", targetInstance.id)
            .putString("sync_${targetInstance.id}", syncId)
            .apply()
    }

    private fun pushInstanceBlocking(context: Context, instanceId: String) {
        if (_unsupported.value || !_enabled.value || !NanoMuseCloud.isSignedIn(context)) return
        val r = repo(context) ?: return
        runBlocking { r.awaitConfigLoaded() }
        val inst = r.instance(instanceId) ?: return
        val entry = buildSyncEntry(context, r, inst) ?: return
        pushEntryBlocking(context, entry)
    }

    private fun pushEntryBlocking(context: Context, entry: LocalSyncEntry) {
        val p = prefs(context)
        if (p.getString("hash_${entry.syncId}", null) == entry.fingerprint) return
        try {
            val body = entry.payload.apply { put("device", Hub.deviceId(context).take(80)) }
            val saved = NanoMuseCloud.putProvider(context, entry.syncId, body, Hub.deviceId(context))
            val rev = saved.optInt("rev", 0)
            val changed = saved.optBoolean("changed", false)
            val wasTracked = p.getInt("rev_${entry.syncId}", 0) > 0 && !p.getString("hash_${entry.syncId}", null).isNullOrEmpty()
            val nextCount = if (changed && !wasTracked) _count.value + 1 else _count.value
            val edit = p.edit()
                .putInt("rev_${entry.syncId}", rev)
                .putString("hash_${entry.syncId}", entry.fingerprint)
                .putString("inst_${entry.syncId}", entry.instance.id)
                .putString("sync_${entry.instance.id}", entry.syncId)
                .putInt(KEY_COUNT, nextCount)
            if (rev > p.getInt(KEY_SINCE_REV, 0)) edit.putInt(KEY_SINCE_REV, rev)
            edit.apply()
            _count.value = nextCount
        } catch (e: NanoMuseCloud.CloudException) {
            if (e.status == 404 || e.status == 405) {
                _unsupported.value = true
                return
            }
            if (e.status == 409 && e.code == "providers_sync_off") {
                _enabled.value = false
                _count.value = 0
                p.edit().putBoolean(KEY_ENABLED, false).putInt(KEY_COUNT, 0).apply()
                return
            }
            if (e.status == 400 && (e.code == "local_url" || e.code == "url_userinfo")) {
                return
            }
            throw e
        }
    }

    private fun pushDeletedBlocking(context: Context, instanceId: String, syncId: String) {
        if (_unsupported.value || !_enabled.value || !NanoMuseCloud.isSignedIn(context)) return
        val p = prefs(context)
        try {
            val saved = NanoMuseCloud.deleteSyncedProvider(context, syncId, Hub.deviceId(context))
            val rev = saved.optInt("rev", 0)
            val changed = saved.optBoolean("changed", false)
            val nextCount = if (changed && _count.value > 0) _count.value - 1 else _count.value
            val edit = p.edit()
                .remove("hash_$syncId")
                .remove("inst_$syncId")
                .remove("sync_$instanceId")
                .putInt("rev_$syncId", rev)
                .putInt(KEY_COUNT, nextCount)
            if (rev > p.getInt(KEY_SINCE_REV, 0)) edit.putInt(KEY_SINCE_REV, rev)
            edit.apply()
            _count.value = nextCount
        } catch (e: NanoMuseCloud.CloudException) {
            if (e.status == 404 || e.status == 405) {
                _unsupported.value = true
                return
            }
            if (e.status == 409 && e.code == "providers_sync_off") {
                _enabled.value = false
                _count.value = 0
                p.edit().putBoolean(KEY_ENABLED, false).putInt(KEY_COUNT, 0).apply()
                return
            }
            throw e
        }
    }

    private data class LocalSyncEntry(
        val instance: ProviderInstance,
        val syncId: String,
        val payload: JSONObject,
        val fingerprint: String,
    )

    private fun collectSyncable(context: Context, r: ProviderRepository): List<LocalSyncEntry> {
        val out = ArrayList<LocalSyncEntry>()
        val seen = HashSet<String>()
        for (inst in r.instances) {
            val entry = buildSyncEntry(context, r, inst) ?: continue
            if (seen.add(entry.syncId)) out.add(entry)
        }
        return out
    }

    private fun computeSyncId(context: Context, inst: ProviderInstance): String? {
        if (inst.credentialType != ProviderCredential.apiKey) return null
        if (!inst.providerType.isUsable || inst.providerType == ProviderType.kimiCode) return null
        val baseUrl = inst.effectiveBaseURL?.takeIf { it.isNotBlank() } ?: defaultBaseUrlOf(inst.providerType)
        if (isLoopbackUrl(baseUrl) || hasUserinfo(baseUrl)) return null
        val cat = ProviderCatalogue.match(ProviderCatalogue.load(context), inst)
        val slug = cat?.id ?: "custom"
        val officialUrls = cat?.let { listOfNotNull(it.baseUrl.takeIf(String::isNotBlank), it.baseUrlGlobal) } ?: emptyList()
        val protocol = protocolOf(inst.providerType, inst.useResponsesAPI)
        return canonicalSyncId(slug, protocol, baseUrl, officialUrls)
    }

    private fun buildSyncEntry(context: Context, r: ProviderRepository, inst: ProviderInstance): LocalSyncEntry? {
        if (inst.id == NanoMuseCloud.instance(context)?.id) return null
        if (inst.credentialType != ProviderCredential.apiKey) return null
        if (!inst.providerType.isUsable || inst.providerType == ProviderType.kimiCode) return null
        val baseUrl = (inst.effectiveBaseURL?.takeIf { it.isNotBlank() } ?: defaultBaseUrlOf(inst.providerType)).trimEnd('/')
        if (isLoopbackUrl(baseUrl) || hasUserinfo(baseUrl)) return null
        val apiKey = r.loadApiKey(inst.id)?.trim().orEmpty()
        if (apiKey.isEmpty() && !inst.allowsEmptyAPIKey) return null
        if (apiKey.any { it.isWhitespace() }) return null

        val cat = ProviderCatalogue.match(ProviderCatalogue.load(context), inst)
        val providerSlug = cat?.id ?: "custom"
        val officialUrls = cat?.let { listOfNotNull(it.baseUrl.takeIf(String::isNotBlank), it.baseUrlGlobal) } ?: emptyList()
        val protocol = protocolOf(inst.providerType, inst.useResponsesAPI)
        val syncId = prefs(context).getString("sync_${inst.id}", null)?.takeIf { it.isNotBlank() }
            ?: canonicalSyncId(providerSlug, protocol, baseUrl, officialUrls)

        val allEntries = syncableEntries(inst, r.entriesFor(inst.id))
        val customEntries = allEntries.filter { it.isCustom }
        val modelIds = (customEntries + allEntries.filter { !it.isCustom })
            .map { it.baseModel.id.trim() }
            .filter { it.isNotEmpty() }
            .distinct()
            .take(MAX_MODELS)
        val customModels = customEntries.isNotEmpty()
        val capabilities = (cat?.capabilities?.toList()?.sorted() ?: listOf("chat", "vision"))
        val appendV1 = if (inst.customBaseURL != null) inst.appendV1Suffix else baseUrl.lowercase(Locale.ROOT).endsWith("/v1")
        val customUa = inst.customUserAgent?.trim().orEmpty()
        val payload = JSONObject().apply {
            put("provider", providerSlug)
            put("label", inst.label.trim())
            put("protocol", protocol)
            put("base_url", baseUrl)
            put("append_v1", appendV1)
            put("api_key", apiKey)
            put("models", JSONArray(modelIds))
            put("custom_models", customModels)
            put("capabilities", JSONArray(capabilities))
            put("custom_user_agent", customUa)
            put("azure_mode", inst.azureMode)
            put("enabled", inst.isEnabled)
        }
        val fp = canonicalFingerprint(
            provider = providerSlug,
            label = inst.label.trim(),
            protocol = protocol,
            baseUrl = baseUrl,
            appendV1 = appendV1,
            apiKey = apiKey,
            models = modelIds,
            customModels = customModels,
            capabilities = capabilities,
            customUserAgent = customUa,
            azureMode = inst.azureMode,
            enabled = inst.isEnabled,
        )
        return LocalSyncEntry(inst, syncId, payload, fp)
    }

    private fun fingerprintOf(item: JSONObject): String = canonicalFingerprint(
        provider = item.optString("provider", "custom").trim().lowercase(Locale.ROOT),
        label = item.optString("label", "").trim(),
        protocol = item.optString("protocol", "openai").trim().lowercase(Locale.ROOT),
        baseUrl = item.optString("base_url", "").trim().trimEnd('/'),
        appendV1 = item.optBoolean("append_v1", false),
        apiKey = item.optString("api_key", "").trim(),
        models = jsonStringList(item.optJSONArray("models")),
        customModels = item.optBoolean("custom_models", false),
        capabilities = jsonStringList(item.optJSONArray("capabilities")),
        customUserAgent = item.optString("custom_user_agent", "").trim(),
        azureMode = item.optBoolean("azure_mode", false),
        enabled = item.optBoolean("enabled", true),
    )

    private fun jsonStringList(arr: JSONArray?): List<String> {
        if (arr == null) return emptyList()
        return (0 until arr.length()).mapNotNull { arr.optString(it)?.trim()?.takeIf(String::isNotEmpty) }
    }

    // ── Pure helpers (tested directly in JVM unit tests) ──────────────────

    /** The wire format has one custom_models flag for the whole list. Keep account caches local. */
    internal fun syncableEntries(instance: ProviderInstance, entries: List<ModelEntry>): List<ModelEntry> {
        val manualOnly = ElevenLabsVoices.isAccount(instance)
        return entries.filter { !it.isHidden && (!manualOnly || it.isCustom) }
    }

    internal data class TargetMapping(
        val providerType: ProviderType,
        val useResponsesAPI: Boolean,
        val customBaseURL: String?,
        val appendV1Suffix: Boolean,
    )

    internal fun stripBrackets(host: String): String =
        if (host.startsWith("[") && host.endsWith("]")) host.substring(1, host.length - 1) else host

    internal fun hasUserinfo(url: String): Boolean {
        val parsed = runCatching { URI(url.trim()) }.getOrNull() ?: return false
        return !parsed.rawUserInfo.isNullOrEmpty() || (parsed.rawAuthority?.contains('@') == true)
    }

    internal fun hostnameOf(url: String): String {
        val parsed = runCatching { URI(url.trim()) }.getOrNull() ?: return ""
        return stripBrackets(parsed.host?.lowercase(Locale.ROOT).orEmpty())
    }

    internal fun isLoopbackUrl(url: String): Boolean {
        val trimmed = url.trim()
        if (trimmed.isEmpty()) return true
        val parsed = runCatching { URI(trimmed) }.getOrNull() ?: return true
        val scheme = parsed.scheme?.lowercase(Locale.ROOT) ?: return true
        if (scheme != "http" && scheme != "https") return true
        val host = stripBrackets(parsed.host?.lowercase(Locale.ROOT).orEmpty())
        if (host.isEmpty()) return true
        if (host == "localhost" || host.endsWith(".localhost")) return true
        if (host == "::1" || host == "0:0:0:0:0:0:0:1" || host == "0.0.0.0") return true
        if (host.startsWith("127.") || host.startsWith("::ffff:127.")) return true
        return false
    }

    internal fun normalizeBaseUrlForId(url: String): String {
        val trimmed = url.trim().trimEnd('/')
        if (trimmed.isEmpty()) return ""
        val parsed = runCatching { URI(trimmed) }.getOrNull() ?: return trimmed.lowercase(Locale.ROOT)
        val scheme = parsed.scheme?.lowercase(Locale.ROOT) ?: return trimmed.lowercase(Locale.ROOT)
        val host = parsed.host?.lowercase(Locale.ROOT) ?: return trimmed.lowercase(Locale.ROOT)
        val defaultPort = (scheme == "http" && parsed.port == 80) || (scheme == "https" && parsed.port == 443)
        val port = if (parsed.port > 0 && !defaultPort) ":${parsed.port}" else ""
        var path = parsed.rawPath.orEmpty().trimEnd('/')
        if (path.lowercase(Locale.ROOT).endsWith("/v1")) {
            path = path.dropLast(3).trimEnd('/')
        }
        return "$scheme://$host$port$path"
    }

    internal fun canonicalSyncId(
        provider: String,
        protocol: String,
        baseUrl: String,
        officialUrls: List<String> = emptyList(),
    ): String {
        val slug = provider.trim().lowercase(Locale.ROOT)
        val norm = normalizeBaseUrlForId(baseUrl)
        val host = hostnameOf(baseUrl)
        if (slug.isNotEmpty() && slug != "custom" && SAFE_SLUG_RE.matches(slug)) {
            if (norm.isEmpty()) return slug
            if (officialUrls.isEmpty() || (host.isNotEmpty() && officialUrls.any { hostnameOf(it) == host })) {
                return slug
            }
        }
        val proto = protocol.trim().lowercase(Locale.ROOT).ifEmpty { "openai" }
        val digest = sha256Hex("$proto|${norm.ifEmpty { baseUrl.trim().lowercase(Locale.ROOT) }}").take(12)
        return "custom-$digest"
    }

    internal fun protocolOf(providerType: ProviderType, useResponsesAPI: Boolean): String = when (providerType) {
        ProviderType.anthropic -> "anthropic"
        ProviderType.gemini -> "gemini"
        ProviderType.openAIResponses -> "openai-responses"
        ProviderType.openAI -> if (useResponsesAPI) "openai-responses" else "openai"
        else -> "openai"
    }

    internal fun defaultBaseUrlOf(providerType: ProviderType): String = when (providerType) {
        ProviderType.anthropic -> "https://api.anthropic.com"
        ProviderType.gemini -> "https://generativelanguage.googleapis.com/v1beta"
        ProviderType.openAI, ProviderType.openAIResponses -> "https://api.openai.com/v1"
        ProviderType.openRouter -> "https://openrouter.ai/api/v1"
        ProviderType.xAI -> "https://api.x.ai/v1"
        else -> ""
    }

    internal fun resolveTargetMapping(
        providerSlug: String,
        protocol: String,
        baseUrl: String,
        appendV1: Boolean,
    ): TargetMapping {
        val host = hostnameOf(baseUrl)
        return when {
            providerSlug == "openrouter" && host == "openrouter.ai" ->
                TargetMapping(ProviderType.openRouter, false, null, true)
            providerSlug == "xai" && host == "api.x.ai" ->
                TargetMapping(ProviderType.xAI, false, null, true)
            providerSlug == "anthropic" && host == "api.anthropic.com" ->
                TargetMapping(ProviderType.anthropic, false, null, false)
            providerSlug == "gemini" && host == "generativelanguage.googleapis.com" ->
                TargetMapping(ProviderType.gemini, false, null, false)
            providerSlug == "openai" && host == "api.openai.com" ->
                TargetMapping(ProviderType.openAI, protocol == "openai-responses", null, true)
            protocol == "anthropic" ->
                TargetMapping(ProviderType.anthropic, false, baseUrl.trimEnd('/'), appendV1)
            protocol == "gemini" ->
                TargetMapping(ProviderType.gemini, false, baseUrl.trimEnd('/'), appendV1)
            protocol == "openai-responses" ->
                TargetMapping(ProviderType.openAI, true, baseUrl.trimEnd('/'), appendV1)
            else ->
                TargetMapping(ProviderType.openAI, false, baseUrl.trimEnd('/'), appendV1)
        }
    }

    internal fun canonicalFingerprint(
        provider: String,
        label: String,
        protocol: String,
        baseUrl: String,
        appendV1: Boolean,
        apiKey: String,
        models: List<String>,
        customModels: Boolean,
        capabilities: List<String>,
        customUserAgent: String,
        azureMode: Boolean,
        enabled: Boolean,
    ): String {
        val raw = listOf(
            provider,
            label,
            protocol,
            baseUrl,
            appendV1.toString(),
            apiKey,
            models.joinToString("\u001F"),
            customModels.toString(),
            capabilities.joinToString("\u001F"),
            customUserAgent,
            azureMode.toString(),
            enabled.toString(),
        ).joinToString("\u001E")
        return sha256Hex(raw)
    }

    internal fun sha256Hex(text: String): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(text.toByteArray(Charsets.UTF_8))
        return digest.joinToString("") { "%02x".format(it) }
    }
}
