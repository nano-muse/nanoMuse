/** Public service notices. Text only, with no account credential or model request. */
export interface Announcement {
  id: string
  revision: number
  published_at: number
  expires_at: number | null
  title: { en: string; zh?: string }
  body: { en: string; zh?: string }
  action: { url: string; label: { en: string; zh?: string } } | null
}
export interface AnnouncementFeed { announcements: Announcement[]; server_time: number }
export const ANNOUNCEMENT_REFRESH_MS = 15 * 60_000
export const ANNOUNCEMENT_MAX_BYTES = 1024 * 1024

function object(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}
function localized(value: unknown, limit: number): { en: string; zh?: string } | undefined {
  if (!object(value) || typeof value.en !== 'string' || !value.en.trim() || Array.from(value.en).length > limit) return undefined
  if (value.zh !== undefined && (typeof value.zh !== 'string' || Array.from(value.zh).length > limit)) return undefined
  return { en: value.en, ...(typeof value.zh === 'string' && value.zh.trim() ? { zh: value.zh } : {}) }
}
export function announcementURL(value: unknown): string | undefined {
  if (typeof value !== 'string' || value.length > 2048) return undefined
  try {
    const url = new URL(value)
    return url.protocol === 'https:' && !url.username && !url.password ? url.href : undefined
  } catch { return undefined }
}
/** Reject malformed entries without allowing one bad notice to hide valid ones. */
export function parseAnnouncements(value: unknown): AnnouncementFeed {
  if (!object(value) || !Array.isArray(value.announcements) || value.announcements.length > 20 ||
      typeof value.server_time !== 'number' || !Number.isSafeInteger(value.server_time) || value.server_time < 0) {
    throw new Error('Invalid announcement feed')
  }
  const announcements: Announcement[] = []
  const seen = new Set<string>()
  for (const item of value.announcements) {
    if (!object(item) || typeof item.id !== 'string' || !/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$/.test(item.id) || seen.has(item.id) ||
        typeof item.revision !== 'number' || !Number.isSafeInteger(item.revision) || item.revision < 1 ||
        typeof item.published_at !== 'number' || !Number.isSafeInteger(item.published_at) || item.published_at < 0 ||
        !(item.expires_at === null || (typeof item.expires_at === 'number' && Number.isSafeInteger(item.expires_at) && item.expires_at > item.published_at))) continue
    const title = localized(item.title, 160), body = localized(item.body, 4000)
    if (!title || !body) continue
    let action: Announcement['action'] = null
    if (object(item.action)) {
      const url = announcementURL(item.action.url), label = localized(item.action.label, 80)
      if (url && label) action = { url, label }
    }
    seen.add(item.id)
    announcements.push({ id: item.id, revision: item.revision, published_at: item.published_at, expires_at: item.expires_at, title, body, action })
  }
  return { announcements: announcements.sort((a, b) => b.published_at - a.published_at), server_time: value.server_time }
}

/** Read a bounded response even when a server omits or misstates Content-Length. */
export async function fetchAnnouncements(origin: string, fetchImpl: typeof fetch = fetch): Promise<AnnouncementFeed> {
  const response = await fetchImpl(`${origin.replace(/\/+$/, '')}/v1/announcements`, {
    method: 'GET', headers: { accept: 'application/json' }, credentials: 'omit', redirect: 'error', signal: AbortSignal.timeout(8_000),
  })
  if (!response.ok) { await response.body?.cancel(); throw new Error('Announcements unavailable') }
  if (Number(response.headers.get('content-length')) > ANNOUNCEMENT_MAX_BYTES) {
    await response.body?.cancel(); throw new Error('Announcement feed too large')
  }
  const reader = response.body?.getReader()
  if (!reader) throw new Error('Missing announcement feed')
  const chunks: Uint8Array[] = []
  let size = 0
  try {
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      size += value.byteLength
      if (size > ANNOUNCEMENT_MAX_BYTES) throw new Error('Announcement feed too large')
      chunks.push(value)
    }
  } catch (error) { await reader.cancel().catch(() => {}); throw error }
  finally { reader.releaseLock() }
  const bytes = new Uint8Array(size)
  let offset = 0
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength }
  return parseAnnouncements(JSON.parse(new TextDecoder().decode(bytes)))
}

