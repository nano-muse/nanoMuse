/**
 * The Feed and Goals are views, not session logs. Keep snapshots in memory for one
 * signed-in account. Only origin markers, consent and unsent deletes survive a
 * restart, in the same atomic save as the local posts and plans they refer to.
 */
import { randomUUID } from 'node:crypto'
import { RelayError } from './relay.ts'
import type { FeedPost, Goal } from './rooms.ts'

type Channel = 'feed' | 'goals'
export interface RoomRequest {
  path: Channel | 'goals/decision'
  method: 'GET' | 'POST' | 'PUT'
  body?: Record<string, unknown>
  since?: number
}
export interface RoomAccess {
  key: string
  accountId: string
  device: string
  generation: string
  request(query: RoomRequest): Promise<unknown>
  cid(sessionId: string): string | undefined
}
export interface PostOrigin { owner: string; epoch?: number; sessionId?: string; sent?: boolean }
export interface Proposal { id: string; reason: string; steps: string[] }
export type Decision = 'accept' | 'reject'
interface GoalPlan {
  id: string
  title: string
  status: string
  steps: { title: string; status: string }[]
  proposal: Proposal | null
}
interface Origin { id: string; device: string; device_name: string; seq: number }
export interface SharedGoal extends Origin, GoalPlan { decision: Decision | '' }
export interface SharedPost extends Origin { title: string; text: string; created_at: number; quiet: boolean; deleted: false }
type FeedRow = SharedPost | (Origin & { deleted: true })
type DeletePost = { device: string; id: string; deleted: true }
export interface RoomLedger {
  feed?: { epoch: number; enabled: boolean; deletes: DeletePost[]; stopping?: boolean }
  goals?: { epoch: number; sharing: boolean; stopping?: boolean }
}
interface Host {
  access(): RoomAccess | undefined
  local(): { sharing?: Record<string, RoomLedger>; feed: { posts: FeedPost[] } }
  goals(): Goal[]
  /** An unreadable store is never an empty replacement snapshot. */
  complete(): boolean
  save(): Promise<void>
  changed(): void
  resolve(goal: Goal, decision: Decision): Promise<void>
}
interface Snapshot { account_id: string; enabled: boolean; cursor: number; epoch: number; unchanged: boolean }
interface FeedSnapshot extends Snapshot { entries: FeedRow[] }
interface GoalSnapshot extends Snapshot { goals: SharedGoal[] }
interface Session {
  auth: RoomAccess
  scope: string
  ledger: RoomLedger
  feed?: FeedSnapshot
  goals?: GoalSnapshot
  rev: Record<Channel, number>
  queue: Record<Channel, Promise<void>>
  pending: Set<Channel>
  unsupported: Set<Channel>
}
/** The event stream carries only invalidations. Retrieve text when its room is open. */
export interface SharingView {
  scope: string
  feed?: { epoch: number; on: boolean; rev: number; pending: boolean }
  goals?: { epoch: number; on: boolean; rev: number; pending: boolean; count: number }
}

