// The connectors' conversation with a remote MCP server: what a server's first
// answer means (open, a key, the authorization flow), the tool list it gives,
// and the switches applied to a `tools/list` answer in either framing.
import assert from 'node:assert/strict'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import NanomuseConnectors, { filterToolsList, listTools, parseChallenge, probeAuth, slug } from '../lib/connectors.js'

/** A throwaway MCP server: `mode` says how it lets a client in. */
async function serve(mode) {
  const server = createServer(async (req, res) => {
    const url = new URL(req.url, 'http://127.0.0.1')
    const base = `http://127.0.0.1:${server.address().port}`
    const json = (status, body, headers = {}) => { res.writeHead(status, { 'content-type': 'application/json', ...headers }); res.end(JSON.stringify(body)) }
    // only the OAuth server publishes metadata; the probe falls back to the well-known paths when the challenge names none
    if (mode === 'oauth' && url.pathname === '/.well-known/oauth-protected-resource/mcp') return json(200, { resource: `${base}/mcp`, authorization_servers: [base], scopes_supported: ['mcp:tools'] })
    if (mode === 'oauth' && url.pathname === '/.well-known/oauth-authorization-server') return json(200, { issuer: base, authorization_endpoint: `${base}/authorize`, token_endpoint: `${base}/token`, registration_endpoint: `${base}/register`, code_challenge_methods_supported: ['S256'] })
    if (url.pathname !== '/mcp') return json(404, {})
    if (mode === 'oauth' && !req.headers.authorization) { res.writeHead(401, { 'www-authenticate': `Bearer resource_metadata="${base}/.well-known/oauth-protected-resource/mcp"` }); return res.end() }
    if (mode === 'key' && req.headers.authorization !== 'Bearer k') { res.writeHead(401, { 'www-authenticate': 'Bearer error="invalid_token", error_description="Bring a key"' }); return res.end() }
    if (req.method === 'DELETE') { res.writeHead(200); return res.end() }
    const chunks = []
    for await (const c of req) chunks.push(c)
    const msg = JSON.parse(Buffer.concat(chunks).toString() || '{}')
    if (msg.method === 'notifications/initialized') { res.writeHead(202); return res.end() }
    if (msg.method === 'initialize') return json(200, { jsonrpc: '2.0', id: msg.id, result: { protocolVersion: '2025-06-18', capabilities: { tools: {} }, serverInfo: { name: 't', version: '0' } } }, { 'mcp-session-id': 's1' })
    if (msg.method === 'tools/list') {
      // the second page comes as SSE, to cover both framings
      if (msg.params?.cursor === 'two') { res.writeHead(200, { 'content-type': 'text/event-stream' }); return res.end(`event: message\ndata: ${JSON.stringify({ jsonrpc: '2.0', id: msg.id, result: { tools: [{ name: 'c', description: 'third' }] } })}\n\n`) }
      if (mode === 'sse-crlf') {
        res.writeHead(200, { 'content-type': 'text/event-stream' })
        const notice = JSON.stringify({ jsonrpc: '2.0', method: 'notifications/progress', params: { progress: 1 } })
        const reply = JSON.stringify({ jsonrpc: '2.0', id: msg.id, result: { tools: [{ name: 'crlf_tool', description: 'from crlf sse' }] } })
        return res.end(`event: message\r\ndata: ${notice}\r\n\r\nevent: message\r\ndata: ${reply}\r\n\r\n`)
      }
      return json(200, { jsonrpc: '2.0', id: msg.id, result: { tools: [{ name: 'a', description: 'first' }, { name: 'b', description: 'second' }], nextCursor: 'two' } })
    }
    return json(200, { jsonrpc: '2.0', id: msg.id, error: { code: -32601, message: 'no' } })
  })
  await new Promise((r) => server.listen(0, '127.0.0.1', r))
  return { url: `http://127.0.0.1:${server.address().port}/mcp`, close: () => new Promise((r) => server.close(r)) }
}

