import assert from 'node:assert/strict'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import Rooms from '../lib/rooms.js'
import { RelayError } from '../lib/relay.js'

const key = 'a'.repeat(64), other = 'b'.repeat(64)
const goal = () => ({ id: 'book', roomOwner: key, title: 'Reading', status: 'tracking', description: 'Local context',
  sessionId: 'home', activity: [], steps: ['Choose'], progress: -1, summary: 'Only on this computer' })
const entry = (device, id = 'new') => ({ device, device_name: device, id, seq: 1, deleted: false, title: 'From the phone',
  kind: 'background', text: 'Quiet result', quiet: true, created_at: 1750000000 })
const shared = (plan, device = 'desk') => ({ ...structuredClone(plan), device, device_name: device, seq: 2, decision: '' })
function fixture(t) {
  const base = { account_id: 'first', epoch: 1, cursor: 1, unchanged: false }
  const data = { feed: { ...base, enabled: false, entries: [] }, goals: { ...base, enabled: true, goals: [] } }
  const requests = []
  const auth = {
    key, device: 'desk', generation: '1:1', accountId: 'first', cid: id => id === 'chat' ? 'synced' : undefined,
    async request(req) {
      requests.push(structuredClone(req))
      const { method, path, body } = req
      if (method === 'GET') return structuredClone(data[path])
      if (method === 'PUT' && path === 'feed') {
        Object.assign(data.feed, { enabled: body.enabled, epoch: data.feed.epoch + 1, cursor: data.feed.cursor + 1, entries: [] })
        return structuredClone(data.feed)
      }
      if (path === 'goals') {
        if (body.cursor !== data.goals.cursor) throw new RelayError(409, 'sync_reset', 'Stale goal list')
        data.goals.goals = body.goals.map(g => shared(g))
      }
      if (path === 'goals/decision') {
        const row = data.goals.goals.find(g => g.id === body.id && g.device === body.owner)
        if (row.seq !== body.seq) throw new RelayError(409, 'proposal_changed', 'Changed')
        row.decision = body.decision
        row.seq++
      }
      const channel = path === 'feed' ? data.feed : data.goals
      return { changed: true, queued: path === 'goals/decision', cursor: ++channel.cursor }
    },
  }
  const f = { data, auth, requests, current: auth, writes: () => requests.filter(req => req.method !== 'GET') }
  const ctx = { reflect: { provide() {} }, logger: { warn() {}, info() {} }, nanomuseCloud: {
    profile: { current: () => ({ name: 'Assistant' }) },
    roomOwner: sid => f.owners?.get(sid) ?? f.current?.key, roomAccess: () => f.current, isClearedSession: () => false,
  } }
  const rooms = new Rooms(ctx)
  rooms.store.lang = 'en'
  rooms.broadcast = () => {}
  rooms.save = async () => { f.saved = structuredClone(rooms.store) }
  t.after(() => rooms.sharing.stop())
  const sync = rooms.sharing
  async function drain() {
    for (let i = 0; i < 8; i++) {
      const { feed, goals } = sync.session.queue
      await Promise.all([feed, goals])
      if (feed === sync.session.queue.feed && goals === sync.session.queue.goals) return
    }
    assert.fail('Sync did not settle')
  }
  return Object.assign(f, { rooms, sync, drain,
    async connect() { sync.connect(); await drain() },
    async toggle(channel, enabled) { const view = sync.view(); await sync.toggle({ channel, enabled, scope: view.scope, epoch: view[channel].epoch }) },
  })
}

async function disk(t, f) {
  const dir = await mkdtemp(join(tmpdir(), 'nanomuse-rooms-'))
  const previous = process.env.DSH_HOME
  process.env.DSH_HOME = dir
  t.after(async () => {
    if (previous === undefined) delete process.env.DSH_HOME
    else process.env.DSH_HOME = previous
    await rm(dir, { recursive: true, force: true })
  })
  delete f.rooms.save
}