function changed(): never { throw new RelayError(409, 'room_changed', 'Refresh this room') }
function invalid(): never { throw new RelayError(502, 'invalid_room', 'Incomplete room snapshot') }
function object(item: unknown): item is Record<string, unknown> { return Boolean(item && typeof item === 'object' && !Array.isArray(item)) }
function id(value: unknown): value is string { return typeof value === 'string' && /^[a-zA-Z0-9._:-]{1,128}$/.test(value) }
function integer(value: unknown): value is number { return Number.isSafeInteger(value) && Number(value) >= 0 }
/** Never infer consent from damaged preferences or an incomplete local plan store. */
export function roomLedgers(value: unknown, completeGoals: boolean): Record<string, RoomLedger> {
  const result: Record<string, RoomLedger> = {}
  if (!object(value)) return result
  for (const [key, raw] of Object.entries(value)) {
    if (!/^[a-f0-9]{64}$/.test(key) || !object(raw)) continue
    const ledger: RoomLedger = {}, { feed, goals } = raw
    if (object(feed) && integer(feed.epoch) && typeof feed.enabled === 'boolean' && Array.isArray(feed.deletes) &&
        (feed.stopping === undefined || typeof feed.stopping === 'boolean') &&
        feed.deletes.every(row => object(row) && id(row.device) && id(row.id) && row.deleted === true)) {
      ledger.feed = { epoch: feed.epoch, enabled: feed.enabled, stopping: feed.stopping === true,
        deletes: feed.deletes.map(({ device, id }) => ({ device, id, deleted: true })) }
    }
    if (completeGoals && object(goals) && integer(goals.epoch) && typeof goals.sharing === 'boolean' &&
        (goals.stopping === undefined || typeof goals.stopping === 'boolean') && !(goals.sharing && goals.stopping)) {
      ledger.goals = { epoch: goals.epoch, sharing: goals.sharing, stopping: goals.stopping === true }
    }
    result[key] = ledger
  }
  return result
}
function text(value: unknown, max: number): value is string { return typeof value === 'string' && !!value.trim() && Array.from(value).length <= max }
function proposal(value: unknown): value is Proposal {
  return object(value) && id(value.id) && text(value.reason, 2048) && Array.isArray(value.steps) &&
    value.steps.length > 0 && value.steps.length <= 100 && value.steps.every(step => text(step, 1024))
}
export function newProposal(reason: unknown, steps: unknown): Proposal {
  const plan = { id: randomUUID(), reason, steps }
  if (!proposal(plan)) throw new RelayError(400, 'invalid_proposal', 'A proposal needs a reason and a complete list of replacement steps')
  return { ...plan, reason: plan.reason.trim(), steps: plan.steps.map(step => step.trim()) }
}
function validGoal(goal: unknown): goal is GoalPlan {
  return object(goal) && id(goal.id) && text(goal.title, 1024) && text(goal.status, 32) && Array.isArray(goal.steps) &&
    goal.steps.length <= 100 && goal.steps.every(step => object(step) && text(step.title, 1024) && text(step.status, 32)) &&
    (goal.proposal === null || proposal(goal.proposal))
}
function validSnapshot(value: unknown, path: Channel): value is FeedSnapshot | GoalSnapshot {
  if (!object(value) || typeof value.account_id !== 'string' || !integer(value.epoch) || !integer(value.cursor) || typeof value.enabled !== 'boolean' || typeof value.unchanged !== 'boolean') return false
  const rows = path === 'feed' ? value.entries : value.goals
  const keys = new Set<string>()
  return Array.isArray(rows) && rows.every(row => {
    if (!object(row) || !id(row.id) || !id(row.device) || typeof row.device_name !== 'string' || !integer(row.seq)) return false
    const key = `${row.device}/${row.id}`
    if (keys.has(key)) return false
    keys.add(key)
    if (path === 'goals') return (row.decision === '' || row.decision === 'accept' || row.decision === 'reject') && validGoal(row)
    return row.deleted === true || (row.deleted === false && (row.kind === 'post' || row.kind === 'background') &&
      typeof row.title === 'string' && typeof row.text === 'string' && !!row.text.trim() &&
      integer(row.created_at) && row.created_at > 0 && row.created_at < 253402300800 && typeof row.quiet === 'boolean')
  })
}
function toPlan(goal: Goal): GoalPlan {
  const status = goal.status === 'tracking' ? 'active' : goal.status
  const plan = {
    id: goal.id, title: goal.title, status,
    steps: goal.steps.map(title => ({ title, status: status === 'done' ? 'done' : 'pending' })),
    proposal: proposal(goal.proposal) ? { id: goal.proposal.id, reason: goal.proposal.reason, steps: [...goal.proposal.steps] } : null,
  }
  if (!validGoal(plan)) return invalid()
  return plan
}
/** Compare the reviewed plan, not just its id or update time. */
function samePlan(a: GoalPlan, b: GoalPlan): boolean {
  const p = a.proposal, q = b.proposal
  return a.id === b.id && a.title === b.title && a.status === b.status &&
    a.steps.length === b.steps.length && a.steps.every((step, i) => step.title === b.steps[i]?.title && step.status === b.steps[i]?.status) &&
    ((!p && !q) || (!!p && !!q && p.id === q.id && p.reason === q.reason && p.steps.length === q.steps.length && p.steps.every((step, i) => step === q.steps[i])))
}
function bytes(s: string, limit: number): string {
  const buf = Buffer.from(s)
  if (buf.length <= limit) return s
  while (limit > 0 && (buf[limit]! & 0xc0) === 0x80) limit--
  return buf.toString('utf8', 0, limit)
}

