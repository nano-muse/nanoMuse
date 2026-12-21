import { test, before, after } from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { pathToFileURL, fileURLToPath } from 'node:url'
import { build } from 'esbuild'

const here = fileURLToPath(new URL('.', import.meta.url))
let dir
let loginMethods
let hasLoginMethod
let identifierSubmitView
let resolveSignInView

before(async () => {
  dir = await mkdtemp(join(tmpdir(), 'nm-login-methods-'))
  await build({
    entryPoints: [join(here, '..', 'src', 'client', 'login-methods.ts')],
    outfile: join(dir, 'login-methods.mjs'),
    format: 'esm',
    platform: 'node',
    target: 'node22',
    bundle: true,
    logLevel: 'silent',
  })
  ;({ loginMethods, hasLoginMethod, identifierSubmitView, resolveSignInView } = await import(pathToFileURL(join(dir, 'login-methods.mjs')).href))
})

after(async () => {
  if (dir) await rm(dir, { recursive: true, force: true })
})

test('a config without login_methods keeps every method on', () => {
  const methods = loginMethods({})
  assert.deepEqual(methods, { password: true, code: true })
  assert.equal(hasLoginMethod(methods), true)
  assert.equal(identifierSubmitView(methods), 'code')
  assert.equal(resolveSignInView('identifier', methods), 'identifier')
  assert.equal(resolveSignInView('code', methods), 'code')
  assert.equal(resolveSignInView('password', methods), 'password')
})

test('the password switched off leaves code sign-in, and an open password view falls back', () => {
  const methods = loginMethods({ login_methods: { password: false } })
  assert.deepEqual(methods, { password: false, code: true })
  assert.equal(hasLoginMethod(methods), true)
  assert.equal(identifierSubmitView(methods), 'code')
  assert.equal(resolveSignInView('identifier', methods), 'identifier')
  assert.equal(resolveSignInView('code', methods), 'code')
  assert.equal(resolveSignInView('password', methods), 'identifier')
})

test('the code switched off leaves password sign-in, and the identifier goes to the password', () => {
  const methods = loginMethods({ login_methods: { phone_code: false, email_code: false } })
  assert.deepEqual(methods, { password: true, code: false })
  assert.equal(hasLoginMethod(methods), true)
  assert.equal(identifierSubmitView(methods), 'password')
  assert.equal(resolveSignInView('identifier', methods), 'identifier')
  assert.equal(resolveSignInView('code', methods), 'password')
  assert.equal(resolveSignInView('password', methods), 'password')
})

test('code stays on when either phone or e-mail codes are on', () => {
  assert.equal(loginMethods({ login_methods: { phone_code: true, email_code: false } }).code, true)
  assert.equal(loginMethods({ login_methods: { phone_code: false, email_code: true } }).code, true)
})

test('both methods off leaves none and no submit target', () => {
  const methods = loginMethods({ login_methods: { password: false, phone_code: false, email_code: false } })
  assert.deepEqual(methods, { password: false, code: false })
  assert.equal(hasLoginMethod(methods), false)
  assert.equal(identifierSubmitView(methods), null)
  assert.equal(resolveSignInView('identifier', methods), 'identifier')
  assert.equal(resolveSignInView('code', methods), 'identifier')
  assert.equal(resolveSignInView('password', methods), 'identifier')
})

test('a null view stays null and enabled views never move', () => {
  const methods = loginMethods({ login_methods: { password: false, phone_code: false, email_code: true } })
  assert.equal(resolveSignInView(null, methods), null)
  assert.equal(resolveSignInView('code', methods), 'code')
})
