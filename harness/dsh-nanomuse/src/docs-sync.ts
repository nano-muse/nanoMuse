/**
 * Multi-device sync for living Markdown documents (`SOUL.md`, `USER.md`, `MEMORY.md`,
 * `IDENTITY.md`) via nanoMuse Cloud `/v1/me/docs` + Hub `{"type": "docs"}` frames.
 *
 * Design notes:
 * - Graceful fallback on older relays (404/405 stops sync quietly without errors).
 * - Never pushes untouched starter templates onto the cloud so a fresh device
 *   does not overwrite existing cloud documents.
 * - Uses optimistic CAS (`base_rev`). On `409 doc_conflict`:
 *   - `memory`: deterministic line-union merge (`mergeMemoryMarkdown`) + retry once.
 *   - `soul` / `user` / `identity`: last-writer-wins on `updated_at` (if remote is
 *     newer, adopt remote; if local is newer, retry once against remote's `rev`).
 */
import { createHash } from 'node:crypto'
import { RelayError, type Relay, type RelayDoc } from './relay.ts'
import type { DocName } from './rooms.ts'

export const SYNCED_DOCS: readonly DocName[] = ['soul', 'user', 'memory', 'identity']

export interface LocalDocsAdapter {
  rawDoc(doc: DocName): { text: string; updatedAt: number; untouched: boolean }
  applyRemoteDoc(doc: DocName, text: string, updatedAt?: number): Promise<void>
}

export interface DocsSyncState {
  sinceRev: number
  revs: Partial<Record<DocName, number>>
  hashes: Partial<Record<DocName, string>>
}

const EMPTY_STATE: DocsSyncState = { sinceRev: 0, revs: {}, hashes: {} }
const DEBOUNCE_MS = 1200

export function docSha256(text: string): string {
  return createHash('sha256').update(text, 'utf8').digest('hex')
}

const BULLET_RE = /^\s*(?:[-*•]|\d+[.)])\s+(.*)$/

/**
 * Deterministic line-union merge for `MEMORY.md` conflicts across devices.
 * Preserves remote headings/order and appends any bullet lines only in `localText`.
 */
export function mergeMemoryMarkdown(localText: string, remoteText: string): string {
  const remoteNorm = remoteText.replace(/\r\n/g, '\n').trim()
  const localNorm = localText.replace(/\r\n/g, '\n').trim()
  if (!remoteNorm) return localNorm ? `${localNorm}\n` : ''
  if (!localNorm || localNorm === remoteNorm) return `${remoteNorm}\n`

  const normKey = (line: string): string => {
    const m = BULLET_RE.exec(line)
    const body = m ? (m[1] ?? '') : line
    return body.trim().replace(/\s+/g, ' ').toLowerCase()
  }

  const seen = new Set<string>()
  for (const line of remoteNorm.split('\n')) {
    if (line.trim()) seen.add(normKey(line))
  }
  const additions: string[] = []
  for (const raw of localNorm.split('\n')) {
    const stripped = raw.trim()
    if (!stripped || stripped.startsWith('#') || stripped.startsWith('<!--')) continue
    const k = normKey(stripped)
    if (k && !seen.has(k)) {
      seen.add(k)
      additions.push(BULLET_RE.test(stripped) ? stripped : `- ${stripped}`)
    }
  }
  if (!additions.length) return `${remoteNorm}\n`
  return `${remoteNorm}\n${additions.join('\n')}\n`
}

function isSyncedDoc(name: string): name is DocName {
  return (SYNCED_DOCS as readonly string[]).includes(name)
}

function conflictCurrent(error: RelayError): RelayDoc | undefined {
  const cur = error.detail?.current
  if (!cur || typeof cur !== 'object') return undefined
  const c = cur as Record<string, unknown>
  return {
    name: String(c.name ?? ''),
    rev: Number(c.rev ?? 0),
    content: typeof c.content === 'string' ? c.content : '',
    sha256: String(c.sha256 ?? ''),
    updatedAt: Number(c.updated_at ?? 0),
    device: String(c.device ?? ''),
  }
}

export class DocsSync {
  private state: DocsSyncState = { sinceRev: 0, revs: {}, hashes: {} }
  private unsupported = false
  private tooLargeHashes = new Map<DocName, string>()
  private timers = new Map<DocName, ReturnType<typeof setTimeout>>()
  private chain: Promise<void> = Promise.resolve()
  private epoch = 0

