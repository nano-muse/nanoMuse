// The hub client against a fake socket: hello with the key, welcome, calls and
// their results/events/errors, incoming calls answered, the device list,
// reconnect after a drop, and a refused key.
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { helloLlm, HubClient, HubError } from '../lib/hub.js'

const OPEN = 1

/** A socket the test drives: `sent` collects frames, `push` delivers frames, `drop` closes. */
class FakeSocket {
  constructor(url) {
    this.url = url
    this.readyState = 0
    this.sent = []
    this.listeners = { open: [], message: [], close: [], error: [] }
  }
  addEventListener(type, fn) {
    this.listeners[type].push(fn)
  }
  send(data) {
    this.sent.push(JSON.parse(data))
  }
  close(code = 1000, reason = '') {
    if (this.readyState === 3) return
    this.readyState = 3
    for (const fn of this.listeners.close) fn({ code, reason })
  }
  open() {
    this.readyState = OPEN
    for (const fn of this.listeners.open) fn({})
  }
  push(frame) {
    for (const fn of this.listeners.message) fn({ data: JSON.stringify(frame) })
  }
  drop(code = 1006, reason = '') {
    this.readyState = 3
    for (const fn of this.listeners.close) fn({ code, reason })
  }
}

const DEVICE = { id: 'pc-dsh-test', name: 'Desk', kind: 'computer', os: 'Linux', version: 'test', actions: ['info', 'notify'] }

function harness({ key = 'nm_test', pingMs = 100_000, handshakeMs, device = () => DEVICE } = {}) {
  const sockets = []
  const client = new HubClient({
    url: 'ws://relay/v1/hub',
    key: async () => key,
    device,
    socket: (url) => {
      const s = new FakeSocket(url)
      sockets.push(s)
      return s
    },
    backoffMs: { min: 5, max: 20 },
    pingMs,
    handshakeMs,
  })
  return { client, sockets }
}

const tick = () => new Promise((r) => setTimeout(r, 0))
const wait = (ms) => new Promise((r) => setTimeout(r, ms))

async function connected(h) {
  h.client.start()
  await tick()
  const s = h.sockets.at(-1)
  s.open()
  assert.deepEqual(s.sent[0], { type: 'hello', key: 'nm_test', device: DEVICE })
  s.push({ type: 'welcome', device_id: DEVICE.id, devices: [{ id: DEVICE.id, name: 'Desk', kind: 'computer', online: true }, { id: 'phone-1', name: 'Phone', kind: 'phone', online: true, controllable: true }], server: {} })
  assert.equal(h.client.connected, true)
  assert.equal(h.client.deviceId, DEVICE.id)
  return s
}

test('hello carries the key; welcome brings the device list', async () => {
  const h = harness()
  const s = await connected(h)
  assert.equal(h.client.devices.length, 2)
  assert.equal(h.client.find('phone')?.id, 'phone-1')
  assert.equal(h.client.find('PHONE')?.id, 'phone-1')
  assert.equal(h.client.find('')?.id, 'phone-1', 'the only other device')
  assert.equal(h.client.find('tablet'), undefined)
  h.client.stop()
  assert.equal(s.readyState, 3)
  assert.equal(h.client.connected, false)
})