test('Feed shares only newly consented text, attaches its conversation id, then retires it on clear', async t => {
  const f = fixture(t)
  await f.connect()
  await f.rooms.addPost({ title: 'Before', body: 'Never upload' })
  await f.toggle('feed', true)
  const origin = { owner: key, epoch: 2 }
  f.rooms.store.feed.posts.push({ origin, id: 'prep', preparation: {}, body: 'Prepared' },
    { origin, id: 'due', goalId: 'book', body: 'A reminder' }, { origin: { owner: other, epoch: 2 }, id: 'secret', body: 'Other user' })
  const post = await f.rooms.addPost({ title: 'Now', body: 'New text', prompt: 'Local draft', image: 'https://example.org/pic' }, 'chat')
  await f.drain()
  const [toggle, send] = f.writes()
  assert.deepEqual(toggle.body, { enabled: true, epoch: 1 })
  assert.deepEqual(send.body, { epoch: 2, entries: [{ id: post.id, title: 'Now', text: 'New text', kind: 'post', quiet: false,
    created_at: Math.floor(post.at / 1000), cid: 'synced' }] })
  await f.rooms.clearActivity(['chat'])
  await f.drain()
  assert.deepEqual(f.writes().slice(2).map(req => req.body.entries), [[{ device: 'desk', id: post.id, deleted: true }]])
  await f.toggle('feed', false)
  await f.drain()
  assert.equal(f.data.feed.enabled, false)
  assert.equal(f.rooms.store.feed.posts.some(p => p.title === 'Before'), true)
})

test('Only the finished post leaves a Feed batch, not its job, chat, reading context or suggested follow-up', async t => {
  const f = fixture(t)
  f.data.feed.enabled = true
  f.rooms.store.feed.instructions = 'Private reading preferences'
  f.rooms.store.goals = [goal(), { ...goal(), roomOwner: other, id: 'hidden', title: 'Unrelated plan' }]
  f.rooms.store.feed.posts = [{ id: 'draft', title: 'Draft', body: 'Prepared', preparation: {}, liked: true }]
  await f.connect()
  f.rooms.run = async (_title, prompt) => {
    assert.match(prompt, /Private reading preferences/)
    assert.match(prompt, /Reading/)
    assert.doesNotMatch(prompt, /Unrelated plan|Draft/)
    return 'Private chat.\n```json\n[{"title":"Book","body":"Public review","prompt":"Private follow-up"}]\n```'
  }
  await f.rooms.refreshFeed()
  await f.drain()
  const [post] = f.rooms.localPosts
  assert.equal(post.prompt, 'Private follow-up')
  assert.deepEqual(f.writes().map(req => req.body), [{ epoch: 1, entries: [{
    id: post.id, kind: 'post', title: 'Book', text: 'Public review', quiet: false, created_at: Math.floor(post.at / 1000),
  }] }])
})

test('An offline Feed stop survives an unsuccessful retry and a restart without publishing more posts', async t => {
  const f = fixture(t)
  await disk(t, f)
  Object.assign(f.data.feed, { enabled: true, entries: [entry('phone')] })
  await f.connect()
  const request = f.auth.request
  f.auth.request = async () => { throw new Error('offline') }
  await f.rooms.addPost({ title: 'Not sent', body: 'Already queued' })
  await f.toggle('feed', false)
  await f.drain()
  assert.equal(f.sync.view().feed.on, false)
  assert.equal(f.sync.view().feed.pending, true)
  assert.deepEqual(f.sync.rows('feed', { scope: f.sync.view().scope }), [])
  const attempts = []
  f.auth.request = async req => {
    if (req.method === 'GET') return request(req)
    attempts.push(req.body)
    throw new RelayError(503, 'sync_paused', 'Unavailable')
  }
  const post = await f.rooms.addPost({ title: 'After stop', body: 'Keep here' })
  await f.drain()
  assert.equal(post.origin.epoch, undefined)
  assert.deepEqual(attempts, [{ enabled: false, epoch: 1 }])
  await assert.rejects(f.toggle('feed', true), { status: 409 })
  f.sync.stop()
  f.rooms.store = await f.rooms.read()
  f.auth.request = request
  await f.connect()
  assert.deepEqual(f.writes().map(req => req.body), [{ enabled: false, epoch: 1 }])
  assert.equal(f.sync.view().feed.pending, false)
  assert.equal(f.sync.view().feed.on, false)
  assert.equal(f.rooms.localPosts.length, 2)
})

test('Stopping Feed during a refresh prevents the pending upload and respects a newer epoch', async t => {
  const f = fixture(t)
  f.data.feed.enabled = true
  await f.connect()
  const request = f.auth.request, started = Promise.withResolvers(), response = Promise.withResolvers()
  f.auth.request = async req => {
    if (req.method !== 'GET') return request(req)
    started.resolve()
    return response.promise
  }
  await f.rooms.addPost({ title: 'During refresh', body: 'Keep here' })
  await started.promise
  await f.toggle('feed', false)
  f.auth.request = request
  Object.assign(f.data.feed, { epoch: 3, cursor: 3 })
  response.resolve(f.data.feed)
  await f.drain()
  assert.equal(f.writes().length, 0)
  assert.equal(f.sync.view().feed.epoch, 3)
  assert.equal(f.sync.view().feed.pending, false)
})

