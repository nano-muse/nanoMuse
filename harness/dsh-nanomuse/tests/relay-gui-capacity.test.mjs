import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { createRequire, findPackageJSON } from 'node:module'
import { pathToFileURL } from 'node:url'
import { test } from 'node:test'
import { inheritCloudCapacity } from '../lib/cloud-llm.js'
import { Provenance } from '../lib/provenance.js'
import { Relay } from '../lib/relay.js'
import { RelayProxy } from '../lib/relay-proxy.js'
import { Trajectory } from '../lib/trajectory.js'

// Use the adapter's actual pi-ai dependency. No provider request leaves this process.
const require = createRequire(import.meta.url)
const manifestPath = findPackageJSON('@earendil-works/pi-ai', pathToFileURL(require.resolve('@deepseek-ai/dsh-llm-pi-ai')).href)
const manifest = JSON.parse(await readFile(manifestPath, 'utf8'))
// pi-ai exposes this entry for ESM imports only, so require.resolve cannot select it.
const apiEntry = manifest.exports['./api/*'].import.replace('*', 'openai-completions')
const { streamSimple } = await import(new URL(apiEntry, pathToFileURL(manifestPath)).href)
const pixel = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO5B9S8AAAAASUVORK5CYII='

test('the GUI trajectory and inherited output budget reach the relay together, while ordinary image chats have no hands route', async (t) => {
  const offered = { id: 'test-cloud-chat', context_length: 1_048_576, max_output_tokens: 131_072 }
  const relay = new Relay('https://relay.invalid', async () => Response.json({ data: [offered] }))
  const models = await relay.models('test-key')
  const effective = inheritCloudCapacity({ nanomuse: { models: [{ id: offered.id }] } }, models)
  const capacity = effective.nanomuse.models[0]
  const provenance = new Provenance()
  const trajectory = new Trajectory()
  provenance.hands((sessionId) => {
    const run = trajectory.view(sessionId).runs.findLast((item) => !item.endedAt)
    return run ? { id: `${run.id}.${run.startedAt.toString(36)}`, step: run.dropped + run.steps.length } : undefined
  })
  const received = []
  const proxy = new RelayProxy({
    origin: () => relay.origin,
    token: async () => 'test-key',
    device: () => 'test-desktop',
    claim: (body) => provenance.claim(body),
    fetchImpl: async (_url, options) => {
      const body = JSON.parse(Buffer.from(options.body).toString('utf8'))
      received.push({ body, headers: new Headers(options.headers) })
      const chunk = { id: 'test-reply', object: 'chat.completion.chunk', created: 1, model: body.model }
      return new Response([
        `data: ${JSON.stringify({ ...chunk, choices: [{ index: 0, delta: { content: 'Screen received.' }, finish_reason: null }] })}`,
        `data: ${JSON.stringify({ ...chunk, choices: [{ index: 0, delta: {}, finish_reason: 'stop' }] })}`,
        'data: [DONE]', '',
      ].join('\n\n'), { headers: { 'content-type': 'text/event-stream' } })
    },
  })
  await proxy.listen()
  t.after(() => proxy.close())
  const model = {
    ...capacity, name: 'Cloud chat', api: 'openai-completions', provider: 'nanomuse',
    baseUrl: proxy.openaiBase, input: ['text', 'image'], reasoning: false,
    cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
  }
  const context = { messages: [{ role: 'user', content: [
    { type: 'text', text: 'Describe the screen.' },
    { type: 'image', data: pixel, mimeType: 'image/png' },
  ], timestamp: 1 }] }
  const sessionId = 'test-conversation'
  provenance.observe(sessionId, { type: 'turn/start', data: { turn: 1 } })
  provenance.observe(sessionId, { type: 'step/start', data: { turn: 1, step: 2 } })
  trajectory.began(sessionId, 'screen-call')
  trajectory.frame(Buffer.from(pixel, 'base64'), 'image/png', { sessionId, callId: 'screen-call' })

  async function send(maxTokens) {
    const release = provenance.expect({ sessionId, model: model.id, messages: context.messages }, 'test-desktop')
    try {
      const stream = streamSimple(model, context, { apiKey: 'test-key', ...(maxTokens === undefined ? {} : { maxTokens }) })
      const events = []
      for await (const event of stream) events.push(event)
      assert.ok(events.some((event) => event.type === 'done'), 'the model stream must complete')
      assert.equal(events.some((event) => event.type === 'error'), false)
    } finally {
      release()
    }
  }

  await send()
  const gui = received[0]
  assert.equal(gui.body.model, offered.id, 'the relay owns selection of the final served model')
  assert.equal(gui.body.max_completion_tokens, offered.max_output_tokens, 'the budget comes from the live catalogue, not a hardcoded client GUI limit')
  assert.equal(gui.headers.get('x-nanomuse-conversation'), sessionId)
  assert.equal(gui.headers.get('x-nanomuse-trajectory'), provenance.headers(sessionId, 'test-desktop')['x-nanomuse-trajectory'])
  assert.equal(gui.headers.get('x-nanomuse-trajectory-step'), '1')
  assert.ok(gui.body.messages.some((message) => Array.isArray(message.content) && message.content.some((part) => part.type === 'image_url')))
  assert.equal(provenance.waiting, 0)

  await send(2048)
  assert.equal(received[1].body.max_completion_tokens, 2048, 'a smaller caller budget is retained')
  trajectory.turnEnded(sessionId)
  await send()
  assert.equal(received.length, 3)
  assert.equal(received[2].headers.has('x-nanomuse-trajectory'), false, 'a normal image chat must not be marked as a GUI call')
  assert.equal(received[2].body.model, offered.id)
  assert.equal(received[2].body.max_completion_tokens, offered.max_output_tokens)
})
