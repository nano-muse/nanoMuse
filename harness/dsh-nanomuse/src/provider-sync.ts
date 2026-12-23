/**
 * Multi-device sync for own-key API providers via nanoMuse Cloud `/v1/me/providers`
 * + Hub `{"type": "providers"}` frames.
 *
 * Design notes:
 * - Graceful fallback on older relays (`404`/`405` marks `unsupported = true` quietly).
 * - Never syncs nanoMuse Cloud itself, OAuth/device-code subscriptions, or local loopback URLs
 *   (`localhost`, `127.0.0.0/8`, `::1`, `0.0.0.0`, `*.localhost`).
 * - Never writes secrets into `cloud.json` or logs: keys live solely in the platform credential
 *   store locally and AES-256-GCM ciphertext on nanoMuse Cloud.
 * - Deterministic `syncId` across Desktop, Android, and iOS so a vendor or custom endpoint
 *   configured on two devices maps to one shared entry instead of duplicating.
 */
import { createHash } from 'node:crypto'
import {
  RelayError,
  type Relay,
  type RelayProviderPayload,
  type RelayProviderRecord,
} from './relay.ts'

export interface LocalProviderEntry {
  /** Local row id (`bailian`, `custom`, `custom-2`, ...). */
  localId: string
  /** Canonical sync id on nanoMuse Cloud (`bailian`, `custom-<12hex>`, ...). */
  syncId: string
  /** Last local edit timestamp in ms. */
  updatedAt: number
  /** Wire payload to encrypt and store on the relay. */
  payload: RelayProviderPayload
}

export interface LocalProvidersAdapter {
  listSyncable(): Promise<LocalProviderEntry[]>
  resolveByLocalId(localId: string): Promise<LocalProviderEntry | undefined>
  applyRemote(record: RelayProviderRecord): Promise<void>
  removeRemote(syncId: string): Promise<void>
}

export interface ProviderSyncView {
  enabled: boolean
  count: number
  rev: number
  unsupported: boolean
}

export interface ProviderSyncState {
  enabled: boolean
  count: number
  sinceRev: number
  revs: Record<string, number>
  hashes: Record<string, string>
}

const DEBOUNCE_MS = 600
const SAFE_PROVIDER_SLUG_RE = /^[a-z0-9][a-z0-9._:-]{1,63}$/

function stripBrackets(host: string): string {
  return host.startsWith('[') && host.endsWith(']') ? host.slice(1, -1) : host
}

/** True when `url` points at a local loopback address that cannot work on another device. */
export function isLoopbackUrl(url: string): boolean {
  const trimmed = url.trim()
  if (!trimmed) return true
  let parsed: URL
  try {
    parsed = new URL(trimmed)
  } catch {
    return true
  }
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return true
  const host = stripBrackets(parsed.hostname.toLowerCase())
  if (!host) return true
  if (host === 'localhost' || host.endsWith('.localhost')) return true
  if (host === '::1' || host === '0:0:0:0:0:0:0:1' || host === '0.0.0.0') return true
  if (host.startsWith('127.') || host.startsWith('::ffff:127.')) return true
  return false
}

/** Normalize a base URL for cross-platform `syncId` hashing (`https://host/path`, without default ports or trailing `/v1`). */
export function normalizeBaseUrlForId(url: string): string {
  const trimmed = url.trim().replace(/\/+$/, '')
  if (!trimmed) return ''
  try {
    const parsed = new URL(trimmed)
    const scheme = parsed.protocol.toLowerCase()
    const host = parsed.hostname.toLowerCase()
    const defaultPort = (scheme === 'http:' && parsed.port === '80') || (scheme === 'https:' && parsed.port === '443')
    const port = parsed.port && !defaultPort ? `:${parsed.port}` : ''
    let path = parsed.pathname.replace(/\/+$/, '')
    if (path.toLowerCase().endsWith('/v1')) path = path.slice(0, -3).replace(/\/+$/, '')
    return `${scheme}//${host}${port}${path}`
  } catch {
    return trimmed.toLowerCase()
  }
}

function hostnameOf(url: string): string {
  try {
    return stripBrackets(new URL(url.trim()).hostname.toLowerCase())
  } catch {
    return ''
  }
}