export class RoomSync {
  private session: Session | undefined
  private timer: NodeJS.Timeout | undefined
  constructor(private readonly host: Host) {}

  start(): void {
    this.connect()
    this.timer ??= setInterval(() => this.refresh(), 120_000)
    this.timer.unref()
  }
  /** Periodic probes also notice when an older relay has been upgraded. */
  refresh(): void {
    this.connect()
    this.session?.unsupported.clear()
    this.kick('feed')
    this.kick('goals')
  }
  stop(): void {
    clearInterval(this.timer)
    this.timer = undefined
    this.session = undefined
  }
  connect(): void {
    const auth = this.host.access()
    const before = this.session?.auth
    if (before?.key === auth?.key && before?.generation === auth?.generation) return
    this.session = undefined
    if (auth) {
      const byOwner = this.host.local().sharing ??= {}
      this.session = {
        auth, scope: randomUUID(), ledger: byOwner[auth.key] ??= {}, rev: { feed: 0, goals: 0 },
        queue: { feed: Promise.resolve(), goals: Promise.resolve() }, pending: new Set(), unsupported: new Set(),
      }
      this.kick('feed')
      this.kick('goals')
    }
    this.host.changed()
  }
  private current(s: Session): boolean {
    const a = this.host.access()
    return this.session === s && a?.key === s.auth.key && a.generation === s.auth.generation
  }
  private check(s: Session): void { if (!this.current(s)) changed() }
  private scoped(body: Record<string, unknown>): Session {
    const s = this.session
    if (!s || body.scope !== s.scope || !this.current(s)) return changed()
    return s
  }
  view(): SharingView | undefined {
    const s = this.session
    if (!s || !this.current(s)) return
    return {
      scope: s.scope,
      ...(s.feed ? { feed: { epoch: s.feed.epoch, on: s.feed.enabled && !s.ledger.feed?.stopping, rev: s.rev.feed,
        pending: Boolean(s.ledger.feed?.stopping || s.ledger.feed?.deletes.length) } } : {}),
      ...(s.goals?.enabled ? { goals: { epoch: s.goals.epoch, on: s.ledger.goals?.sharing === true, rev: s.rev.goals, pending: !!s.ledger.goals?.stopping, count: s.goals.goals.length } } : {}),
    }
  }
  rows(channel: Channel, body: Record<string, unknown>): SharedPost[] | SharedGoal[] {
    const s = this.scoped(body)
    if (channel === 'goals') return s.goals?.enabled ? s.goals.goals.filter(row => row.device !== s.auth.device) : []
    const hidden = new Set(s.ledger.feed?.deletes.map(row => `${row.device}/${row.id}`))
    return s.feed?.enabled && !s.ledger.feed?.stopping ? s.feed.entries.filter((row): row is SharedPost =>
      !row.deleted && row.device !== s.auth.device && !hidden.has(`${row.device}/${row.id}`)) : []
  }