test('a call resolves with the result body, sees events, and fails on an error frame', async () => {
  const h = harness()
  const s = await connected(h)
  const events = []
  const p = h.client.call('phone-1', 'task', { text: 'hi' }, { onEvent: (b) => events.push(b), timeoutMs: 1000 })
  const sent = s.sent.at(-1)
  assert.equal(sent.type, 'call')
  assert.equal(sent.to, 'phone-1')
  assert.equal(sent.action, 'task')
  s.push({ type: 'event', id: sent.id, body: { stage: 'tool', name: 'screen' } })
  s.push({ type: 'result', id: sent.id, ok: true, body: { text: 'done' } })
  assert.deepEqual(await p, { text: 'done' })
  assert.deepEqual(events, [{ stage: 'tool', name: 'screen' }])

  const p2 = h.client.call('phone-1', 'screen', {}, { timeoutMs: 1000 })
  const id2 = s.sent.at(-1).id
  s.push({ type: 'error', id: id2, code: 'device_offline', message: 'gone' })
  await assert.rejects(p2, (e) => e instanceof HubError && e.code === 'device_offline')

  const p3 = h.client.call('phone-1', 'shell', { command: 'ls' }, { timeoutMs: 1000 })
  const id3 = s.sent.at(-1).id
  s.push({ type: 'result', id: id3, ok: false, error: 'denied', message: 'no' })
  await assert.rejects(p3, (e) => e instanceof HubError && e.code === 'denied' && e.message === 'no')

  const p4 = h.client.call('phone-1', 'info', {}, { timeoutMs: 10 })
  await assert.rejects(p4, (e) => e instanceof HubError && e.code === 'timeout')

  // A caller may pick the id up front, so it can ask the device to `stop` that very call.
  const id5 = h.client.nextId()
  const p5 = h.client.call('phone-1', 'task', { text: 'later' }, { id: id5, timeoutMs: 1000 })
  assert.equal(s.sent.at(-1).id, id5)
  s.push({ type: 'result', id: id5, ok: true, body: { text: 'ok' } })
  assert.deepEqual(await p5, { text: 'ok' })
  h.client.stop()
})

test('an incoming call is answered by its handler; unknown actions are refused', async () => {
  const h = harness()
  const s = await connected(h)
  h.client.handle('notify', async (args, call) => {
    call.event({ stage: 'shown' })
    return { ok: true, text: args.text }
  })
  s.push({ type: 'call', id: 'c1', from: { id: 'phone-1', name: 'Phone', kind: 'phone' }, action: 'notify', args: { text: 'dinner' } })
  await tick()
  assert.deepEqual(s.sent.at(-2), { type: 'event', id: 'c1', body: { stage: 'shown' } })
  assert.deepEqual(s.sent.at(-1), { type: 'result', id: 'c1', ok: true, body: { ok: true, text: 'dinner' } })
  s.push({ type: 'call', id: 'c2', from: { id: 'phone-1', name: 'Phone', kind: 'phone' }, action: 'shell', args: {} })
  await tick()
  assert.equal(s.sent.at(-1).ok, false)
  assert.equal(s.sent.at(-1).error, 'unknown_action')
  h.client.stop()
})

const earlyCall = { type: 'call', id: 'early', action: 'notify', args: { text: 'hello' }, from: { id: 'phone-1' } }
const welcome = { type: 'welcome', device_id: DEVICE.id, devices: [] }

test('a legacy relay call waits for welcome on the same socket and runs once', async (t) => {
  const h = harness()
  t.after(() => h.client.stop())
  const seen = []
  h.client.handle('notify', async ({ text }) => {
    seen.push(text)
    return { shown: true }
  })
  h.client.start()
  await tick()
  const s = h.sockets[0]
  s.open()
  s.push(earlyCall)
  s.push(earlyCall)
  s.push({ ...earlyCall, id: 'next', args: { text: 'second' } })
  await tick()
  assert.deepEqual(seen, [])
  s.push(welcome)
  s.push(earlyCall)
  s.push(welcome)
  await tick()
  assert.deepEqual(seen, ['hello', 'second'])
  assert.deepEqual(s.sent.slice(1), ['early', 'next'].map((id) => ({ type: 'result', id, ok: true, body: { shown: true } })))
})

test('an early reply precedes a capability refresh on the same connection', async (t) => {
  let actions = DEVICE.actions
  const h = harness({ device: () => ({ ...DEVICE, actions }) })
  t.after(() => h.client.stop())
  const gate = Promise.withResolvers()
  h.client.handle('notify', () => gate.promise)
  h.client.start()
  await tick()
  const s = h.sockets[0]
  s.open()
  s.push(earlyCall)
  actions = [...actions, 'task']
  s.push(welcome)
  await tick()
  assert.equal(s.readyState, OPEN)
  gate.resolve({ shown: true })
  await tick()
  assert.deepEqual(s.sent.at(-1), { type: 'result', id: 'early', ok: true, body: { shown: true } })
  assert.equal(h.sockets.length, 2)
})