/**
 * Deterministic `sync_id` shared by Desktop, Android, and iOS:
 * - Official catalogue vendor at its official host (or empty URL): the catalogue slug (e.g. `bailian`, `openrouter`, `gemini`, `xai`).
 * - Custom endpoint or vendor pointed at a custom host: `custom-<12 hex sha256(protocol|normalizedBaseUrl)>`.
 */
export function canonicalSyncId(
  provider: string,
  protocol: string,
  baseUrl: string,
  officialUrls: readonly string[] = [],
): string {
  const slug = provider.trim().toLowerCase()
  const norm = normalizeBaseUrlForId(baseUrl)
  const host = hostnameOf(baseUrl)
  if (slug && slug !== 'custom' && SAFE_PROVIDER_SLUG_RE.test(slug)) {
    if (!norm) return slug
    if (officialUrls.length === 0 || (host && officialUrls.some((u) => hostnameOf(u) === host))) {
      return slug
    }
  }
  const proto = (protocol || 'openai').trim().toLowerCase()
  const digest = createHash('sha256').update(`${proto}|${norm || baseUrl.trim().toLowerCase()}`, 'utf8').digest('hex').slice(0, 12)
  return `custom-${digest}`
}

/** Stable SHA-256 fingerprint of a provider's wire payload for local dedup (never stored on disk). */
export function providerPayloadHash(payload: RelayProviderPayload): string {
  const normalized = {
    provider: payload.provider.trim().toLowerCase(),
    label: payload.label.trim(),
    protocol: payload.protocol,
    baseUrl: payload.baseUrl.trim().replace(/\/+$/, ''),
    appendV1: Boolean(payload.appendV1),
    apiKey: payload.apiKey.trim(),
    models: [...payload.models],
    customModels: Boolean(payload.customModels),
    capabilities: [...payload.capabilities],
    customUserAgent: (payload.customUserAgent ?? '').trim(),
    azureMode: Boolean(payload.azureMode),
    enabled: payload.enabled !== false,
  }
  return createHash('sha256').update(JSON.stringify(normalized), 'utf8').digest('hex')
}

export class ProviderSync {
  private state: ProviderSyncState = { enabled: true, count: 0, sinceRev: 0, revs: {}, hashes: {} }
  private unsupported = false
  private applying = 0
  private epoch = 0
  /** Write acknowledgements show the latest revision but cannot acknowledge other rows. */
  private pulledRev = 0
  private timers = new Map<string, ReturnType<typeof setTimeout>>()
  private chain: Promise<void> = Promise.resolve()

  constructor(
    private readonly relay: Pick<Relay, 'providers' | 'setProvidersSyncEnabled' | 'putProvider' | 'deleteProviderSync' | 'wipeProvidersSync'>,
    private readonly local: LocalProvidersAdapter,
    private readonly deviceId: () => string,
    private readonly token: () => Promise<string | undefined>,
    private readonly onChange: () => void = () => undefined,
    private readonly log: (level: 'debug' | 'info' | 'warn', text: string) => void = () => undefined,
  ) {}

  get isApplying(): boolean {
    return this.applying > 0
  }

  view(): ProviderSyncView {
    return {
      enabled: this.state.enabled,
      count: this.state.count,
      rev: this.state.sinceRev,
      unsupported: this.unsupported,
    }
  }

  invalidate(): void {
    this.epoch += 1
    for (const timer of this.timers.values()) clearTimeout(timer)
    this.timers.clear()
  }

  reset(): void {
    this.invalidate()
    this.pulledRev = 0
    this.state = { enabled: true, count: 0, sinceRev: 0, revs: {}, hashes: {} }
    this.unsupported = false
  }

  private enqueue<T>(fn: (epoch: number) => Promise<T>): Promise<T> {
    const mine = this.epoch
    const next = this.chain.then(
      () => fn(mine),
      () => fn(mine),
    )
    this.chain = next.then(() => undefined, () => undefined)
    return next
  }

  /** Pull remote changes and push any local syncable providers missing or modified. */
  syncAll(tokenOverride?: string): Promise<void> {
    return this.enqueue(async (mine) => {
      if (this.epoch !== mine || this.unsupported) return
      const tok = tokenOverride ?? (await this.token())
      if (this.epoch !== mine || !tok) return
      const pulled = await this.pullLocked(tok, true)
      if (this.epoch !== mine || !pulled || !this.state.enabled) return
      const rows = await this.local.listSyncable()
      for (const entry of rows) {
        if (this.epoch !== mine) return
        await this.pushEntryLocked(tok, entry)
      }
    })
  }