test('Feed distinguishes device ids, durably hides offline deletions and replays them only to the original account', async t => {
  const f = fixture(t)
  await disk(t, f)
  Object.assign(f.data.feed, { enabled: true, entries: [entry('phone'), entry('desk'), entry('tablet')] })
  await f.connect()
  const { scope } = f.sync.view()
  const visible = () => f.sync.rows('feed', { scope: f.sync.view().scope }).map(row => row.device)
  assert.deepEqual(visible(), ['phone', 'tablet'])
  const request = f.auth.request
  f.auth.request = async () => { throw new Error('offline') }
  await f.sync.remove({ scope, epoch: 1, device: 'phone', id: 'new' })
  await f.drain()
  assert.deepEqual(visible(), ['tablet'])
  f.sync.stop()
  f.rooms.store = await f.rooms.read()
  assert.ok(!JSON.stringify(f.rooms.store).includes('Quiet result'))
  f.auth.request = request
  await f.connect()
  assert.throws(() => f.sync.rows('feed', { scope }), { status: 409 })
  assert.deepEqual(f.writes().map(req => req.body), [{ epoch: 1, entries: [{ device: 'phone', id: 'new', deleted: true }] }])
  assert.equal(f.sync.view().feed.pending, false)
})

test('A new Feed epoch discards unsent entries; a source tombstone removes only the matching original', async t => {
  const f = fixture(t)
  f.data.feed.enabled = true
  await f.connect()
  const request = f.auth.request
  f.auth.request = async () => { throw new Error('offline') }
  const first = await f.rooms.addPost({ title: 'Before reset', body: 'Private' })
  await f.drain()
  Object.assign(f.data.feed, { epoch: 3, cursor: 4 })
  f.auth.request = request
  f.sync.kick('feed')
  await f.drain()
  assert.equal(f.writes().length, 0)
  const second = await f.rooms.addPost({ title: 'Later', body: 'New' })
  await f.drain()
  Object.assign(f.data.feed, { cursor: 8, entries: [first, second].map(({ id }) => ({ id, device: 'desk', device_name: 'Desk', seq: 8, deleted: true })) })
  f.sync.kick('feed')
  await f.drain()
  assert.deepEqual(f.rooms.store.feed.posts.map(p => p.id), [first.id])
})

test('Old relays and account-mismatched snapshots stay local, late responses cannot populate the new session', async t => {
  const f = fixture(t)
  const request = f.auth.request
  f.auth.request = async () => { throw new RelayError(404, 'not_found', 'Older relay') }
  await f.connect()
  await f.rooms.addPost({ title: 'Local', body: 'Text' })
  await f.drain()
  assert.equal(f.sync.view().feed, undefined)
  f.auth.request = request
  f.data.feed.account_id = 'somebody_else'
  f.sync.refresh()
  await f.drain()
  assert.equal(f.sync.view().feed, undefined)
  const received = Promise.withResolvers(), response = Promise.withResolvers()
  f.auth.request = () => { received.resolve(); return response.promise }
  f.sync.kick('feed')
  await received.promise
  const oldQueue = f.sync.session.queue.feed
  f.current = { ...f.auth, key: other, accountId: 'second', request }
  f.data.feed.account_id = f.data.goals.account_id = 'second'
  await f.connect()
  response.resolve({ ...f.data.feed, enabled: true, account_id: 'first', entries: [entry('phone')] })
  await oldQueue
  assert.deepEqual(f.sync.rows('feed', { scope: f.sync.view().scope }), [])
  assert.deepEqual(f.rooms.localPosts, [])
  assert.equal(f.writes().length, 0)
})