test('a delayed early handler cannot emit events or results on the replacement socket', async (t) => {
  const h = harness()
  t.after(() => h.client.stop())
  const gate = Promise.withResolvers()
  let count = 0
  h.client.handle('notify', async (_, call) => {
    count++
    await gate.promise
    call.event({ stage: 'done' })
    return { shown: true }
  })
  h.client.start()
  await tick()
  const s = h.sockets[0]
  s.open()
  s.push(earlyCall)
  s.push(welcome)
  h.client.restart()
  await tick()
  const next = h.sockets[1]
  next.open()
  next.push(welcome)
  gate.resolve()
  s.push({ ...earlyCall, id: 'stale' })
  await tick()
  assert.equal(count, 1)
  assert.deepEqual(next.sent.map((f) => f.type), ['hello'])
})

for (const reason of ['replaced', 'rejected', 'wrong identity', 'too many calls']) {
  test(`early calls are discarded on this and future connections when a handshake fails (${reason})`, async (t) => {
    const h = harness()
    t.after(() => h.client.stop())
    let count = 0
    h.client.handle('notify', async () => { count++; return {} })
    h.client.start()
    await tick()
    const s = h.sockets[0]
    s.open()
    s.push(earlyCall)
    if (reason === 'too many calls') {
      for (let n = 0; n < 32; n++) s.push({ ...earlyCall, id: String(n) })
      assert.equal(s.readyState, 3)
    }
    if (reason === 'rejected') s.push({ type: 'error', code: 'unauthorized' })
    if (reason !== 'replaced') s.push(reason === 'wrong identity' ? { ...welcome, device_id: 'other' } : welcome)
    h.client.restart()
    await tick()
    h.sockets[1].open()
    h.sockets[1].push(welcome)
    s.push(welcome)
    await tick()
    assert.equal(count, 0)
  })
}

test('a dropped socket reconnects; a refused key stops and reports', async () => {
  const h = harness()
  let states = 0
  let unauthorized = 0
  h.client.onState(() => states++)
  h.client.onUnauthorized(() => unauthorized++)
  const s = await connected(h)
  const pending = h.client.call('phone-1', 'info', {}, { timeoutMs: 1000 })
  s.drop(1006, 'network')
  await assert.rejects(pending, (e) => e instanceof HubError && e.code === 'disconnected')
  assert.equal(h.client.connected, false)
  await wait(30)
  assert.equal(h.sockets.length, 2, 'a new socket was opened')
  const s2 = h.sockets[1]
  s2.open()
  s2.push({ type: 'welcome', device_id: DEVICE.id, devices: [] })
  assert.equal(h.client.connected, true)
  s2.drop(4001, 'bad key')
  await tick()
  assert.equal(unauthorized, 1)
  assert.equal(h.client.connected, false)
  await wait(30)
  assert.equal(h.sockets.length, 2, 'no reconnect after a refused key')
  assert.ok(states >= 3)
})

test('a dropped connection invalidates the live roster before listeners see it', async () => {
  const h = harness()
  const first = await connected(h)
  const seen = []
  h.client.onState(() => seen.push([h.client.connected, h.client.lastError, h.client.devices.some((d) => d.online)]))
  first.drop(1006, 'network')
  assert.deepEqual(seen, [[false, 'network', false]])
  assert.equal(h.client.devices.length, 2, 'a draft can still show the device name')
  assert.equal(h.client.find('phone-1').online, false)
  first.push({ type: 'devices', devices: [{ id: 'ghost', online: true }] })
  assert.equal(h.client.find('ghost'), undefined)
  h.client.stop()
})