  pull(force = false, tokenOverride?: string): Promise<void> {
    return this.enqueue(async (mine) => {
      if (this.epoch !== mine || this.unsupported) return
      const tok = tokenOverride ?? (await this.token())
      if (this.epoch !== mine || !tok) return
      await this.pullLocked(tok, force)
    })
  }

  /** Refresh status from the relay (and apply any delta since `sinceRev`) for Data Controls. */
  refreshState(tokenOverride?: string): Promise<ProviderSyncView> {
    return this.enqueue(async (mine) => {
      if (this.epoch !== mine) return this.view()
      const tok = tokenOverride ?? (await this.token())
      if (this.epoch !== mine || !tok) return this.view()
      await this.pullLocked(tok, this.unsupported)
      return this.view()
    })
  }

  /** Flip the account-wide switch; turning off deletes all encrypted cloud entries immediately. */
  setEnabled(enabled: boolean, tokenOverride?: string): Promise<ProviderSyncView> {
    return this.enqueue(async (mine) => {
      if (this.epoch !== mine) return this.view()
      const tok = tokenOverride ?? (await this.token())
      if (this.epoch !== mine || !tok) return this.view()
      try {
        const res = await this.relay.setProvidersSyncEnabled(tok, enabled, this.deviceId())
        if (this.epoch !== mine) return this.view()
        this.unsupported = false
        this.state.enabled = res.enabled
        this.state.count = res.count
        if (res.rev > this.state.sinceRev) this.state.sinceRev = res.rev
        if (!res.enabled) {
          this.pulledRev = 0
          this.state.revs = {}
          this.state.hashes = {}
        }
      } catch (error: unknown) {
        if (error instanceof RelayError && (error.status === 404 || error.status === 405)) {
          if (this.epoch === mine) this.unsupported = true
          return this.view()
        }
        throw error
      }
      if (this.state.enabled) {
        const pulled = await this.pullLocked(tok, true)
        if (this.epoch === mine && pulled && this.state.enabled) {
          const rows = await this.local.listSyncable()
          for (const entry of rows) {
            if (this.epoch !== mine) return this.view()
            await this.pushEntryLocked(tok, entry)
          }
        }
      }
      this.onChange()
      return this.view()
    })
  }

  /** Delete all encrypted provider entries on the relay while keeping the switch and local providers intact. */
  deleteRemote(tokenOverride?: string): Promise<ProviderSyncView> {
    return this.enqueue(async (mine) => {
      if (this.epoch !== mine) return this.view()
      const tok = tokenOverride ?? (await this.token())
      if (this.epoch !== mine || !tok) return this.view()
      try {
        const res = await this.relay.wipeProvidersSync(tok, this.deviceId())
        if (this.epoch !== mine) return this.view()
        this.unsupported = false
        this.state.enabled = res.enabled
        this.state.count = 0
        if (res.rev > this.state.sinceRev) this.state.sinceRev = res.rev
        // Snapshot current local hashes so a routine refresh does not silently re-upload what was just deleted;
        // any new edit changes the hash and syncs normally.
        const current = await this.local.listSyncable()
        if (this.epoch !== mine) return this.view()
        const hashes: Record<string, string> = {}
        for (const entry of current) hashes[entry.syncId] = providerPayloadHash(entry.payload)
        this.state.hashes = hashes
        this.state.revs = {}
        this.pulledRev = res.rev
      } catch (error: unknown) {
        if (this.epoch !== mine) return this.view()
        if (error instanceof RelayError && (error.status === 404 || error.status === 405)) {
          this.unsupported = true
          return this.view()
        }
        throw error
      }
      this.onChange()
      return this.view()
    })
  }

  pushByLocalId(localId: string, tokenOverride?: string): Promise<void> {
    return this.enqueue(async (mine) => {
      if (this.epoch !== mine || this.unsupported || !this.state.enabled) return
      const tok = tokenOverride ?? (await this.token())
      if (this.epoch !== mine || !tok) return
      const entry = await this.local.resolveByLocalId(localId)
      if (this.epoch !== mine || !entry) return
      await this.pushEntryLocked(tok, entry)
    })
  }

