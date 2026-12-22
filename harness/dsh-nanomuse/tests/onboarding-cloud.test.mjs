import { test, before, after } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { build } from 'esbuild'

let dir, bundle
before(async () => {
  dir = await mkdtemp(join(tmpdir(), 'nm-onboarding-cloud-'))
  await build({
    stdin: {
      contents: `import { createElement as h } from 'react'
        import { renderToStaticMarkup } from 'react-dom/server'
        import { CloudChannelCard, WaysOnRows } from './src/client/OwnKey.tsx'
        import { en } from './src/client/locales.ts'
        import catalogue from './assets/providers.json'
        export { prefillEmptyComposer } from './src/client/composer.ts'
        export { chatWorkspace, chatNavigation, hasChatDraft } from './src/client/new-chat.ts'
        export function render(signedIn) {
          return renderToStaticMarkup(h(CloudChannelCard, { t: key => en[key], signedIn, onSignIn() {}, onChoose() {} }))
        }
        export function renderProviders(groups) {
          const view = {
            region: 'global', catalogue: catalogue.providers, configured: [], capabilities: [],
            cloud: { signedIn: false, capabilities: [] },
            chatgpt: { signedIn: false, runtime: true, proxy: false, login: { status: 'idle' } },
            chat: {}, hands: {},
          }
          return renderToStaticMarkup(h(WaysOnRows, { t: key => en[key], view, groups, onChanged() {} }))
        }`,
      resolveDir: fileURLToPath(new URL('..', import.meta.url)), loader: 'js',
    },
    outfile: join(dir, 'test.mjs'), format: 'esm', platform: 'node', bundle: true,
    logLevel: 'silent', define: { 'process.env.NODE_ENV': '"production"' },
    banner: { js: "import { createRequire as __nmCreateRequire } from 'node:module'; const require = __nmCreateRequire(import.meta.url);" },
  })
  bundle = await import(pathToFileURL(join(dir, 'test.mjs')).href)
})
after(async () => { if (dir) await rm(dir, { recursive: true, force: true }) })

test('new chats follow the visible workspace, including a phone conversation with no local turns', () => {
  const folders = { phase: 'ready', items: [
    { workspaceId: 'home', path: '/home', sessionIds: ['main'] },
    { workspaceId: 'work', path: '/project', sessionIds: ['received'] },
  ] }
  const sessions = { phase: 'ready', byId: {
    main: { id: 'main', retainedBy: {}, blank: true },
    received: { id: 'received', retainedBy: { mainView: 1 }, blank: true },
  } }
  assert.equal(bundle.chatWorkspace(folders, sessions, 'main'), 'work')
  // When the workspace list lags behind the selected session, don't put the chat in home.
  folders.items[1].sessionIds = []
  assert.equal(bundle.chatWorkspace(folders, sessions, 'main'), undefined)
  sessions.byId.received.cwd = '/project'
  assert.equal(bundle.chatWorkspace(folders, sessions, 'main'), 'work')
  folders.items.pop()
  assert.equal(bundle.chatWorkspace(folders, sessions, 'main'), undefined)
  sessions.byId.received.retainedBy = {}
  assert.equal(bundle.chatWorkspace(folders, sessions, 'main'), 'home')
})

test('a new chat requested before the workspace loads does not cancel the initial selection', async () => {
  const events = []
  const chat = bundle.chatNavigation({
    begin: () => { events.push('interrupted startup'); return new AbortController().signal },
    create: () => { throw new Error('not ready') },
    error: (e) => events.push(e.message),
  })
  await chat.start()
  assert.deepEqual(events, ['not ready'])
})

test('a double click creates one chat and a later selection wins over pending access', async () => {
  const first = new AbortController()
  const next = new AbortController()
  const { promise, resolve } = Promise.withResolvers()
  const opened = []
  let created = 0
  const { start } = bundle.chatNavigation({
    begin: () => first.signal.aborted ? next.signal : first.signal,
    create: async () => `chat-${++created}`,
    access: (id) => id === 'chat-1' ? promise : Promise.resolve(),
    open: (id) => opened.push(id),
    error: assert.fail,
  })
  const pending = start()
  await start()
  assert.equal(created, 1)
  first.abort()
  await start()
  resolve()
  await pending
  assert.deepEqual(opened, ['chat-2'])
})

