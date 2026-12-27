import { test } from 'node:test'
import assert from 'node:assert/strict'
import { Relay } from '../lib/relay.js'
import { inheritCloudCapacity } from '../lib/cloud-llm.js'
import { ownProviderRow } from '../lib/providers.js'
import { capacityDefaultsSource } from '../../desktop/scripts/capacity-defaults.mjs'
import { localModelsSource } from '../../desktop/scripts/local-models.mjs'
import { createRequire } from 'node:module'
import { readFile, writeFile, mkdtemp, rm, realpath } from 'node:fs/promises'
import { join, dirname, resolve, basename } from 'node:path'
import { pathToFileURL } from 'node:url'

test('relay capacities survive parsing and manual values win over defaults', async () => {
  const relay = new Relay('https://relay.invalid', async () => new Response(JSON.stringify({ data: [{
    id: 'test-chat', context_length: 98304, max_output_tokens: 4096,
  }] })))
  const models = await relay.models('test-key')
  assert.equal(models[0].contextWindow, 98304)
  assert.equal(models[0].maxTokens, 4096)
  const raw = { nanomuse: { models: [{ id: 'test-chat' }] }, own: { models: [{ id: 'test-chat' }] } }
  const effective = inheritCloudCapacity(raw, models)
  assert.equal(effective.nanomuse.models[0].contextWindow, 98304)
  assert.equal(effective.nanomuse.models[0].maxTokens, 4096)
  assert.equal(raw.nanomuse.models[0].contextWindow, undefined)
  assert.equal(effective.own, raw.own)
  const manual = { nanomuse: { models: [{ id: 'test-chat', contextWindow: 32000, maxTokens: 1024 }] } }
  assert.deepEqual(inheritCloudCapacity(manual, models).nanomuse.models, manual.nanomuse.models)
  const changed = [{ ...models[0], contextWindow: 65536, maxTokens: 8192 }]
  assert.equal(inheritCloudCapacity(raw, changed).nanomuse.models[0].contextWindow, 65536)
  assert.equal(inheritCloudCapacity(raw, changed).nanomuse.models[0].maxTokens, 8192)
  assert.equal(inheritCloudCapacity(raw, []).nanomuse.models[0].contextWindow, undefined)
})

async function stagedAdapter(t, getProviders, { capacityModels = () => [], credentials } = {}) {
  const require = createRequire(import.meta.url)
  const installed = await realpath(require.resolve('@deepseek-ai/dsh-llm-pi-ai'))
  // Keep Node's real peer-resolution ancestry, without modifying the installed module.
  const folder = await mkdtemp(join(dirname(installed), 'nanomuse-capacity-adapter-'))
  t.after(async () => {
    assert.equal(resolve(dirname(folder)), resolve(dirname(installed)))
    assert.ok(basename(folder).startsWith('nanomuse-capacity-adapter-'))
    await rm(folder, { recursive: true, force: true })
  })
  const source = await readFile(installed, 'utf8')
  await writeFile(join(folder, 'index.mjs'), localModelsSource(capacityDefaultsSource(source)))
  const { apply, Config } = await import(pathToFileURL(join(folder, 'index.mjs')).href)
  let adapter
  const cloud = { providerDefaults: (providers) => inheritCloudCapacity(providers, capacityModels()) }
  const ctx = {
    fiber: { entry: { options: { id: 'llm-pi-ai' } } },
    get: (key) => ({ nanomuseCloud: cloud, credentials })[key],
    inject() {}, on() {},
    llm: {
      registerConfigurableProviders() { return { replace() {} } },
      registerModelDiscovery() {},
      registerAdapter(_routes, registered) { adapter = registered; return { replace() {} } },
    },
  }
  apply(ctx, { ...Config({ providers: getProviders() }), providers: { get: getProviders } })
  return adapter
}

test('the staged adapter uses live server defaults without changing editable settings', async (t) => {
  let models = [{ id: 'test-chat', contextWindow: 98304, maxTokens: 4096 }]
  let raw = { nanomuse: { api: 'openai-completions', baseURL: 'https://relay.invalid/v1', models: [{ id: 'test-chat' }] } }
  const adapter = await stagedAdapter(t, () => raw, { capacityModels: () => models })
  let info = await adapter.resolveModel('nanomuse', 'test-chat')
  assert.equal(info.context.contextWindow, 98304)
  assert.equal(info.defaultMaxTokens, 4096)
  models = [{ ...models[0], contextWindow: 65536, maxTokens: 8192 }]
  info = await adapter.resolveModel('nanomuse', 'test-chat')
  assert.equal(info.context.contextWindow, 65536)
  assert.equal(info.defaultMaxTokens, 8192)
  raw = { nanomuse: { ...raw.nanomuse, models: [{ id: 'test-chat', contextWindow: 32000, maxTokens: 1024 }] } }
  info = await adapter.resolveModel('nanomuse', 'test-chat')
  assert.equal(info.context.contextWindow, 32000)
  assert.equal(info.defaultMaxTokens, 1024)
  raw = { nanomuse: { ...raw.nanomuse, models: [{ id: 'test-chat' }] } }
  assert.equal((await adapter.resolveModel('nanomuse', 'test-chat')).context.contextWindow, 65536)
  assert.equal(raw.nanomuse.models[0].contextWindow, undefined)
  models = []
  assert.equal((await adapter.resolveModel('nanomuse', 'test-chat')).context.contextWindow, 262144)
})