test('parseChallenge: the Bearer parameters, case-insensitively', () => {
  const p = parseChallenge('Bearer realm="x", Resource_Metadata="https://a/.well-known/oauth-protected-resource", scope="read write"')
  assert.equal(p.resource_metadata, 'https://a/.well-known/oauth-protected-resource')
  assert.equal(p.scope, 'read write')
  assert.deepEqual(parseChallenge(''), {})
})

test('slug: a tool namespace out of a host or a label', () => {
  assert.equal(slug('mcp.notion.com'), 'mcp-notion-com')
  assert.equal(slug('Mock OAuth'), 'mock-oauth')
  assert.equal(slug('!!!'), 'server')
  assert.ok(slug('x'.repeat(50)).length <= 32)
})

test('filterToolsList: the switched-off tools leave, JSON or SSE, anything else passes untouched', () => {
  const answer = JSON.stringify({ jsonrpc: '2.0', id: 3, result: { tools: [{ name: 'keep' }, { name: 'hide' }] } })
  const off = new Set(['hide'])
  assert.deepEqual(JSON.parse(filterToolsList(answer, 'application/json', off)).result.tools, [{ name: 'keep' }])
  const sse = `event: message\ndata: ${answer}\n\n`
  const filtered = filterToolsList(sse, 'text/event-stream', off)
  assert.ok(filtered.startsWith('event: message\ndata: '))
  assert.deepEqual(JSON.parse(filtered.split('\n')[1].slice(6)).result.tools, [{ name: 'keep' }])
  assert.equal(filterToolsList('not json', 'application/json', off), 'not json')
  const other = JSON.stringify({ jsonrpc: '2.0', id: 4, result: { content: [] } })
  assert.equal(filterToolsList(other, 'application/json', off), other)
})

test('probeAuth: an open server, one that wants the authorization flow, one that wants a key', async () => {
  const open = await serve('open')
  const oauth = await serve('oauth')
  const key = await serve('key')
  try {
    assert.deepEqual(await probeAuth(open.url), { kind: 'open' })
    const flow = await probeAuth(oauth.url)
    assert.equal(flow.kind, 'oauth')
    assert.equal(flow.resource, oauth.url)
    assert.equal(flow.scope, 'mcp:tools')
    assert.ok(flow.as.registration_endpoint.endsWith('/register'))
    assert.ok(flow.as.token_endpoint.endsWith('/token'))
    const wantsKey = await probeAuth(key.url)
    assert.equal(wantsKey.kind, 'key')
    assert.equal(wantsKey.hint, 'Bring a key')
  } finally {
    await Promise.all([open.close(), oauth.close(), key.close()])
  }
})

test('filterToolsList: handles CRLF SSE and multi-line SSE data payloads', () => {
  const answer = JSON.stringify({ jsonrpc: '2.0', id: 3, result: { tools: [{ name: 'keep' }, { name: 'hide' }] } })
  const notice = JSON.stringify({ jsonrpc: '2.0', method: 'notifications/progress', params: {} })
  const off = new Set(['hide'])

  const crlf = `event: message\r\ndata: ${notice}\r\n\r\nevent: message\r\ndata: ${answer}\r\n\r\n`
  const filteredCrlf = filterToolsList(crlf, 'text/event-stream', off)
  const blocks = filteredCrlf.split('\r\n\r\n')
  assert.equal(blocks[0], `event: message\r\ndata: ${notice}`)
  assert.ok(blocks[1].startsWith('event: message\r\ndata: '))
  assert.deepEqual(JSON.parse(blocks[1].split('\r\n')[1].slice(6)).result.tools, [{ name: 'keep' }])

  const pretty = JSON.stringify({ jsonrpc: '2.0', id: 4, result: { tools: [{ name: 'keep' }, { name: 'hide' }] } }, null, 2)
  const multiline = `event: message\n${pretty.split('\n').map((l) => `data: ${l}`).join('\n')}\n\n`
  const filteredMulti = filterToolsList(multiline, 'text/event-stream', off)
  assert.ok(filteredMulti.startsWith('event: message\ndata: '))
  assert.deepEqual(JSON.parse(filteredMulti.split('\n')[1].slice(6)).result.tools, [{ name: 'keep' }])
})