export function announcementText(text: Announcement['title'], language: string): string {
  return language.toLowerCase().startsWith('zh') ? text.zh || text.en : text.en
}
export function currentAnnouncements(feed: AnnouncementFeed, elapsedMs = 0): Announcement[] {
  const now = feed.server_time + Math.max(0, elapsedMs) / 1000
  return feed.announcements.filter(item => item.published_at <= now && (item.expires_at === null || item.expires_at > now))
}
export function announcementReceipt(scope: string, item: Pick<Announcement, 'id' | 'revision'>): string {
  return JSON.stringify([scope, item.id, item.revision])
}

type Storage = Pick<globalThis.Storage, 'getItem' | 'setItem'>
export interface AnnouncementSnapshot {
  scope: string; feed: AnnouncementFeed; receivedAt: number; receivedMonotonicAt: number; dismissed: readonly string[]; loading: boolean; failed: boolean
}
export function announcementAge(state: Pick<AnnouncementSnapshot, 'receivedAt' | 'receivedMonotonicAt'>, wallNow = Date.now(), monotonicNow = performance.now()): number {
  return Math.max(0, wallNow - state.receivedAt, monotonicNow - state.receivedMonotonicAt)
}
/** A scope change invalidates in-flight responses before another account can see them. */
export class AnnouncementStore {
  private value: AnnouncementSnapshot = { scope: '', feed: { announcements: [], server_time: 0 }, receivedAt: 0, receivedMonotonicAt: 0, dismissed: [], loading: false, failed: false }
  private listeners = new Set<() => void>()
  private generation = 0
  private lastAttempt = -Infinity
  private lastMonotonicAttempt = -Infinity
  constructor(private readonly storage: Storage, private readonly request: () => Promise<AnnouncementFeed & { scope: string }>, private readonly now: () => number = Date.now, private readonly monotonic: () => number = () => performance.now()) {}
  snapshot = (): AnnouncementSnapshot => this.value
  subscribe = (listener: () => void): (() => void) => { this.listeners.add(listener); return () => this.listeners.delete(listener) }
  private publish(value: AnnouncementSnapshot): void { this.value = value; this.listeners.forEach(listener => listener()) }
  private receipts(): string[] {
    try {
      const data: unknown = JSON.parse(this.storage.getItem('nanomuse:announcement-receipts') ?? '[]')
      if (Array.isArray(data)) return data.filter((item): item is string => typeof item === 'string').slice(-1000)
    } catch { /* private browsing or damaged local preferences */ }
    return [...this.value.dismissed]
  }
  reloadReceipts(): void {
    const dismissed = this.receipts()
    if (JSON.stringify(dismissed) !== JSON.stringify(this.value.dismissed)) this.publish({ ...this.value, dismissed })
  }
  setScope(scope: string): void {
    if (this.value.scope === scope) return
    this.generation++
    this.lastAttempt = -Infinity
    this.lastMonotonicAttempt = -Infinity
    const dismissed = this.receipts()
    this.publish({ scope, feed: { announcements: [], server_time: 0 }, receivedAt: 0, receivedMonotonicAt: 0, dismissed, loading: false, failed: false })
  }
  async refresh(force = false): Promise<void> {
    if (!this.value.scope || this.value.loading || (!force && Math.max(this.now() - this.lastAttempt, this.monotonic() - this.lastMonotonicAttempt) < ANNOUNCEMENT_REFRESH_MS)) return
    const generation = this.generation, scope = this.value.scope
    this.lastAttempt = this.now()
    this.lastMonotonicAttempt = this.monotonic()
    this.publish({ ...this.value, loading: true })
    try {
      const response = await this.request()
      if (generation !== this.generation) return
      if (response.scope !== scope) throw new Error('Announcement account changed')
      const feed = parseAnnouncements(response)
      this.publish({ ...this.value, feed, receivedAt: this.now(), receivedMonotonicAt: this.monotonic(), loading: false, failed: false })
    } catch {
      if (generation === this.generation) this.publish({ ...this.value, loading: false, failed: true })
    }
  }
  dismiss(item: Announcement): void {
    const receipt = announcementReceipt(this.value.scope, item)
    const dismissed = [...new Set([...this.value.dismissed, ...this.receipts()].filter(value => value !== receipt)), receipt].slice(-1000)
    try { this.storage.setItem('nanomuse:announcement-receipts', JSON.stringify(dismissed)) } catch { /* keep this window usable */ }
    this.publish({ ...this.value, dismissed })
  }
}