  /** Attach consent at creation. Posts without a matching marker never backfill. */
  stamp(): number | undefined {
    const s = this.session
    return s && this.current(s) && !s.unsupported.has('feed') && s.ledger.feed?.enabled && !s.ledger.feed.stopping
      ? s.ledger.feed.epoch : undefined
  }
  /** Called before the host's own atomic removal, including a cleared source chat. */
  deleting(post: FeedPost): void {
    const origin = post.origin, s = this.session
    if (!s || !origin || !this.current(s) || origin.owner !== s.auth.key || origin.epoch === undefined) return
    const feed = s.ledger.feed
    if (feed?.enabled && feed.epoch === origin.epoch && !feed.deletes.some(d => d.device === s.auth.device && d.id === post.id)) {
      feed.deletes.push({ device: s.auth.device, id: post.id, deleted: true })
    }
  }
  async remove(body: Record<string, unknown>): Promise<void> {
    const s = this.scoped(body), feed = s.ledger.feed
    const row = s.feed?.entries.find(r => r.id === body.id && r.device === body.device && !r.deleted)
    if (!row || row.device === s.auth.device || !feed?.enabled || feed.stopping || feed.epoch !== body.epoch) return changed()
    if (!feed.deletes.some(d => d.device === row.device && d.id === row.id)) {
      const removal = { device: row.device, id: row.id, deleted: true as const }
      feed.deletes.push(removal)
      s.rev.feed++
      try { await this.host.save() } catch (error) {
        feed.deletes = feed.deletes.filter(entry => entry !== removal)
        s.rev.feed++
        this.host.changed()
        throw error
      }
    }
    this.kick('feed')
  }

  /** Coalesce hub frames, local saves and reconnects. Never block local use on the network. */
  kick(channel: Channel): void {
    const s = this.session
    if (!s || s.unsupported.has(channel) || s.pending.has(channel)) return
    s.pending.add(channel)
    void this.queue(s, channel, async () => {
      s.pending.delete(channel)
      await this.pull(s, channel)
      if (channel === 'feed') await this.flushFeed(s)
      else await this.flushGoals(s)
    }).catch(() => undefined)
  }
  private queue(s: Session, channel: Channel, run: () => Promise<void>): Promise<void> {
    const task = s.queue[channel].then(async () => {
      this.check(s)
      try { await run() } catch (error) {
        if (this.current(s) && error instanceof RelayError) {
          if (error.status === 404) {
            delete s[channel]
            s.unsupported.add(channel)
            this.host.changed()
          } else if (error.status === 409) {
            // Refresh the view only. In particular, never replay an approval.
            await this.pull(s, channel, true).catch(() => undefined)
          }
        }
        throw error
      }
    })
    s.queue[channel] = task.catch(() => undefined)
    return task
  }
  private async exchange(s: Session, query: RoomRequest): Promise<Record<string, unknown>> {
    this.check(s)
    const body = await s.auth.request(query)
    this.check(s)
    if (!object(body) || !integer(body.cursor)) return invalid()
    return body
  }
  private async pull(s: Session, channel: Channel, force = false): Promise<void> {
    const since = force ? undefined : s[channel]?.cursor
    const data = await this.exchange(s, { path: channel, method: 'GET', ...(since !== undefined ? { since } : {}) })
    this.check(s)
    await this.receive(s, channel, data)
  }
  private async receive(s: Session, channel: Channel, data: unknown): Promise<void> {
    if (!validSnapshot(data, channel) || data.account_id !== s.auth.accountId) return invalid()
    const old = s[channel]
    if (data.unchanged) {
      if (!old || old.epoch !== data.epoch || old.cursor !== data.cursor || old.enabled !== data.enabled) return invalid()
      return
    }
    s.unsupported.delete(channel)
    let dirty = false
    if (channel === 'feed' && 'entries' in data) {
      s.feed = data
      if (s.ledger.feed?.epoch !== data.epoch || s.ledger.feed.enabled !== data.enabled) {
        s.ledger.feed = { epoch: data.epoch, enabled: data.enabled, deletes: [] }
        dirty = true
      }
      const removed = new Set(data.entries.filter(r => r.deleted && r.device === s.auth.device).map(r => r.id))
      if (removed.size) {
        const feed = this.host.local().feed
        const keep = feed.posts.filter(p => p.origin?.owner !== s.auth.key || p.origin.epoch !== data.epoch || !removed.has(p.id))
        if (keep.length !== feed.posts.length) { feed.posts = keep; dirty = true }
      }
    } else if (channel === 'goals' && 'goals' in data) {
      s.goals = data
      if (s.ledger.goals?.epoch !== data.epoch || (!data.enabled && (s.ledger.goals.sharing || s.ledger.goals.stopping))) {
        s.ledger.goals = { epoch: data.epoch, sharing: false }
        dirty = true
      }
    } else return invalid()
    if (old?.cursor === data.cursor && old.enabled === data.enabled && old.epoch === data.epoch && !dirty) return
    s.rev[channel]++
    if (dirty) await this.host.save()
    else this.host.changed()
  }

