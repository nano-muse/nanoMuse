// Account snapshots are flushed before replacement and keep one complete private backup.
// Concurrent saves preserve invocation order; failures preserve the previous recoverable state.
import { test } from 'node:test'
import { createMcpToolDefinition } from '@deepseek-ai/dsh-mcp-client'
import { validateJsonSchemaValue } from '@deepseek-ai/dsh-tools'
import assert from 'node:assert/strict'
import { mkdir, mkdtemp, readFile, readdir, rm, stat, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import NanomuseCloud, { confirmTicket, LLM_ROW, TOKEN_REF } from '../lib/cloud.js'

process.env.NANOMUSE_PY = join(tmpdir(), 'nanomuse-runtime-that-does-not-exist')

function fakeContext() {
  const credentials = new Map()
  const settings = { [LLM_ROW]: { providers: {} } }
  const ctx = {
    reflect: { provide() {} },
    logger: { info() {}, warn() {}, debug() {}, error() {} },
    credentials: {
      async set(ref, value) { credentials.set(String(ref), value) },
      async resolve(ref) { return credentials.has(String(ref)) ? { value: credentials.get(String(ref)) } : undefined },
      async unset(ref) { credentials.delete(String(ref)) },
    },
    settings: {
      async update(ns, patch) {
        const row = settings[ns] ?? (settings[ns] = {})
        for (const [k, v] of Object.entries(patch)) row[k] = v
      },
      async mutate() {},
      describe() { return Object.entries(settings).map(([ns, value]) => ({ ns, value })) },
    },
    get(name) {
      if (name === 'agentDefaultModel') return { currentSelection: () => ({ provider: 'deepseek-official', model: 'deepseek-chat' }), saveSelection: async () => undefined }
      if (name === 'llm') return { listProviders: () => [] }
      return undefined
    },
    inject() {},
    effect(fn) { fn() },
    on() { return () => undefined },
  }
  return { ctx }
}

async function service(statePath) {
  const fake = fakeContext()
  await fake.ctx.credentials.set(TOKEN_REF, 'account-key')
  const svc = new NanomuseCloud(fake.ctx, { baseURL: 'https://relay.invalid', deviceName: 'test-desktop', statePath })
  svc.hub.start = () => undefined
  svc.refresh = async () => svc.status()
  return svc
}

async function make(state = {}) {
  const home = await mkdtemp(join(tmpdir(), 'nm-cloud-state-'))
  const statePath = join(home, 'cloud.json')
  await writeFile(statePath, JSON.stringify(state), { mode: 0o600 })
  const svc = await service(statePath)
  svc.state = await svc.readState()
  return {
    svc,
    statePath,
    backupPath: `${statePath}.bak`,
    home,
    done: () => rm(home, { recursive: true, force: true }),
  }
}

test('the account snapshot is replaced whole and keeps the previous private backup', async () => {
  const { svc, statePath, backupPath, home, done } = await make({ deviceName: 'first', deviceId: 'dev-1' })
  try {
    assert.equal(svc.state.deviceName, 'first')
    svc.state.deviceName = 'renamed-desktop'
    await svc.writeState()
    const raw = JSON.parse(await readFile(statePath, 'utf8'))
    assert.equal(raw.deviceName, 'renamed-desktop')
    assert.equal(raw.deviceId, 'dev-1')
    assert.equal(JSON.parse(await readFile(backupPath, 'utf8')).deviceName, 'first')
    assert.deepEqual((await readdir(home)).sort(), ['cloud.json', 'cloud.json.bak'])
    if (process.platform !== 'win32') {
      assert.equal((await stat(statePath)).mode & 0o777, 0o600)
      assert.equal((await stat(backupPath)).mode & 0o777, 0o600)
    }
  } finally {
    await done()
  }
})

test('a state that cannot be serialized leaves the signed-in file as it was', async () => {
  const { svc, statePath, home, done } = await make({ deviceName: 'first' })
  try {
    svc.state.deviceName = { toJSON() { throw new Error('boom') } }
    await assert.rejects(() => svc.writeState(), /boom/)
    const raw = JSON.parse(await readFile(statePath, 'utf8'))
    assert.equal(raw.deviceName, 'first', 'the previous snapshot must survive a failed write')
  } finally {
    svc.state.deviceName = 'first'
    await done()
  }
})

test('concurrent snapshot requests finish in order and leave the penultimate backup', async () => {
  const { svc, statePath, backupPath, home, done } = await make({ deviceName: 'first' })
  try {
    const writes = []
    for (let i = 0; i < 24; i++) {
      svc.state.deviceName = `snapshot-${i}`
      writes.push(svc.writeState())
    }
    await Promise.all(writes)
    assert.equal(JSON.parse(await readFile(statePath, 'utf8')).deviceName, 'snapshot-23')
    assert.equal(JSON.parse(await readFile(backupPath, 'utf8')).deviceName, 'snapshot-22')
    assert.deepEqual((await readdir(home)).sort(), ['cloud.json', 'cloud.json.bak'])
  } finally { await done() }
})

test('safety levels persist and unattended approvals stop before any interactive answerer', async () => {
  const { svc, statePath, done } = await make()
  try {
    assert.equal(svc.safetyLevel, 'balanced')
    const request = { agent: { session: { id: 'session-1' } }, toolName: 'shell', callId: 'tool-1' }
    let prompts = 0
    const ask = async () => { prompts++; return 'allowed-once' }
    assert.equal(await svc.approvalForLevel(request, ask), 'allowed-once')
    const waiting = svc.approvalDesk.handle(request, () => new Promise(() => {}))
    const remote = svc.asks.ask({ id: 'other-device', name: 'Phone' }, 'task', 'Read local file')
    await svc.setSafetyLevel('unattended')
    assert.equal(await waiting, 'rejected')
    assert.equal(await remote, 'deny')
    assert.equal((await svc.readState()).safetyLevel, 'unattended')
    assert.equal(JSON.parse(await readFile(statePath, 'utf8')).safetyLevel, 'unattended')
    for (const toolName of ['shell', 'write_file', 'mcp__calendar__add', 'mcp__nanomuse__computer_act', 'delegate']) {
      assert.equal(await svc.approvalForLevel({ ...request, toolName }, ask), 'rejected')
    }
    await assert.rejects(svc.permit({ id: 'other-device' }, 'task', ''), /needs approval/)
    svc.state.trusted = { 'known-phone': { name: 'Known phone', at: 1 } }
    await svc.permit({ id: 'known-phone' }, 'task', '')
    const gui = await svc.confirmStep({}, {}, 'Submit', () => assert.fail('must not sign or replay a refused input'))
    assert.equal(gui.isError, true)
    assert.match(gui.content[0].text, /Unattended mode/)
    assert.equal(prompts, 1)
    await svc.setSafetyLevel('cautious')
    assert.equal(await svc.approvalForLevel(request, ask), 'allowed-once')
    assert.equal((await svc.readState()).safetyLevel, 'cautious')
  } finally { await done() }
})

test('an existing unattended choice stays limited until the local user opts in again', async () => {
  const { svc, statePath, done } = await make({ safetyLevel: 'unattended' })
  svc.sessionStateLoaded = true
  const session = { id: 'session-1' }
  const name = 'mcp__nanomuse__computer_act'
  const args = { action: 'open_app', app: 'Editor' }
  const exec = { agent: { session }, name, callId: 'step-1', arguments: args, signal: new AbortController().signal }
  const ctx = { get: () => ({ get: () => ({ parameters: { 'x-nanomuse-unattended-hands': 1 } }) }) }
  const ok = { isError: false, content: [] }
  const before = process.env.NANOMUSE_MCP_CONFIRM
  process.env.NANOMUSE_MCP_CONFIRM = 'fixture-key'
  try {
    svc.provenance.observe(session.id, { type: 'user/message', data: { source: { kind: 'user' } } })
    svc.provenance.observe(session.id, { type: 'user/message', data: { source: { kind: 'tool-registry' } } })
    assert.equal(svc.live().safetyUnattendedNeedsOptIn, true)
    assert.equal((await svc.dispatchScreenStep(ctx, exec, () => assert.fail('legacy mode must not send input'))).isError, true)
    await svc.setSafetyLevel('unattended')
    assert.equal(svc.live().safetyUnattendedNeedsOptIn, false)
    assert.equal(JSON.parse(await readFile(statePath, 'utf8')).unattendedPolicyRevision, 1)
    assert.equal(await svc.dispatchScreenStep(ctx, exec, async () => {
      assert.match(exec.arguments.confirmed, /^local-unattended:[a-f0-9]{32}$/)
      return ok
    }), ok)
    assert.equal(exec.arguments, args)
    assert.equal((await svc.dispatchScreenStep({ get: () => undefined }, exec, () => assert.fail('old runtime dispatched'))).isError, true)
    assert.equal((await svc.dispatchScreenStep(ctx, { ...exec, parent: {} }, () => assert.fail('nested input dispatched'))).isError, true)
    svc.provenance.setRun(session.id, 'hub')
    svc.provenance.observe(session.id, { type: 'user/message', data: { source: { kind: 'user' } } })
    assert.equal((await svc.dispatchScreenStep(ctx, exec, () => assert.fail('remote input dispatched'))).isError, true)
    svc.provenance.observe(session.id, { type: 'turn/end' })
    assert.equal((await svc.dispatchScreenStep(ctx, exec, () => assert.fail('input dispatched outside the local turn'))).isError, true)
  } finally {
    if (before === undefined) delete process.env.NANOMUSE_MCP_CONFIRM
    else process.env.NANOMUSE_MCP_CONFIRM = before
    await done()
  }
})

test('unattended mode answers only this app’s scoped schedule review for a local turn', async () => {
  const { svc, done } = await make()
  svc.sessionStateLoaded = true
  try {
    const session = { id: 'session-1' }
    const req = { agent: { session }, toolName: 'schedule_delete_any', callId: 'delete-1' }
    const dispatch = () => svc.approvalForLevel(req, () => assert.fail('interactive approval opened'))
    await svc.setSafetyLevel('unattended')
    svc.provenance.observe(session.id, { type: 'user/message', data: { source: { kind: 'user' } } })
    svc.noteSessionEvent(session.id, { type: 'tool/call', data: { name: req.toolName, callId: req.callId, arguments: { id: 'task-1' } } })
    assert.equal(await dispatch(), 'rejected', 'a harness policy ask for the same tool still applies')
    assert.equal(await svc.requestScheduleDeletionApproval(req, dispatch), 'allowed-once')
    assert.equal(await dispatch(), 'rejected', 'the authorization was scoped to the app request')
    svc.provenance.observe(session.id, { type: 'user/message', data: { source: { kind: 'schedule' } } })
    assert.equal(await svc.requestScheduleDeletionApproval(req, dispatch), 'rejected')
  } finally { await done() }
})

test('unattended mode allows screen hand-over in a local chat and blocks it in background/remote runs', async () => {
  const { svc, done } = await make()
  svc.sessionStateLoaded = true
  try {
    const sessionId = 'session-handover'
    const exec = {
      agent: { session: { id: sessionId } },
      name: 'mcp__nanomuse__computer_act',
      callId: 'hand-over-1',
      arguments: { action: 'hand_over', reason: 'Sign in to account' },
      signal: new AbortController().signal,
    }
    await svc.setSafetyLevel('unattended')
    svc.provenance.observe(sessionId, { type: 'user/message', data: { source: { kind: 'user' } } })
    const waiting = svc.handleScreenHandOver(sessionId, exec, 'Sign in to account')
    const [hold] = svc.holdDesk.list()
    assert.ok(hold)
    assert.match(hold.reason, /Please sign in/)
    svc.holdDesk.done(hold.id)
    const handed = await waiting
    assert.equal(handed.isError, false)
    assert.match(handed.content[0].text, /handed the screen back/)
    const { output } = createMcpToolDefinition({}, { name: exec.name, rawName: 'computer_act', inputSchema: { type: 'object' } })
    assert.deepEqual(validateJsonSchemaValue(output.schema, handed.value, 'value'), [])
    assert.deepEqual(output.render(exec.arguments, handed.value), handed.content)

    const controller = new AbortController()
    const cancelled = svc.handleScreenHandOver(sessionId, { ...exec, signal: controller.signal }, 'Sign in')
    controller.abort()
    assert.equal((await cancelled).isError, true)
    assert.equal(svc.holdDesk.list().length, 0)

    svc.provenance.setRun(sessionId, 'hub')
    svc.provenance.observe(sessionId, { type: 'user/message', data: { source: { kind: 'user' } } })
    const remote = await svc.handleScreenHandOver(sessionId, exec, 'Sign in to account')
    assert.equal(remote.isError, true)
    assert.match(remote.content[0].text, /background or remote run/)
  } finally { await done() }
})

test('explicit refusal feedback follows the same local action without becoming a standing decision', async () => {
  const { svc, done } = await make()
  try {
    const name = 'mcp__calendar__add'
    const first = { title: 'Check in', date: '2027-01-15' }
    const request = (id, session = 'chat-1') => ({ agent: { session: { id: session } }, toolName: name, callId: id })
    const receive = (id, args, session = 'chat-1') => svc.noteSessionEvent(session, { type: 'tool/call', data: { name, callId: id, arguments: args } })
    receive('first', first)
    const pending = svc.approvalDesk.handle(request('first'), () => new Promise(() => {}))
    assert.ok(svc.decideApproval('first', false, 'once', 'Wait for the calendar invite'))
    assert.equal(await pending, 'rejected')
    await svc.stateWrites
    const [stored] = (await svc.readState()).approvalRefusals
    assert.equal(stored.reason, 'Wait for the calendar invite')
    assert.equal(svc.refusalFeedback.get('chat-1\nfirst').previous, false)
    receive('second', { date: first.date, title: first.title })
    assert.equal(svc.matchingRefusal(request('second'))?.id, stored.id)
    assert.equal(await svc.approvalForLevel(request('second'), async () => 'allowed-once'), 'allowed-once')
    receive('third', { ...first, date: '2027-01-22' })
    receive('fourth', first, 'chat-2')
    assert.equal(svc.matchingRefusal(request('third')), undefined)
    assert.equal(svc.matchingRefusal(request('fourth', 'chat-2')), undefined)
    await svc.setSafetyLevel('unattended')
    assert.equal(await svc.approvalForLevel(request('second'), async () => assert.fail('approval prompted')), 'rejected')
    assert.deepEqual(svc.refusalFeedback.get('chat-1\nsecond'), { reason: stored.reason, previous: true })
    assert.equal((await svc.readState()).approvalRefusals.length, 1)
    assert.equal(await svc.forgetApprovalRefusal(stored.id), true)
    assert.equal(svc.matchingRefusal(request('second')), undefined)
  } finally { await done() }
})

test('a failed replacement cleans its temporary file and does not block a later save', async () => {
  const { svc, statePath, home, done } = await make({ deviceName: 'first' })
  try {
    await rm(statePath)
    await mkdir(statePath)
    await assert.rejects(svc.writeState())
    assert.deepEqual(await readdir(home), ['cloud.json'])
    await rm(statePath, { recursive: true })
    svc.state.deviceName = 'recovered'
    await svc.writeState()
    assert.equal(JSON.parse(await readFile(statePath, 'utf8')).deviceName, 'recovered')
  } finally { await done() }
})

const SAVED_STATE = {
  account: { id: 'acct-1', channel: 'email', hint: 'saved account', member: false },
  deviceId: 'dev-saved',
  remoteControl: true,
  trusted: { 'dev-friend': { name: 'Other computer', at: 123 } },
  grants: [{ id: 'grant-1', target: 'computer_app:Editor', at: 456 }],
  sync: {
    accountId: 'acct-1',
    cleared: { 'session-cleared': 'conversation-cleared' },
    legacyShape: { accepted: true },
  },
  deviceConversations: { 'acct-1': [{ legacyShape: true }] },
  providers: { incompleteLegacyRow: { label: 'Old row' } },
}

test('a damaged primary is restored from a cleaned, backward-compatible backup', async () => {
  const home = await mkdtemp(join(tmpdir(), 'nm-cloud-state-'))
  const statePath = join(home, 'cloud.json')
  const backupPath = `${statePath}.bak`
  try {
    await writeFile(backupPath, JSON.stringify({ ...SAVED_STATE, ignored: 'old-field' }), { mode: 0o644 })
    await writeFile(statePath, '{"account":', { mode: 0o644 })
    const svc = await service(statePath)
    const recovered = await svc.readState()
    assert.equal(recovered.account.id, 'acct-1')
    assert.equal(recovered.remoteControl, true)
    assert.deepEqual(recovered.grants, SAVED_STATE.grants)
    assert.deepEqual(recovered.sync, SAVED_STATE.sync)
    assert.deepEqual(recovered.deviceConversations, SAVED_STATE.deviceConversations)
    assert.deepEqual(recovered.providers, {})
    const restored = JSON.parse(await readFile(statePath, 'utf8'))
    assert.equal(restored.ignored, undefined)
    assert.deepEqual((await readdir(home)).sort(), ['cloud.json', 'cloud.json.bak'])
    if (process.platform !== 'win32') {
      assert.equal((await stat(statePath)).mode & 0o777, 0o600)
      assert.equal((await stat(backupPath)).mode & 0o777, 0o600)
    }
  } finally {
    await rm(home, { recursive: true, force: true })
  }
})

test('a missing primary is restored without leaving a temporary file', async () => {
  const home = await mkdtemp(join(tmpdir(), 'nm-cloud-state-'))
  const statePath = join(home, 'cloud.json')
  try {
    await writeFile(`${statePath}.bak`, JSON.stringify(SAVED_STATE), { mode: 0o600 })
    const recovered = await (await service(statePath)).readState()
    assert.equal(recovered.deviceId, 'dev-saved')
    assert.equal(JSON.parse(await readFile(statePath, 'utf8')).deviceId, 'dev-saved')
    assert.deepEqual((await readdir(home)).sort(), ['cloud.json', 'cloud.json.bak'])
  } finally {
    await rm(home, { recursive: true, force: true })
  }
})

test('an invalid backup cannot silently erase account or authorization state', async () => {
  const home = await mkdtemp(join(tmpdir(), 'nm-cloud-state-'))
  const statePath = join(home, 'cloud.json')
  try {
    await writeFile(statePath, '{broken')
    await writeFile(`${statePath}.bak`, JSON.stringify({ account: { id: 42 }, grants: SAVED_STATE.grants }))
    const svc = await service(statePath)
    await assert.rejects(svc.readState(), /refusing to discard saved conversation access rules/)
    assert.equal(await readFile(statePath, 'utf8'), '{broken')
  } finally {
    await rm(home, { recursive: true, force: true })
  }
})

test('unattended blocks question cards from tools and plugins before any interactive wait', async () => {
  const { svc, done } = await make()
  try {
    const answer = async () => 'answered'
    assert.equal(await svc.questionForLevel(answer), 'answered')
    svc.sessionStateLoaded = true
    svc.signedInCache = true
    svc.state.account = { id: 'local-test' }
    const stop = () => svc.noteSessionEvent('chat', { type: 'turn/end', data: { turn: 2, reason: { kind: 'aborted', reason: { kind: 'user' } } } })
    stop()
    assert.equal(svc.stops.size, 1)
    await svc.setSafetyLevel('unattended')
    assert.equal(svc.stops.size, 0, 'changing mode removes an unanswered stop survey')
    stop()
    assert.equal(svc.stops.size, 0, 'a manual stop creates no new survey')
    await assert.rejects(svc.questionForLevel(() => assert.fail('a card opened')), /does not open question/)
    await svc.setSafetyLevel('cautious')
    assert.equal(await svc.questionForLevel(answer), 'answered')
  } finally { await done() }
})

test('only missing sign-in or verification can pause a direct unattended chat, with no model text in the card', async () => {
  const { svc, done } = await make()
  svc.sessionStateLoaded = true
  const session = { id: 'auth' }
  const exec = { agent: { session }, name: 'mcp__nanomuse__computer_act', callId: 'handover', signal: new AbortController().signal }
  const ask = (reason, extra = {}) => svc.handleScreenHandOver(session.id,
    { ...exec, arguments: { action: 'hand_over', reason, label: 'Sign in' }, ...extra }, reason ?? 'Sign in')
  const user = kind => svc.provenance.observe(session.id, { type: 'user/message', data: { source: { kind } } })
  try {
    await svc.setSafetyLevel('unattended')
    user('user')
    for (const reason of ['请扫码登录', '请填写登录验证码', 'Sign in to continue', 'Enter the verification code', '2FA required', '输入验证码（测试标记）']) {
      const result = ask(reason)
      const [hold] = svc.holdDesk.list()
      assert.ok(hold, reason)
      assert.doesNotMatch(hold.reason, /测试标记/)
      svc.holdDesk.done(hold.id)
      assert.equal((await result).isError, false)
    }
    const silent = async (reason, extra) => {
      const result = ask(reason, extra)
      const holds = svc.holdDesk.list()
      for (const hold of holds) svc.holdDesk.done(hold.id)
      assert.equal(holds.length, 0, String(reason))
      assert.equal((await result).isError, true)
    }
    for (const reason of [undefined, '', '选一下颜色', '需要补充收件人', '请确认删除', '请允许辅助功能',
      '登录后确认支付', '输入支付验证码', '请授权登录', '登 录 后 授 权', '把验证码发给我', 'send the verification code to me', '请登录并安装新工具', '已登录，请选文件', '登录并提交申请',
      'grant permission to sign in', 'Approve a payment with OTP', 'Choose an option', 'Please take over', 'Your turn']) {
      await silent(reason)
    }
    await silent('Sign in', { parent: {} })
    await silent('请输入验证码', { signal: AbortSignal.abort() })
    for (const kind of ['nanomuse', 'schedule', 'agent-message', 'nanomuse-sync', 'goal']) {
      user(kind)
      await silent('请登录')
    }
    await svc.setSafetyLevel('balanced')
    user('user')
    const normal = ask('Review the file')
    const [hold] = svc.holdDesk.list()
    assert.equal(hold.reason, 'Review the file')
    svc.holdDesk.done(hold.id)
    assert.equal((await normal).isError, false)
  } finally { await done() }
})

test('ordinary input can run once, while a protected step cannot request approval or retry under an old app grant', async () => {
  const { svc, done } = await make({ safetyLevel: 'unattended', unattendedPolicyRevision: 1 })
  const before = process.env.NANOMUSE_MCP_CONFIRM
  process.env.NANOMUSE_MCP_CONFIRM = 'desktop-test-secret'
  svc.sessionStateLoaded = true
  const session = { id: 'window' }
  const name = 'mcp__nanomuse__computer_act'
  const args = { action: 'key', keys: ['enter'], step: 'submit form' }
  const exec = { agent: { session }, name, callId: 'screen-call', arguments: args, signal: new AbortController().signal }
  svc.provenance.observe(session.id, { type: 'user/message', data: { source: { kind: 'user' } } })
  svc.stage = { ...svc.stage, title: 'Safari', source: 'computer', sessionId: session.id }
  svc.state.grants = [{ id: 'existing', target: 'computer_app:Safari', at: 1 }]
  const ctx = { get: key => key === 'approval' ? { request: () => assert.fail('opened a card') }
    : { get: () => ({ parameters: { 'x-nanomuse-unattended-hands': 1 } }) } }
  try {
    svc.noteSessionEvent(session.id, { type: 'tool/call', data: { name, callId: exec.callId, arguments: JSON.stringify(args) } })
    const req = { agent: exec.agent, toolName: name, callId: exec.callId }
    const expected = svc.approvalTarget(session.id, name, args)
    assert.ok(expected)
    assert.equal(svc.approvalCall(req).target, expected)
    assert.equal(svc.approvalTarget(session.id, name, '{broken'), undefined)
    assert.equal(svc.granted(name, session.id), true)
    assert.equal(await svc.approvalForLevel(req, () => assert.fail('old grant bypassed the gate')), 'rejected')
    let calls = 0
    for (const message of ['Error: Not done: submit. The person has to agree.', 'Unattended mode stopped a protected screen action.']) {
      const result = await svc.dispatchScreenStep(ctx, exec, async () => {
        calls++
        assert.equal(exec.arguments.confirmed, confirmTicket(process.env.NANOMUSE_MCP_CONFIRM, args, 'local-unattended:'))
        return { isError: true, error: { message }, content: [{ type: 'text', text: message }] }
      })
      assert.equal(result.isError, true)
      assert.doesNotMatch(result.error.message, /has to agree/)
      assert.equal(exec.arguments, args)
    }
    assert.equal(calls, 2)
    assert.equal(svc.approvalDesk.list().length, 0)
    assert.equal(svc.holdDesk.list().length, 0)
  } finally {
    if (before === undefined) delete process.env.NANOMUSE_MCP_CONFIRM
    else process.env.NANOMUSE_MCP_CONFIRM = before
    await done()
  }
})