test('a refused conversation is never opened, and a later new chat is still possible', async () => {
  const events = []
  const ids = ['cleared', 'fresh']
  const { start } = bundle.chatNavigation({
    begin: () => new AbortController().signal,
    create: async () => ids.shift(),
    access: async (id) => { if (id === 'cleared') throw new Error('conversation cleared') },
    open: (id) => events.push(id),
    error: (err) => events.push(err.message),
  })
  await start()
  await start()
  assert.deepEqual(events, ['conversation cleared', 'fresh'])
})

test('a late access check cannot take the editor back from a new chat', async () => {
  let active
  const { promise, resolve } = Promise.withResolvers()
  const opened = []
  const chat = bundle.chatNavigation({
    begin: () => {
      active?.abort()
      active = new AbortController()
      return active.signal
    },
    create: async () => 'new',
    access: (id) => id === 'old' ? promise : Promise.resolve(),
    open: (id) => opened.push(id),
    error: assert.fail,
  })
  const old = chat.open('old')
  await Promise.resolve()
  await chat.start()
  resolve()
  await old
  assert.deepEqual(opened, ['new'])
})

test('side drafts are discoverable even if another saved record is damaged', (t) => {
  const drafts = new Map([
    ['dsh.conversation.side', JSON.stringify({ draft: 'unsent' })],
    ['dsh.conversation.empty', JSON.stringify({ draft: '' })],
    ['dsh.conversation.older', '{'],
  ])
  const previous = globalThis.window
  t.after(() => { globalThis.window = previous })
  globalThis.window = { localStorage: { getItem: key => drafts.get(key) } }
  assert.deepEqual(['side', 'empty', 'older', 'missing'].filter(bundle.hasChatDraft), ['side'])
})

test('Cloud shows ready only when signed in', () => {
  const signedOut = bundle.render(false)
  assert.doesNotMatch(signedOut, /nm-channel-ready|nm-model-channel-ready-badge/)
  assert.match(signedOut, />Sign in</)
  const signedIn = bundle.render(true)
  assert.match(signedIn, /nm-model-channel-ready-badge/)
  assert.match(signedIn, />Use this</)
})

test('OpenAI API keys remain available alongside subscription sign-in and in the keys-only panel', () => {
  assert.match(bundle.renderProviders(undefined), />OpenAI</)
  assert.match(bundle.renderProviders(['first', 'rest', 'local', 'custom']), />OpenAI</)
})

test('first-run prefill waits for its chat and preserves drafts', (t) => {
  let current = 'side'
  let composer = 'side'
  const target = (id) => id === 'main' && current === id
  let text = 'old chat draft'
  let inserted = null
  const pending = []
  const editable = {
    get textContent() { return text }, focus() {},
    closest() { return { dataset: { conversationSession: composer } } },
  }
  t.mock.method(globalThis, 'setTimeout', (fn) => { pending.push(fn); return 1 })
  const previousWindow = globalThis.window
  const previousDocument = globalThis.document
  globalThis.window = { setTimeout: globalThis.setTimeout, getSelection: () => null }
  globalThis.document = {
    querySelector: () => editable,
    execCommand: (_command, _ui, value) => { inserted = value; return true },
  }
  t.after(() => { globalThis.window = previousWindow; globalThis.document = previousDocument })
  bundle.prefillEmptyComposer('selected task', target)
  assert.equal(inserted, null)
  assert.equal(pending.length, 1)
  current = 'main'
  text = ''
  // Navigation can report the new session before its editor replaces the old one.
  pending.shift()()
  assert.equal(inserted, null)
  composer = 'main'
  pending.shift()()
  assert.equal(inserted, 'selected task')
  inserted = null
  text = 'saved main chat draft'
  bundle.prefillEmptyComposer('another task', target)
  assert.equal(inserted, null)
  current = 'side'
  text = ''
  bundle.prefillEmptyComposer('never navigated', target, 0)
  assert.equal(inserted, null)
  assert.equal(pending.length, 0)
})