test('an unanswered upgrade or hello reconnects, then an old welcome cannot replace the new roster', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const h = harness({ handshakeMs: 100 })
  t.after(() => h.client.stop())
  h.client.start()
  await Promise.resolve()
  const first = h.sockets[0]
  t.mock.timers.tick(100)
  assert.equal(first.readyState, 3, 'the upgrade never completed')
  t.mock.timers.tick(5)
  await Promise.resolve()
  const next = h.sockets[1]
  next.open()
  next.push({ type: 'devices', devices: [{ id: 'ghost', online: true }] })
  assert.equal(h.client.devices.length, 0, 'do not trust a roster before welcome')
  t.mock.timers.tick(100)
  assert.equal(next.readyState, 3, 'no welcome after hello')
  t.mock.timers.tick(10)
  await Promise.resolve()
  const live = h.sockets[2]
  live.open()
  live.push({ type: 'welcome', device_id: DEVICE.id, devices: [{ id: 'phone-2', online: true }] })
  next.push({ type: 'welcome', devices: [] })
  t.mock.timers.tick(200)
  assert.equal(h.client.connected, true)
  assert.equal(h.client.devices[0].id, 'phone-2')
  assert.equal(h.client.lastError, undefined)
  assert.equal(h.sockets.length, 3, 'welcome cancelled the deadline')
})

test('a refused handshake reports the error even before the first welcome and does not retry', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const h = harness({ handshakeMs: 100 })
  t.after(() => h.client.stop())
  const errors = []
  h.client.onState(() => errors.push(h.client.lastError))
  h.client.start()
  await Promise.resolve()
  h.sockets[0].drop(4002, 'bad_device')
  t.mock.timers.tick(1000)
  await Promise.resolve()
  assert.deepEqual(errors, ['the relay refused this device'])
  assert.equal(h.sockets.length, 1)
})

test('without a key nothing connects until restart', async () => {
  let key
  const sockets = []
  const client = new HubClient({ url: 'ws://relay/v1/hub', key: async () => key, device: () => DEVICE, socket: (u) => { const s = new FakeSocket(u); sockets.push(s); return s }, backoffMs: { min: 5, max: 20 } })
  client.start()
  await tick()
  assert.equal(sockets.length, 0)
  key = 'nm_test'
  client.restart()
  await tick()
  assert.equal(sockets.length, 1)
  client.stop()
})

test('the sync frame carries the cursor and the device; the working frame (C9) reaches its listener as it came', async () => {
  const h = harness()
  const s = await connected(h)
  const syncs = []
  const rooms = []
  const working = []
  const offSync = h.client.onSync((cursor, from) => syncs.push([cursor, from]))
  const offRooms = h.client.onRoomSync(name => rooms.push(name))
  const offWorking = h.client.onWorking((frame) => working.push(frame))
  s.push({ type: 'sync', what: 'conversations', cursor: 42, from: 'phone-1' })
  s.push({ type: 'sync', what: 'feed', cursor: 81, from: 'phone-1' })
  s.push({ type: 'sync', what: 'goals', cursor: 94, from: 'phone-2' })
  offRooms()
  s.push({ type: 'sync', what: 'goals', cursor: 95, from: 'phone-2' })
  s.push({ type: 'sync', what: 'something-else', cursor: 43, from: 'phone-1' })
  s.push({ type: 'working', cid: 'c1', from: 'phone-1', device_name: 'Pixel 8', working: true, at: 1738000000 })
  s.push({ type: 'working', cid: 'c1', from: 'phone-1', device_name: 'Pixel 8', working: false, at: 1738000009 })
  s.push({ type: 'working', cid: 'c2' })
  assert.deepEqual(syncs, [[42, 'phone-1']])
  assert.deepEqual(rooms, ['feed', 'goals'])
  assert.deepEqual(working, [
    { cid: 'c1', from: 'phone-1', device_name: 'Pixel 8', working: true, at: 1738000000 },
    { cid: 'c1', from: 'phone-1', device_name: 'Pixel 8', working: false, at: 1738000009 },
    { cid: 'c2', from: '', device_name: '', working: false, at: 0 },
  ])
  offSync()
  offWorking()
  s.push({ type: 'working', cid: 'c3', from: 'phone-1', device_name: 'Pixel 8', working: true, at: 1 })
  assert.equal(working.length, 3)
  h.client.stop()
})