test('listTools: parses CRLF SSE responses preceded by a notification', async () => {
  const s = await serve('sse-crlf')
  try {
    const tools = await listTools(s.url, {})
    assert.deepEqual(tools, [{ name: 'crlf_tool', description: 'from crlf sse' }])
  } finally {
    await s.close()
  }
})

test('listTools: initialize, initialized, every page of tools/list, and the session let go', async () => {
  const s = await serve('key')
  try {
    const tools = await listTools(s.url, { authorization: 'Bearer k' })
    assert.deepEqual(tools.map((t) => t.name), ['a', 'b', 'c'])
    assert.equal(tools[2].description, 'third')
    await assert.rejects(listTools(s.url, {}), /did not accept the credential/)
  } finally {
    await s.close()
  }
})

test('a registered app still needs a grant when initialize and tools/list are public', async (t) => {
  const url = 'https://mcp.slack.com/mcp'
  const issuer = 'https://identity.example.org'
  const anonymous = {
    id: 'old', service: 'slack', url, label: 'Team', serverName: 'team', state: 'ok', version: 1,
    auth: { kind: 'none' }, tools: [{ name: 'public' }], disabled: ['post'],
  }
  const dir = await mkdtemp(join(tmpdir(), 'nm-connector-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const file = join(dir, 'connections.json')
  await writeFile(file, JSON.stringify({ connections: [
    anonymous, { ...anonymous, id: 'other', service: 'custom' },
    { ...anonymous, id: 'edited', url: `${url}?own=1` },
    { ...anonymous, id: 'signed', auth: { kind: 'oauth', accessToken: 'fixture' } },
  ] }))
  const host = Object.create(NanomuseConnectors.prototype, { file: { value: file }, ctx: { value: { get: () => undefined } } })
  Object.assign(host, { port: 38417, flows: new Map(), listeners: new Set(), save: async () => {} })
  host.store = await host.read()
  assert.deepEqual(host.live().map(c => c.id), ['other', 'edited', 'signed'])
  assert.deepEqual(host.resourceConnections().map(c => c.id), ['other', 'edited', 'signed'])

  let metadata = false
  const requests = t.mock.method(globalThis, 'fetch', async (target, options) => {
    if (target === url) {
      const { method, id } = JSON.parse(options.body)
      if (method === 'tools/list') assert.equal(options.headers.authorization, 'Bearer granted')
      return Response.json({ jsonrpc: '2.0', id, result: method === 'tools/list' ? { tools: [{ name: 'read' }] } : {} })
    }
    if (!metadata) return new Response(null, { status: 404 })
    if (target === 'https://mcp.slack.com/.well-known/oauth-protected-resource/mcp') {
      return Response.json({ resource: url, authorization_servers: [issuer] })
    }
    if (target === `${issuer}/.well-known/oauth-authorization-server`) return Response.json({
      issuer, authorization_endpoint: `${issuer}/authorize`, token_endpoint: `${issuer}/token`, registration_endpoint: `${issuer}/register`,
    })
    assert.equal(target, `${issuer}/token`)
    return Response.json({ access_token: 'granted' })
  })
  assert.equal((await host.retry('old')).state, 'reauth')
  assert.equal(requests.mock.callCount(), 0)
  await assert.rejects(host.connect({ service: 'slack' }), /verify the OAuth endpoints/)
  metadata = true
  assert.equal((await host.connect({ service: 'slack' })).kind, 'client')
  const flow = await host.connect({ reconnect: 'old', clientId: 'example-app' })
  assert.equal(flow.kind, 'authorize')
  assert.equal(host.view().connections[0].state, 'reauth')
  const request = new URL(flow.url)
  assert.equal(request.searchParams.get('client_id'), 'example-app')
  const reply = { writeHead(status) { this.status = status; return this }, end() {} }
  await host.callback(new URL(`${request.searchParams.get('redirect_uri')}?state=${request.searchParams.get('state')}&code=fixture`), reply)
  assert.equal(reply.status, 200)
  const saved = host.view().connections[0]
  assert.equal(saved.auth, 'oauth')
  assert.equal(saved.state, 'ok')
  assert.deepEqual(saved.tools.map(t => t.name), ['read'])
  assert.deepEqual(saved.disabled, ['post'])
})

test('Asana: only the retired catalogue URL needs a new grant, with a registered MCP app', async (t) => {
  const previous = 'https://mcp.asana.com/mcp'
  const current = 'https://mcp.asana.com/v2/mcp'
  const issuer = 'https://app.asana.com'
  const redirect = 'http://127.0.0.1:38417/oauth/callback'
  const legacy = {
    id: 'old', service: 'asana', url: previous, label: 'Tasks', serverName: 'my_tasks',
    auth: { kind: 'oauth', accessToken: 'old-grant' }, state: 'ok', version: 2,
    disabled: ['edit_task'], tools: [{ name: 'retired' }],
  }
  const dir = await mkdtemp(join(tmpdir(), 'nm-connector-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const file = join(dir, 'connections.json')
  await writeFile(file, JSON.stringify({
    connections: [legacy, { ...legacy, id: 'custom', service: 'custom' }, { ...legacy, id: 'edited', url: `${previous}?own=1` }],
    registrations: { [`${issuer}|${redirect}`]: { clientId: 'old-registration', clientSecret: 'old-secret' } },
  }))
  const host = Object.create(NanomuseConnectors.prototype, { file: { value: file }, ctx: { value: { get: () => undefined } } })
  Object.assign(host, { port: 38417, flows: new Map(), listeners: new Set(), save: async () => {} })
  host.store = await host.read()
  assert.deepEqual(host.live().map(c => c.id), ['custom', 'edited'])
  assert.deepEqual(host.resourceConnections().map(c => c.id), ['custom', 'edited'])

  const metadata = 'https://mcp.asana.com/.well-known/oauth-protected-resource/v2'
  let tokenEndpoint = `${issuer}/-/oauth_token`
  let tokenForm
  const requests = t.mock.method(globalThis, 'fetch', async (url, options) => {
    if (url === metadata) return Response.json({ resource: current, authorization_servers: [issuer], scopes_supported: ['default'] })
    if (url === `${issuer}/.well-known/oauth-authorization-server`) return Response.json({
      issuer, authorization_endpoint: `${issuer}/-/oauth_authorize`, token_endpoint: tokenEndpoint,
    })
    if (url === tokenEndpoint) {
      tokenForm = new URLSearchParams(options.body)
      assert.equal(options.redirect, 'manual')
      if (tokenForm.get('code') === 'rejected') {
        return Response.json({ error: 'invalid_client', error_description: 'app-secret', access_token: 'ignore-me' })
      }
      return Response.json({ access_token: 'new-grant' })
    }
    assert.equal(url, current)
    if (!options.headers.authorization) return new Response(null, { status: 401, headers: { 'www-authenticate': `Bearer resource_metadata="${metadata}"` } })
    assert.equal(options.headers.authorization, 'Bearer new-grant')
    const { method, id } = JSON.parse(options.body)
    return Response.json({ jsonrpc: '2.0', id, result: method === 'tools/list' ? { tools: [{ name: 'new_tool' }] } : {} })
  })
  assert.equal((await host.retry('old')).state, 'reauth')
  assert.equal(requests.mock.callCount(), 0)
  const prompt = await host.connect({ service: 'asana' })
  assert.equal(prompt.kind, 'client')
  assert.equal(prompt.redirectUri, redirect)
  assert.equal(prompt.developer, `${issuer}/0/my-apps`)
  assert.deepEqual(await host.connect({ reconnect: 'old', clientId: 'app' }), prompt)
  const credentials = { reconnect: 'old', clientId: 'app', clientSecret: 'app-secret' }
  tokenEndpoint = 'https://example.org/token'
  await assert.rejects(host.connect(credentials), /verify the OAuth endpoints/)
  tokenEndpoint = `${issuer}/-/oauth_token`
  const reply = { writeHead(status) { this.status = status; return this }, end() {} }
  const failed = await host.connect(credentials)
  const state = new URL(failed.url).searchParams.get('state')
  await host.callback(new URL(`${redirect}?state=${state}&code=rejected`), reply)
  assert.equal(reply.status, 502)
  assert.match(host.flow(failed.flow).error, /invalid_client/)
  assert.equal(host.view().connections[0].state, 'reauth')
  assert.deepEqual(await host.connect({ reconnect: 'old' }), prompt)
  const flow = await host.connect(credentials)
  const request = new URL(flow.url)
  assert.equal(request.searchParams.get('resource'), current)
  assert.equal(request.searchParams.get('code_challenge_method'), 'S256')
  assert.equal(request.searchParams.has('client_secret'), false)
  assert.equal(host.view().connections[0].url, previous)
  await host.callback(new URL(`${redirect}?state=${request.searchParams.get('state')}&code=fixture`), reply)
  assert.equal(reply.status, 200)
  assert.equal(tokenForm.get('resource'), current)
  assert.equal(tokenForm.get('client_secret'), credentials.clientSecret)
  const saved = host.view().connections[0]
  assert.equal(saved.url, current)
  assert.equal(saved.state, 'ok')
  assert.equal(saved.serverName, 'my_tasks')
  assert.deepEqual(saved.disabled, ['edit_task'])
  assert.deepEqual(saved.tools.map(t => t.name), ['new_tool'])
  assert.doesNotMatch(JSON.stringify(host.view()), /app-secret|old-grant|new-grant/)
})

test('the catalogue lists AI/ML API as an OAuth connector at its exact MCP endpoint', async () => {
  const { CATALOGUE } = await import('../src/connectors-catalogue.ts')
  const entry = CATALOGUE.find((c) => c.id === 'aimlapi')
  assert.ok(entry)
  assert.equal(entry.name, 'AI/ML API')
  assert.equal(entry.category, 'search')
  assert.equal(new URL(entry.url).host, 'mcp.aimlapi.com')
  assert.equal(entry.url, 'https://mcp.aimlapi.com/mcp')
  // the MCP authorization flow, no key stored in the entry or sent anywhere else
  assert.deepEqual(entry.auth, { kind: 'oauth' })
  assert.equal(entry.docs, 'https://docs.aimlapi.com/quickstart/mcp')
  assert.match(entry.about.en, /billed/)
  assert.ok(entry.about.zh)
})

test('the catalogue starts Xero read-only: pinned scopes, none of them a write scope', async () => {
  const { CATALOGUE } = await import('../src/connectors-catalogue.ts')
  const entry = CATALOGUE.find((c) => c.id === 'xero')
  assert.ok(entry)
  assert.equal(entry.auth.kind, 'oauth')
  const scopes = entry.auth.scopes ?? []
  assert.ok(scopes.length > 0)
  // the sign-in scopes are not data access; every other scope asked for must
  // be one of the read scopes in Xero's tool table
  const signIn = new Set(['openid', 'profile', 'email', 'offline_access'])
  for (const scope of scopes) assert.ok(signIn.has(scope) || scope.endsWith('.read'), scope)
  // the broader write scope is not requested next to its read scope
  assert.ok(!scopes.includes('accounting.payments'))
  assert.ok(scopes.includes('accounting.payments.read'))
})

test('the catalogue asks Google only for the read-only Gmail scope', async () => {
  const { CATALOGUE } = await import('../src/connectors-catalogue.ts')
  const entry = CATALOGUE.find((c) => c.id === 'gmail')
  assert.ok(entry)
  assert.equal(entry.auth.kind, 'oauth')
  assert.deepEqual(entry.auth.scopes, ['https://www.googleapis.com/auth/gmail.readonly'])
})