const localModel = 'qwen3:8b'
function localRow(id, baseURL) {
  return ownProviderRow({
    id, provider: id.startsWith('custom-') ? 'custom' : id, label: id, protocol: 'openai', baseURL, keyRef: '',
    models: [{ id: localModel, name: localModel, kind: 'chat', vision: false }],
  })
}

async function reply(adapter, provider) {
  const messages = [{ role: 'user', content: [{ type: 'text', text: 'Hello' }] }]
  return Array.fromAsync(adapter.stream({ provider, model: localModel, messages }))
}

test('local models stream without a key and respect stored credentials, key references and headers', async (t) => {
  const sent = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    const { model, stream } = JSON.parse(init.body)
    sent.push({ url: String(url), model, stream, auth: new Headers(init.headers).get('authorization') })
    return new Response([
      'data: {"choices":[{"index":0,"delta":{"content":"Hi"},"finish_reason":null}]}',
      'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}',
      'data: [DONE]', '',
    ].join('\n\n'), { headers: { 'content-type': 'text/event-stream' } })
  })
  const saved = {
    ollama: localRow('ollama', 'http://127.0.0.1:11434/v1'),
    'lm-studio': localRow('lm-studio', 'http://localhost:1234/v1'),
    vllm: localRow('vllm', 'http://127.0.0.1:8000/v1'),
    'custom-2': localRow('custom-2', 'http://127.0.0.1:8080/v1'),
  }
  const original = structuredClone(saved)
  let raw = saved
  let stored
  const credentials = {
    async readRecord() { return stored },
    async resolve(ref) { return String(ref) === 'NANOMUSE_KEY_OLLAMA' ? { value: 'fixture' } : undefined },
  }
  const adapter = await stagedAdapter(t, () => raw, { credentials })
  async function chat(provider) {
    const before = sent.length
    const chunks = await reply(adapter, provider)
    assert.deepEqual(chunks.at(-1)?.reason, { kind: 'stop' }, provider)
    assert.equal(chunks.find((chunk) => chunk.type === 'text-delta')?.text, 'Hi')
    assert.equal(sent.length, before + 1)
    return sent.at(-1)
  }
  for (const [id, row] of Object.entries(saved)) {
    const request = await chat(id)
    assert.equal(request.url, `${row.baseURL}/chat/completions`)
    assert.equal(request.model, localModel)
    assert.equal(request.stream, true)
  }
  stored = { kind: 'api-key', key: 'stored-fixture' }
  assert.equal((await chat('ollama')).auth, 'Bearer stored-fixture')
  raw = { ...saved, ollama: { ...saved.ollama, apiKeyEnv: 'NANOMUSE_KEY_OLLAMA' } }
  assert.equal((await chat('ollama')).auth, 'Bearer fixture')
  stored = undefined
  const headers = { ...saved.ollama.headers, authorization: 'Bearer configured' }
  raw = { ...saved, ollama: { ...saved.ollama, headers } }
  assert.equal((await chat('ollama')).auth, 'Bearer configured')
  assert.deepEqual(saved, original)
})

test('keyless local chat support does not authorize remote custom, the Cloud loopback or Responses', async (t) => {
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response(null, { status: 401 }))
  const raw = {
    custom: localRow('custom', 'https://remote.invalid/v1'),
    nanomuse: localRow('nanomuse', 'http://127.0.0.1:9000/v1'),
    ollama: { ...localRow('ollama', 'http://127.0.0.1:11434/v1'), api: 'openai-responses' },
  }
  const adapter = await stagedAdapter(t, () => raw)
  for (const provider of Object.keys(raw)) {
    const chunks = await reply(adapter, provider)
    assert.equal(chunks.at(-1)?.reason.kind, 'error', provider)
    assert.equal(fetch.mock.callCount(), 0, provider)
  }
})

test('invalid and absent wire capacities leave the existing adapter fallback alone', async () => {
  for (const value of [undefined, null, true, 0, -1, 1.5, '8192', 2147483648]) {
    const relay = new Relay('https://relay.invalid', async () => new Response(JSON.stringify({
      data: [{ id: 'test-chat', context_length: value, max_output_tokens: value }],
    })))
    const [model] = await relay.models('test-key')
    assert.equal(model.contextWindow, undefined)
    assert.equal(model.maxTokens, undefined)
  }
})