test('a restart while the key is still being read opens one socket, not two', async () => {
  // The key comes from the vault asynchronously; a sign-in's restart() landing in that
  // window used to leave the first attempt's socket open next to the new one.
  let release
  const gate = new Promise((r) => (release = r))
  const sockets = []
  const client = new HubClient({
    url: 'ws://relay/v1/hub',
    key: async () => {
      await gate
      return 'nm_test'
    },
    device: () => DEVICE,
    socket: (url) => {
      const s = new FakeSocket(url)
      sockets.push(s)
      return s
    },
    backoffMs: { min: 5, max: 20 },
    pingMs: 100_000,
  })
  client.start()
  await tick()
  client.restart()
  await tick()
  assert.equal(sockets.length, 0)
  release()
  await tick()
  await tick()
  assert.equal(sockets.length, 1, 'the attempt that lost the race opens nothing')
  client.stop()
})

test('a restart fails the calls in flight at once and is offline until the new welcome', async () => {
  const h = harness()
  const s1 = await connected(h)
  const states = []
  h.client.onState(() => states.push(h.client.connected))
  const inFlight = h.client.call('phone-1', 'info', {}, { timeoutMs: 60_000 })
  h.client.restart()
  await assert.rejects(inFlight, (e) => e instanceof HubError && e.code === 'disconnected')
  assert.equal(h.client.connected, false, 'not connected between the sockets')
  assert.deepEqual(states, [false])
  // a call made before the new socket is open is refused, not written into a closed socket
  await assert.rejects(h.client.call('phone-1', 'info', {}), (e) => e instanceof HubError && e.code === 'offline')
  await tick()
  const s2 = h.sockets.at(-1)
  assert.notEqual(s2, s1)
  assert.equal(s2.sent.length, 0, 'nothing is sent before the socket opens')
  s2.open()
  s2.push({ type: 'welcome', device_id: DEVICE.id, devices: [], server: {} })
  assert.equal(h.client.connected, true)
  assert.deepEqual(states, [false, true])
  h.client.stop()
})

test('hub_paused waits well beyond the normal back-off; a refused device stays closed without signing out', async () => {
  const h = harness()
  const s = await connected(h)
  s.drop(4003, 'hub_paused')
  assert.equal(h.client.lastError, 'the hub is paused on the relay')
  await wait(60)
  assert.equal(h.sockets.length, 1, 'no reconnect within the normal back-off')
  h.client.stop()

  const h2 = harness()
  let unauthorized = 0
  h2.client.onUnauthorized(() => (unauthorized += 1))
  const s2 = await connected(h2)
  s2.drop(4002, 'bad device')
  await wait(60)
  assert.equal(h2.sockets.length, 1, 'the same device again would be refused again')
  assert.equal(h2.client.lastError, 'the relay refused this device')
  assert.equal(unauthorized, 0, 'a refused device is not a refused key')
  h2.client.restart()
  await tick()
  assert.equal(h2.sockets.length, 2, 'a restart (a new sign-in, a rename) tries again')
  h2.client.stop()
})