  private async flushFeed(s: Session): Promise<void> {
    this.check(s)
    const ledger = s.ledger.feed
    if (!s.feed?.enabled || !ledger?.enabled || ledger.epoch !== s.feed.epoch) return
    if (ledger.stopping) {
      const data = await this.exchange(s, { path: 'feed', method: 'PUT', body: { enabled: false, epoch: ledger.epoch } })
      this.check(s)
      await this.receive(s, 'feed', data)
      return
    }
    const { epoch } = ledger
    const deletes = ledger.deletes.slice()
    const posts = this.host.local().feed.posts.filter(p => p.origin?.owner === s.auth.key && p.origin.epoch === epoch &&
      !p.origin.sent && !p.preparation && !p.goalId && id(p.id) && p.body.trim()).reverse()
    if (!deletes.length && !posts.length) return
    const entries: unknown[] = [...deletes]
    for (const post of posts) {
      const cid = post.origin?.sessionId && s.auth.cid(post.origin.sessionId)
      entries.push({ id: post.id, kind: 'post', title: bytes(post.title, 512), text: bytes(post.body, 16_384),
        created_at: Math.floor(post.at / 1000), quiet: false, ...(cid ? { cid } : {}) })
    }
    for (let from = 0; from < entries.length; from += 100) {
      if (ledger !== s.ledger.feed) return
      const ack = await this.exchange(s, { path: 'feed', method: 'POST', body: { epoch, entries: entries.slice(from, from + 100) } })
      if (typeof ack.changed !== 'boolean') return invalid()
    }
    await this.pull(s, 'feed')
    this.check(s)
    if (ledger !== s.ledger.feed) return
    // A later deletion may have arrived while these writes were in flight.
    ledger.deletes.splice(0, deletes.length)
    for (const post of posts) if (post.origin) post.origin.sent = true
    await this.host.save()
  }