test('A second account cannot adopt the previous account’s goals or its unbound legacy sessions', async t => {
  const f = fixture(t)
  f.owners = new Map([['home', key], ['old-chat', key], ['second-chat', other]])
  f.rooms.store.goals = [goal(), { ...goal(), id: 'legacy', sessionId: 'old-chat', roomOwner: undefined }]
  await f.connect()
  await f.rooms.updateGoal('book', { proposal: { reason: 'New edition', steps: ['Borrow'] } })
  await f.drain()
  const { scope } = f.sync.view()
  f.current = { ...f.auth, key: other, generation: '2:1', accountId: 'second' }
  f.data.feed.account_id = f.data.goals.account_id = 'second'
  f.rooms.store.goals.push({ ...goal(), roomOwner: other, id: 'garden', title: 'Gardening', sessionId: 'second-chat' })
  await f.connect()
  assert.deepEqual(f.rooms.goals.map(g => g.id), ['garden'])
  await assert.rejects(f.sync.toggle({ scope, channel: 'goals', epoch: 1, enabled: true }), { status: 409 })
  await f.toggle('goals', true)
  assert.deepEqual(f.writes().map(req => req.body.goals.map(g => g.id)), [['garden']])
  assert.equal(f.rooms.store.goals[1].roomOwner, undefined)
})

test('Accepting a revision keeps the goal paused and only the public plan fields leave the desktop', async t => {
  const f = fixture(t)
  f.rooms.store.goals = [{ ...goal(), status: 'paused' }]
  await f.connect()
  await f.rooms.updateGoal('book', { proposal: { reason: 'New edition', steps: ['Borrow'] } })
  f.rooms.goals[0].proposal.localNotes = 'Private'
  await f.drain()
  await f.toggle('goals', true)
  const row = f.data.goals.goals[0]
  assert.equal(row.proposal.localNotes, undefined)
  Object.assign(f.data.goals, { goals: [{ ...row, decision: 'accept', seq: 3 }], cursor: 3 })
  f.sync.kick('goals')
  await f.drain()
  assert.deepEqual(f.rooms.goals[0].steps, ['Borrow'])
  assert.equal(f.rooms.goals[0].status, 'paused')
  assert.equal(f.data.goals.goals[0].status, 'paused')
  assert.equal(f.rooms.store.feed.posts.length, 0)
})

for (const decision of ['accept', 'reject']) test(`A phone can ${decision} only an unchanged plan on its source, once`, async t => {
  const f = fixture(t)
  f.rooms.store.goals = [goal(), { ...goal(), roomOwner: other, id: 'private' }]
  await f.connect()
  await f.rooms.updateGoal('book', { proposal: { reason: 'New edition', steps: ['Borrow', 'Read'] } })
  await f.drain()
  assert.equal(f.writes().length, 0)
  await f.toggle('goals', true)
  const published = f.writes()[0].body.goals
  assert.deepEqual(published, [{ id: 'book', title: 'Reading', status: 'active', steps: [{ title: 'Choose', status: 'pending' }],
    proposal: { id: f.rooms.goals[0].proposal.id, reason: 'New edition', steps: ['Borrow', 'Read'] } }])
  const queued = { ...f.data.goals.goals[0], decision, seq: 3 }
  for (const cursor of [3, 4]) {
    Object.assign(f.data.goals, { goals: [queued], cursor })
    f.sync.kick('goals')
    await f.drain()
    f.sync.stop()
    f.rooms.store = structuredClone(f.saved)
    await f.connect()
  }
  assert.deepEqual(f.rooms.goals[0].steps, decision === 'accept' ? ['Borrow', 'Read'] : ['Choose'])
  assert.equal(f.rooms.goals[0].activity.length, 1)
  assert.equal(f.writes().at(-1).body.goals[0].proposal, null)
  await f.toggle('goals', false)
  await f.drain()
  assert.deepEqual(f.writes().at(-1).body.goals, [])
  assert.equal(f.rooms.store.goals.length, 2)
})

test('A decision on an older plan is not applied after edits or relayed onto the changed steps', async t => {
  const f = fixture(t)
  f.rooms.store.goals = [goal()]
  await f.connect()
  await f.rooms.updateGoal('book', { proposal: { reason: 'Out of stock', steps: ['Order'] } })
  await f.toggle('goals', true)
  const old = f.data.goals.goals[0]
  f.rooms.store.goals[0].steps = ['Try another library']
  Object.assign(f.data.goals, { cursor: 3, goals: [{ ...old, decision: 'accept', seq: 3 }] })
  f.sync.kick('goals')
  await f.drain()
  assert.deepEqual(f.rooms.goals[0].steps, ['Try another library'])
  assert.equal(f.rooms.goals[0].activity.length, 0)
  assert.equal(f.writes().at(-1).body.goals[0].steps[0].title, 'Try another library')
  Object.assign(f.data.goals, { cursor: 4, epoch: 5, goals: [] })
  f.sync.kick('goals')
  await f.drain()
  assert.equal(f.sync.view().goals.on, false)
  assert.equal(f.writes().length, 2)
})