  /** Debounced push triggered when a local own-key provider is added, updated, or renamed. */
  schedulePush(localId: string): void {
    if (this.unsupported || this.applying > 0) return
    const prev = this.timers.get(localId)
    if (prev) clearTimeout(prev)
    const timer = setTimeout(() => {
      this.timers.delete(localId)
      void this.pushByLocalId(localId).catch((error: unknown) =>
        this.log('warn', `provider sync push ${localId} failed: ${error instanceof Error ? error.message : String(error)}`),
      )
    }, DEBOUNCE_MS)
    timer.unref?.()
    this.timers.set(localId, timer)
  }

  /** Tombstone a locally deleted provider so other devices remove it too. */
  pushDeleted(syncId: string, tokenOverride?: string): Promise<void> {
    if (!syncId || this.applying > 0) return Promise.resolve()
    return this.enqueue(async (mine) => {
      if (this.epoch !== mine || this.unsupported || !this.state.enabled) return
      const tok = tokenOverride ?? (await this.token())
      if (this.epoch !== mine || !tok) return
      try {
        const res = await this.relay.deleteProviderSync(tok, syncId, this.deviceId())
        if (this.epoch !== mine) return
        delete this.state.hashes[syncId]
        this.state.revs[syncId] = res.rev
        if (res.rev > this.state.sinceRev) this.state.sinceRev = res.rev
        if (res.changed && this.state.count > 0) this.state.count -= 1
        this.onChange()
      } catch (error: unknown) {
        if (this.epoch !== mine) return
        if (error instanceof RelayError && (error.status === 404 || error.status === 405)) {
          this.unsupported = true
          return
        }
        if (error instanceof RelayError && error.status === 409 && error.code === 'providers_sync_off') {
          this.pulledRev = 0
          this.state.revs = {}
          this.state.hashes = {}
          this.state.enabled = false
          this.state.count = 0
          return
        }
        throw error
      }
    })
  }

  /** React to a Hub `{"type": "providers", rev, ids, device, enabled?}` broadcast. */
  onHubFrame(rev: number, _ids: string[], device: string, enabled?: boolean): void {
    if (device && device === this.deviceId()) return
    if (typeof enabled === 'boolean') {
      this.state.enabled = enabled
      if (!enabled) {
        this.invalidate()
        // The disable frame carries the old maximum, before the relay deletes its rows.
        this.pulledRev = 0
        this.state.count = 0
        this.state.revs = {}
        this.state.hashes = {}
        if (rev > this.state.sinceRev) this.state.sinceRev = rev
        this.onChange()
        return
      }
    }
    if (enabled !== true && rev > 0 && rev <= this.pulledRev) return
    void this.pull(enabled === true || rev === 0).catch((error: unknown) =>
      this.log('warn', `provider sync pull failed: ${error instanceof Error ? error.message : String(error)}`),
    )
  }