  private plans(s: Session): Goal[] {
    if (!this.host.complete()) return invalid()
    const local = this.host.goals().filter(g => g.roomOwner === s.auth.key)
    if (local.length > 200 || new Set(local.map(g => g.id)).size !== local.length) return invalid()
    return local
  }
  private async flushGoals(s: Session): Promise<void> {
    this.check(s)
    const ledger = s.ledger.goals
    if (!s.goals?.enabled || !ledger || ledger.epoch !== s.goals.epoch || (!ledger.sharing && !ledger.stopping)) return
    const ours = new Map(s.goals.goals.filter(g => g.device === s.auth.device).map(g => [g.id, g]))
    if (ledger.sharing) {
      for (const remote of ours.values()) {
        if (!remote.decision || !remote.proposal) continue
        this.check(s)
        if (ledger !== s.ledger.goals) return
        const goal = this.plans(s).find(g => g.id === remote.id)
        // Apply only the proposal from this machine. Never put remote text into a local plan.
        if (goal?.proposal && samePlan(toPlan(goal), remote)) await this.host.resolve(goal, remote.decision)
      }
    }
    this.check(s)
    if (ledger !== s.ledger.goals) return
    const goals = ledger.sharing ? this.plans(s).map(toPlan) : []
    if (!ledger.stopping && goals.length === ours.size && goals.every(plan => {
      const row = ours.get(plan.id)
      return row && samePlan(plan, row)
    })) return
    const ack = await this.exchange(s, { method: 'PUT', path: 'goals', body: { epoch: ledger.epoch, cursor: s.goals.cursor, goals } })
    if (typeof ack.changed !== 'boolean') return invalid()
    await this.pull(s, 'goals')
    this.check(s)
    if (ledger.stopping && ledger === s.ledger.goals && !s.goals.goals.some(g => g.device === s.auth.device)) {
      delete ledger.stopping
      await this.host.save()
    }
  }

  async toggle(body: Record<string, unknown>): Promise<void> {
    const s = this.scoped(body)
    const { channel, enabled, epoch } = body
    if ((channel !== 'feed' && channel !== 'goals') || typeof enabled !== 'boolean' || s.ledger[channel]?.stopping) return changed()
    // Stop immediately, even with a refresh in flight. On reconnect the next
    // fresh snapshot either confirms the old epoch or supersedes the request.
    if (!enabled) {
      const current = s[channel]
      if (!current?.enabled || current.epoch !== epoch) return changed()
      if (channel === 'feed') {
        if (!s.ledger.feed?.enabled) return changed()
        s.ledger.feed = { ...s.ledger.feed, stopping: true }
      } else {
        if (!s.ledger.goals?.sharing) return changed()
        s.ledger.goals = { epoch, sharing: false, stopping: true }
      }
      s.rev[channel]++
      try { await this.host.save() } finally {
        if (this.current(s)) this.kick(channel)
      }
      return
    }
    return this.queue(s, channel, async () => {
      await this.pull(s, channel)
      this.check(s)
      if (!s[channel] || s[channel].epoch !== epoch || s.ledger[channel]?.stopping) return changed()
      if (channel === 'feed') {
        const data = await this.exchange(s, { path: 'feed', method: 'PUT', body: { enabled, epoch } })
        this.check(s)
        await this.receive(s, channel, data)
        return
      }
      const ledger = s.ledger.goals
      if (!ledger || !s.goals?.enabled) return changed()
      if (!this.host.complete()) return invalid()
      for (const goal of this.host.goals()) goal.roomOwner ||= s.auth.key
      this.plans(s).forEach(toPlan)
      s.ledger.goals = { epoch: ledger.epoch, sharing: true }
      try { await this.host.save() } catch (error) {
        s.ledger.goals = ledger
        this.host.changed()
        throw error
      }
      await this.flushGoals(s)
    })
  }
  async decide(body: Record<string, unknown>): Promise<void> {
    const s = this.scoped(body)
    return this.queue(s, 'goals', async () => {
      const { owner, id, seq, decision, epoch, proposal_id } = body
      const snapshot = s.goals
      const row = snapshot?.goals.find(g => g.device === owner && g.id === id)
      if (!snapshot?.enabled || snapshot.epoch !== epoch || !row?.proposal || row.proposal.id !== proposal_id ||
          row.seq !== seq || row.decision || row.device === s.auth.device || (decision !== 'accept' && decision !== 'reject')) return changed()
      const result = await this.exchange(s, { method: 'POST', path: 'goals/decision', body: { epoch, owner, id, seq, proposal_id, decision } })
      this.check(s)
      if (result.queued !== true) return invalid()
      row.decision = decision
      s.rev.goals++
      this.host.changed()
      this.kick('goals')
    })
  }
}