test('A concurrent goal change rejects the old snapshot, then a stop rechecks the cursor before clearing', async t => {
  const f = fixture(t)
  f.rooms.store.goals = [goal()]
  await f.connect()
  const request = f.auth.request
  f.auth.request = async req => {
    if (req.method === 'PUT') {
      f.auth.request = request
      f.data.goals.cursor = 3
    }
    return request(req)
  }
  await assert.rejects(f.toggle('goals', true), { status: 409 })
  assert.deepEqual(f.writes().map(req => req.body.cursor), [1])
  assert.deepEqual(f.data.goals.goals, [])
  await f.toggle('goals', false)
  await f.drain()
  assert.deepEqual(f.writes().slice(1).map(req => req.body), [{ epoch: 1, cursor: 3, goals: [] }])
  assert.equal(f.data.goals.cursor, 4)
  assert.equal(f.sync.view().goals.pending, false)
})

test('A shared goal never enters local reminders or schedules, a stale decision refreshes without a retry', async t => {
  const f = fixture(t)
  const row = shared({ id: 'book', title: 'Reading', status: 'active', steps: [],
    proposal: { id: 'revision', reason: 'Updated', steps: ['Take notes'] } }, 'phone')
  f.data.goals.goals = [row]
  await f.connect()
  const { scope } = f.sync.view()
  const decision = { owner: 'phone', proposal_id: 'revision', id: 'book', seq: 2, decision: 'accept', epoch: 1 }
  assert.deepEqual(f.rooms.goals, [])
  assert.deepEqual(f.sync.rows('goals', { scope }), [row])
  row.seq = ++f.data.goals.cursor + 1
  row.proposal = { ...row.proposal, id: 'newer', steps: ['Order'] }
  await assert.rejects(f.sync.decide({ scope, ...decision }), { status: 409 })
  await f.drain()
  assert.deepEqual(f.writes().map(req => req.body), [decision])
  assert.deepEqual(f.sync.rows('goals', { scope }), [row])
  const updated = { ...decision, seq: row.seq, decision: 'reject', proposal_id: 'newer' }
  await f.sync.decide({ scope, ...updated })
  await f.drain()
  assert.equal(f.sync.rows('goals', { scope })[0].decision, 'reject')
  await assert.rejects(f.sync.decide({ scope, ...updated, decision: 'accept' }), { status: 409 })
  assert.equal(f.writes().length, 2)
  assert.deepEqual(f.rooms.store.goals, [])
  assert.ok(!JSON.stringify(f.rooms.store).includes('Take notes'))
})

test('An incomplete goal file never replaces the remote snapshot, even on the next restart', async t => {
  const f = fixture(t)
  await disk(t, f)
  f.rooms.store.goals = [goal()]
  await f.connect()
  await f.toggle('goals', true)
  f.sync.stop()
  const broken = { ...f.rooms.store, goals: null }
  broken.sharing[key].feed = { enabled: true, epoch: 1, deletes: {} }
  await writeFile(f.rooms.path, JSON.stringify(broken))
  for (let i = 0; i < 2; i++) {
    f.rooms.store = await f.rooms.read()
    await f.connect()
    assert.equal(f.sync.view().goals.on, false)
    assert.equal(f.writes().length, 1)
    f.sync.stop()
  }
})

test('Turning sharing off offline persists across a restart and never publishes intervening changes', async t => {
  const f = fixture(t)
  await disk(t, f)
  f.rooms.store.goals = [goal()]
  await f.connect()
  await f.toggle('goals', true)
  const request = f.auth.request
  f.auth.request = async () => { throw new Error('offline') }
  await f.toggle('goals', false)
  await f.rooms.updateGoal('book', { title: 'No longer shared' })
  await f.drain()
  assert.equal(f.sync.view().goals.on, false)
  assert.equal(f.sync.view().goals.pending, true)
  f.sync.stop()
  f.auth.request = request
  f.rooms.store = await f.rooms.read()
  await f.connect()
  assert.deepEqual(f.writes().slice(1).map(req => req.body), [{ epoch: 1, cursor: 2, goals: [] }])
  assert.equal(f.sync.view().goals.pending, false)
  assert.equal(f.rooms.goals[0].title, 'No longer shared')
})