test('a ping is sent on the interval; a relay that answers nothing for two pings is dropped and the client reconnects', async () => {
  const h = harness({ pingMs: 40 })
  const s = await connected(h)
  const states = []
  h.client.onState(() => states.push(h.client.connected))
  await wait(60)
  assert.equal(s.sent.filter((f) => f.type === 'ping').length, 1, 'the first ping went out')
  s.push({ type: 'pong' })
  await wait(40)
  assert.equal(s.sent.filter((f) => f.type === 'ping').length, 2, 'a pong keeps the socket; the second ping went out')
  assert.equal(h.client.connected, true)
  // nothing answers the second ping: a call made meanwhile fails when the socket is dropped
  const failed = h.client.call('phone-1', 'screen', {}, { timeoutMs: 5000 }).then(() => undefined, (e) => e)
  await wait(40)
  assert.equal(h.client.connected, false, 'two pings without a frame back: the link is dead')
  assert.equal(s.readyState, 3, 'the silent socket was closed by the client')
  assert.equal(h.client.lastError, 'the relay stopped answering')
  const e = await failed
  assert.ok(e instanceof HubError && e.code === 'disconnected', 'the call in flight failed at once')
  await wait(40)
  assert.equal(h.sockets.length, 2, 'the usual reconnect followed')
  const s2 = h.sockets.at(-1)
  s2.open()
  s2.push({ type: 'welcome', device_id: DEVICE.id, devices: [], server: {} })
  assert.equal(h.client.connected, true)
  assert.deepEqual(states, [false, true])
  h.client.stop()
})

test('hello names the model only as two plain ids; a key, a URL or a sentence is left out', () => {
  assert.deepEqual(helloLlm('cloud', 'Qwen/Qwen3.6-27B-FP8'), { provider: 'cloud', model: 'Qwen/Qwen3.6-27B-FP8' })
  assert.deepEqual(helloLlm('openrouter', 'anthropic/claude-sonnet-4.5:beta'), { provider: 'openrouter', model: 'anthropic/claude-sonnet-4.5:beta' })
  assert.equal(helloLlm('', 'gpt-5'), undefined)
  assert.equal(helloLlm('custom', ''), undefined)
  assert.equal(helloLlm('https://api.example.com/v1', 'gpt-5'), undefined)
  assert.equal(helloLlm('custom', 'sk-abcdefghijklmnopqrstuvwxyz0123456789 keep this secret'), undefined)
  assert.equal(helloLlm('custom', 'm'.repeat(81)), undefined)
})

test('a push goes out only once the relay lists event_push, and features are read again on every welcome', async () => {
  const h = harness()
  const s = await connected(h)
  const body = { stage: 'approval', approval_id: 'ap_1', any_device: true }
  assert.equal(h.client.push('*', body), false, 'a relay without the feature hears no push')
  assert.equal(s.sent.some((f) => f.type === 'event'), false)

  s.push({ type: 'welcome', device_id: DEVICE.id, devices: [], server: { features: ['event_push', 7] } })
  assert.deepEqual(h.client.features, ['event_push'])
  assert.equal(h.client.push('*', body), true)
  assert.deepEqual(s.sent.at(-1), { type: 'event', to: '*', body })

  h.client.stop()
  assert.equal(h.client.push('*', body), false, 'nothing is queued while the socket is down')
})

test('deferred capabilities becoming ready before open or welcome are re-announced without sign-out', async () => {
  let actions = ['notify', 'info']
  const h = harness({ device: () => ({ ...DEVICE, actions: [...actions] }) })
  h.client.start()
  await wait(10)
  assert.equal(h.sockets.length, 1)
  const s1 = h.sockets[0]
  // Capabilities arrive AFTER socket creation and BEFORE socket open (cold boot race).
  actions = ['notify', 'info', 'task', 'task.status']
  s1.open()
  assert.deepEqual(s1.sent[0].device.actions, ['notify', 'info', 'task', 'task.status'])
  // Now simulate another capability arriving BETWEEN open and welcome.
  actions = ['notify', 'info', 'task', 'task.status', 'stop']
  s1.push({ type: 'welcome', device_id: DEVICE.id, devices: [], server: {} })
  await wait(20)
  assert.equal(h.sockets.length, 2, 'welcome triggers immediate reconnect when actions changed during handshake')
  const s2 = h.sockets[1]
  s2.open()
  assert.deepEqual(s2.sent[0].device.actions, ['notify', 'info', 'task', 'task.status', 'stop'])
  h.client.stop()
})