  private async pullLocked(tok: string, force: boolean): Promise<boolean> {
    const mine = this.epoch
    const since = force ? 0 : this.pulledRev
    let res
    try {
      res = await this.relay.providers(tok, since)
    } catch (error: unknown) {
      if (this.epoch !== mine) return false
      if (error instanceof RelayError && (error.status === 404 || error.status === 405)) {
        this.unsupported = true
        this.log('debug', 'provider sync: relay does not implement /v1/me/providers yet; skipping')
        return false
      }
      throw error
    }
    if (this.epoch !== mine) return false
    if (!force && res.enabled && res.rev < since) return this.pullLocked(tok, true)
    const wasUnsupported = this.unsupported
    this.unsupported = false
    const prevEnabled = this.state.enabled
    const prevCount = this.state.count
    this.state.enabled = res.enabled
    this.state.count = res.count
    if (!res.enabled) {
      this.pulledRev = 0
      this.state.sinceRev = res.rev
      this.state.revs = {}
      this.state.hashes = {}
      if (wasUnsupported || prevEnabled !== res.enabled || prevCount !== res.count) this.onChange()
      return true
    }

    const localRows = await this.local.listSyncable()
    if (this.epoch !== mine) return false
    const localBySyncId = new Map<string, LocalProviderEntry>(localRows.map((e) => [e.syncId, e]))
    let changed = wasUnsupported || prevEnabled !== res.enabled || prevCount !== res.count

    for (const remote of res.providers) {
      const knownRev = this.state.revs[remote.id] ?? 0
      if (!force && remote.rev <= knownRev && knownRev > 0) continue
      const existing = localBySyncId.get(remote.id)
      const remoteMs = remote.updatedAt * 1000

      if (remote.deleted) {
        if (knownRev === remote.rev && !this.state.hashes[remote.id]) continue
        delete this.state.hashes[remote.id]
        // On initial full pull, keep a newer local entry created after the remote deletion.
        if (existing && (since > 0 || knownRev > 0 || existing.updatedAt <= remoteMs)) {
          await this.withApplying(() => this.local.removeRemote(remote.id))
          if (this.epoch !== mine) return false
          changed = true
        }
        this.state.revs[remote.id] = remote.rev
        continue
      }

      if (!remote.baseUrl || isLoopbackUrl(remote.baseUrl)) continue
      const remotePayload: RelayProviderPayload = {
        provider: remote.provider ?? 'custom',
        label: remote.label ?? '',
        protocol: remote.protocol ?? 'openai',
        baseUrl: remote.baseUrl,
        appendV1: remote.appendV1 ?? false,
        apiKey: remote.apiKey ?? '',
        models: remote.models ?? [],
        customModels: remote.customModels ?? false,
        capabilities: remote.capabilities ?? [],
        customUserAgent: remote.customUserAgent ?? '',
        azureMode: remote.azureMode ?? false,
        enabled: remote.enabled !== false,
      }
      const remoteHash = providerPayloadHash(remotePayload)
      // An unchanged full-snapshot row may have a pending edit on this device.
      // A reused revision with different content belongs to the new relay store.
      if (knownRev === remote.rev && this.state.hashes[remote.id] === remoteHash) continue

      if (existing) {
        const localHash = providerPayloadHash(existing.payload)
        if (localHash === remoteHash) {
          this.state.revs[remote.id] = remote.rev
          this.state.hashes[remote.id] = remoteHash
          continue
        }
        // On first sync for this syncId, preserve a clearly newer local edit so syncAll uploads it.
        if (knownRev === 0 && !this.state.hashes[remote.id] && existing.updatedAt > remoteMs + 5_000) {
          this.state.revs[remote.id] = remote.rev
          continue
        }
      }

      await this.withApplying(() => this.local.applyRemote(remote))
      if (this.epoch !== mine) return false
      this.state.revs[remote.id] = remote.rev
      this.state.hashes[remote.id] = remoteHash
      changed = true
    }

    if (force) {
      // A wipe resets row revisions too. Keep hashes for unchanged local
      // entries so the next routine refresh does not upload them again.
      const listed = new Set(res.providers.map(record => record.id))
      for (const id of Object.keys(this.state.revs)) if (!listed.has(id)) delete this.state.revs[id]
    }
    this.pulledRev = res.rev
    this.state.sinceRev = res.rev
    if (changed) this.onChange()
    return true
  }

  private async pushEntryLocked(tok: string, entry: LocalProviderEntry): Promise<void> {
    const mine = this.epoch
    if (!entry.syncId || !entry.payload.baseUrl || isLoopbackUrl(entry.payload.baseUrl)) return
    const hash = providerPayloadHash(entry.payload)
    if (this.state.hashes[entry.syncId] === hash) return
    try {
      const saved = await this.relay.putProvider(tok, entry.syncId, entry.payload, this.deviceId())
      if (this.epoch !== mine) return
      const wasTracked = (this.state.revs[entry.syncId] ?? 0) > 0 && Boolean(this.state.hashes[entry.syncId])
      this.state.revs[entry.syncId] = saved.rev
      this.state.hashes[entry.syncId] = hash
      if (saved.rev > this.state.sinceRev) this.state.sinceRev = saved.rev
      if (saved.changed && !wasTracked) this.state.count += 1
      if (saved.changed) this.onChange()
    } catch (error: unknown) {
      if (this.epoch !== mine) return
      if (error instanceof RelayError && (error.status === 404 || error.status === 405)) {
        this.unsupported = true
        return
      }
      if (error instanceof RelayError && error.status === 409 && error.code === 'providers_sync_off') {
        this.pulledRev = 0
        this.state.revs = {}
        this.state.hashes = {}
        this.state.enabled = false
        this.state.count = 0
        this.onChange()
        return
      }
      if (error instanceof RelayError && error.status === 400 && (error.code === 'local_url' || error.code === 'url_userinfo')) {
        return
      }
      throw error
    }
  }

  private async withApplying(work: () => Promise<void>): Promise<void> {
    this.applying += 1
    try {
      await work()
    } finally {
      this.applying -= 1
    }
  }
}