  constructor(
    private readonly relay: Pick<Relay, 'docs' | 'putDoc'>,
    private readonly local: () => LocalDocsAdapter | undefined,
    private readonly deviceId: () => string,
    private readonly token: () => Promise<string | undefined>,
    private readonly log: (level: 'debug' | 'info' | 'warn', text: string) => void = () => undefined,
  ) {}

  get snapshot(): DocsSyncState {
    return { sinceRev: this.state.sinceRev, revs: { ...this.state.revs }, hashes: { ...this.state.hashes } }
  }

  invalidate(): void {
    this.epoch += 1
    for (const t of this.timers.values()) clearTimeout(t)
    this.timers.clear()
  }

  reset(): void {
    this.invalidate()
    this.state = { ...EMPTY_STATE, revs: {}, hashes: {} }
    this.tooLargeHashes.clear()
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

  /** Pull remote changes and push any local non-template docs missing from the relay. */
  syncAll(tokenOverride?: string): Promise<void> {
    return this.enqueue(async (mine) => {
      if (this.epoch !== mine || this.unsupported) return
      const tok = tokenOverride ?? (await this.token())
      const local = this.local()
      if (this.epoch !== mine || !tok || !local) return
      const pulled = await this.pullLocked(tok, local, true)
      if (this.epoch !== mine || !pulled) return
      for (const doc of SYNCED_DOCS) {
        if (this.epoch !== mine) return
        const cur = local.rawDoc(doc)
        if (cur.untouched || !cur.text.trim()) continue
        const hash = docSha256(cur.text)
        if (this.state.hashes[doc] === hash) continue
        await this.pushLocked(tok, local, doc)
      }
    })
  }

  pull(force = false, tokenOverride?: string): Promise<void> {
    return this.enqueue(async (mine) => {
      if (this.epoch !== mine || this.unsupported) return
      const tok = tokenOverride ?? (await this.token())
      const local = this.local()
      if (this.epoch !== mine || !tok || !local) return
      await this.pullLocked(tok, local, force)
    })
  }

  push(doc: DocName, tokenOverride?: string): Promise<void> {
    return this.enqueue(async (mine) => {
      if (this.epoch !== mine || this.unsupported) return
      const tok = tokenOverride ?? (await this.token())
      const local = this.local()
      if (this.epoch !== mine || !tok || !local) return
      await this.pushLocked(tok, local, doc)
    })
  }

  /** Debounced push triggered by local `rooms.onDocChange`. */
  schedulePush(doc: DocName): void {
    if (this.unsupported) return
    const prev = this.timers.get(doc)
    if (prev) clearTimeout(prev)
    const timer = setTimeout(() => {
      this.timers.delete(doc)
      void this.push(doc).catch((error: unknown) => this.log('warn', `docs sync push ${doc} failed: ${error instanceof Error ? error.message : String(error)}`))
    }, DEBOUNCE_MS)
    timer.unref?.()
    this.timers.set(doc, timer)
  }

  /** React to a Hub `{"type": "docs", rev, names, device}` broadcast. */
  onHubFrame(rev: number, _names: string[], device: string): void {
    if (device && device === this.deviceId()) return
    if (rev > 0 && rev <= this.state.sinceRev) return
    void this.pull(false).catch((error: unknown) => this.log('warn', `docs sync pull failed: ${error instanceof Error ? error.message : String(error)}`))
  }

  private async pullLocked(tok: string, local: LocalDocsAdapter, force: boolean): Promise<boolean> {
    const mine = this.epoch
    const since = force ? 0 : this.state.sinceRev
    let res
    try {
      res = await this.relay.docs(tok, since, false)
    } catch (error: unknown) {
      if (mine !== this.epoch) return false
      if (error instanceof RelayError && (error.status === 404 || error.status === 405)) {
        this.unsupported = true
        this.log('debug', 'docs sync: relay does not implement /v1/me/docs yet; skipping')
        return false
      }
      throw error
    }
    if (mine !== this.epoch) return false
    for (const remote of res.docs) {
      if (!isSyncedDoc(remote.name) || typeof remote.content !== 'string') continue
      // Our own write may be newer than this pull's cursor. Its echo must
      // not undo an edit still waiting for the debounce timer.
      const known = this.state.revs[remote.name] ?? 0
      if (remote.rev < known || (remote.rev === known && remote.sha256 === this.state.hashes[remote.name])) continue
      const cur = local.rawDoc(remote.name)
      const localHash = cur.untouched ? '' : docSha256(cur.text)
      this.state.revs[remote.name] = remote.rev
      if (remote.sha256 === localHash) {
        this.state.hashes[remote.name] = remote.sha256
        continue
      }
      if (remote.name === 'memory' && !cur.untouched && cur.text.trim() && this.state.hashes.memory !== localHash) {
        const merged = mergeMemoryMarkdown(cur.text, remote.content)
        await local.applyRemoteDoc('memory', merged, Math.max(cur.updatedAt, Math.round(remote.updatedAt * 1000)))
        if (mine !== this.epoch) return false
        this.state.hashes.memory = remote.sha256
        continue
      }
      if (!cur.untouched && cur.updatedAt > Math.round(remote.updatedAt * 1000) && !this.state.hashes[remote.name]) {
        // First sync with a newer local file: keep local so syncAll pushes it with remote's rev.
        continue
      }
      await local.applyRemoteDoc(remote.name, remote.content, Math.round(remote.updatedAt * 1000) || Date.now())
      if (mine !== this.epoch) return false
      this.state.hashes[remote.name] = docSha256(local.rawDoc(remote.name).text)
    }
    // Only a fully applied pull accounts for intervening changes to other documents.
    if (res.rev > this.state.sinceRev) this.state.sinceRev = res.rev
    return true
  }

  private async pushLocked(tok: string, local: LocalDocsAdapter, doc: DocName): Promise<void> {
    const mine = this.epoch
    const cur = local.rawDoc(doc)
    if (cur.untouched || !cur.text.trim()) return
    const hash = docSha256(cur.text)
    if (this.state.hashes[doc] === hash && (this.state.revs[doc] ?? 0) > 0) return
    if (this.tooLargeHashes.get(doc) === hash) return

    const baseRev = this.state.revs[doc]
    try {
      const saved = await this.relay.putDoc(tok, doc, cur.text, this.deviceId(), baseRev)
      if (mine !== this.epoch) return
      this.tooLargeHashes.delete(doc)
      this.state.revs[doc] = saved.rev
      this.state.hashes[doc] = saved.sha256 || hash
    } catch (error: unknown) {
      if (mine !== this.epoch) return
      if (error instanceof RelayError && (error.status === 404 || error.status === 405)) {
        this.unsupported = true
        return
      }
      if (error instanceof RelayError && (error.status === 413 || error.code === 'too_large')) {
        this.tooLargeHashes.set(doc, hash)
        this.log('warn', `docs sync skipped ${doc}: exceeds relay size limit until edited`)
        return
      }
      if (error instanceof RelayError && error.status === 409 && error.code === 'doc_conflict') {
        const remote = conflictCurrent(error)
        if (!remote) return
        this.state.revs[doc] = remote.rev
        if (doc === 'memory') {
          const merged = mergeMemoryMarkdown(cur.text, remote.content ?? '')
          await local.applyRemoteDoc('memory', merged, Math.max(cur.updatedAt, Math.round(remote.updatedAt * 1000)))
          if (mine !== this.epoch) return
          const updated = local.rawDoc('memory').text
          const saved = await this.relay.putDoc(tok, 'memory', updated, this.deviceId(), remote.rev)
          if (mine !== this.epoch) return
          this.state.revs.memory = saved.rev
          this.state.hashes.memory = saved.sha256 || docSha256(updated)
          return
        }
        const remoteMs = Math.round(remote.updatedAt * 1000)
        if (remoteMs >= cur.updatedAt) {
          await local.applyRemoteDoc(doc, remote.content ?? '', remoteMs || Date.now())
          if (mine !== this.epoch) return
          this.state.hashes[doc] = docSha256(local.rawDoc(doc).text)
        } else {
          const saved = await this.relay.putDoc(tok, doc, cur.text, this.deviceId(), remote.rev)
          if (mine !== this.epoch) return
          this.state.revs[doc] = saved.rev
          this.state.hashes[doc] = saved.sha256 || hash
        }
        return
      }
      if (error instanceof RelayError && error.status === 400 && error.code === 'no_secrets_in_docs') {
        this.log('warn', `docs sync skipped ${doc}: looks like a secret`)
        return
      }
      throw error
    }
  }
}
