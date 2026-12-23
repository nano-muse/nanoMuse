import test from 'node:test'
import assert from 'node:assert/strict'
import { macHandsContext } from '../lib/hands-check.js'

const env = { NANOMUSE_OPERATOR_URL: 'http://127.0.0.1:43210', NANOMUSE_OPERATOR_TOKEN: 'local-fixture' }
const info = { platform: 'darwin', helper: { running: true }, available: true, can_capture: true, reason: 'PRIVATE-CONTENT' }

test('the chat receives current capabilities without capturing anything or including operator data', async () => {
  const calls = []
  const request = async (url, init) => {
    calls.push(url)
    assert.equal(init.redirect, 'error')
    assert.equal(init.headers.authorization, 'Bearer ' + env.NANOMUSE_OPERATOR_TOKEN)
    return Response.json(info)
  }
  const text = await macHandsContext(env, request)
  assert.deepEqual(calls, [env.NANOMUSE_OPERATOR_URL + '/info'])
  assert.match(text, /capture and input ready/)
  assert.doesNotMatch(text, /PRIVATE-CONTENT|local-fixture|127\.0\.0\.1/)
  const readonly = await macHandsContext(env, async () => Response.json({ ...info, available: false }))
  assert.match(readonly, /Input readiness is unconfirmed/)
})

test('unknown, missing or non-local operator states never create a false permission claim', async () => {
  let calls = 0
  for (const url of ['http://example.invalid', 'http://127.0.0.1:123@other.invalid', 'http://127.0.0.1:1/x']) {
    assert.equal(await macHandsContext({ ...env, NANOMUSE_OPERATOR_URL: url }, async () => { calls++; return Response.json(info) }), '')
  }
  assert.equal(calls, 0)
  for (const response of [{}, { ...info, helper: { running: false } }, { ...info, can_capture: false }]) {
    assert.equal(await macHandsContext(env, async () => Response.json(response)), '')
  }
  assert.equal(await macHandsContext(env, async () => { throw Error('offline') }), '')
})
