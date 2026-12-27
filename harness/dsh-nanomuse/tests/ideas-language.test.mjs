// Exercise the built plugin with the harness's actual locale registry and the rooms host.
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { Readable } from 'node:stream'
import { test } from 'node:test'
import { runInNewContext } from 'node:vm'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import Rooms from '../lib/rooms.js'

const require = createRequire(import.meta.url)

function fixture(t, preference, existing = false) {
  const host = new Rooms({ reflect: { provide() {} }, get() {}, nanomuseCloud: {}, logger: { warn() {} } })
  host.store.lang = 'en-US'
  for (const method of ['syncReady', 'refreshAutomations', 'nudgeDay', 'refreshNudges']) host[method] = async () => {}
  host.save = async () => host.broadcast()
  const streams = []
  class EventSource extends EventEmitter {
    constructor(url) {
      super()
      streams.push(this)
      this.ready = host.handle({ method: 'GET', url: '/' + url, headers: {}, on() {} }, this)
    }
    writeHead(status) { assert.equal(status, 200) }
    write(frame) { this.onmessage({ data: frame.split('data: ')[1] }) }
    close() { this.emit('close') }
  }
  // SSR normally does not subscribe. Keep each store open across successive renders.
  const listeners = new Map()
  const react = { ...React, useSyncExternalStore(subscribe, read) {
    if (!listeners.has(subscribe)) listeners.set(subscribe, subscribe(() => {}))
    return read()
  } }
  t.after(() => { for (const stop of listeners.values()) stop() })
  function load(file) {
    let client
    const window = { __ModuleLoader__: { load({ factory }) {
      client = factory(id => id === 'react' ? react : id.startsWith('react') ? require(id) : {})
    } } }
    runInNewContext(readFileSync(file, 'utf8'), { window, EventSource, console, navigator: { language: 'en-US' } })
    return client
  }
  const { LocaleRuntime } = load(require.resolve('@deepseek-ai/dsh-client-locale/client'))
  const locale = new LocaleRuntime({ emit() {} }, undefined, { languages: ['en-US'], preference })
  if (existing) locale.addLanguage({ id: 'ja', label: '日本語', fallback: 'en' })
  const disposers = []
  let panel
  load(new URL('../lib/client.js', import.meta.url)).apply({
    locale, get() {},
    effect(fn, name) {
      if (/dictionaries|language/.test(name)) disposers.push(fn())
    },
    slots: {
      entriesOfSlot: () => [],
      inject(slot, body) { if (slot === 'main') body() },
      register({ key }, component) { if (key === 'nanomuse-ideas') panel = component },
    },
  })
  const render = () => renderToStaticMarkup(React.createElement(panel))
  return { host, locale, streams, render, unload: () => disposers.reverse().forEach(fn => fn()) }
}

test('an English browser follows a saved Japanese choice and subsequent switches, including live updates', async t => {
  const { locale, streams, host, render, unload } = fixture(t, 'ja')
  assert.equal(locale.getSnapshot().active, 'ja')
  render()
  await streams.at(-1).ready
  const japanese = host.view('ja-JP').ideas.items[0]
  assert.match(japanese.title, /行き先/)
  assert.ok(render().includes(japanese.title))
  await host.dismissIdea(japanese.id)
  assert.ok(!render().includes(japanese.title))
  locale.setLocale('en')
  await streams.at(-1).ready
  const english = host.view().ideas.items
  assert.ok(!render().includes(renderToStaticMarkup(english[0].title)))
  assert.ok(render().includes(renderToStaticMarkup(english[1].title)))
  locale.setLocale('ja')
  await streams.at(-1).ready
  host.broadcast()
  assert.ok(render().includes(host.view('ja').ideas.items[1].title))
  assert.equal(host.lang, 'en-US')
  unload()
  assert.equal(locale.getSnapshot().active, 'en')
  assert.throws(() => locale.setLocale('ja'), /not registered/)
  assert.equal(streams.length, 3)
})

test('a Japanese routine uses the displayed prompt even when the host writes in English', async t => {
  const { host } = fixture(t, 'ja')
  const routine = host.view('ja').ideas.items.find(item => item.kind === 'routine')
  let scheduled
  host.ctx.get = name => name === 'schedule' ? {
    async create(_session, body) { scheduled = body; return { id: 'routine' } },
  } : undefined
  host.open = async () => 'chat'
  const req = Readable.from([Buffer.from(JSON.stringify({ id: routine.id, lang: 'ja' }))])
  Object.assign(req, { method: 'POST', url: '/nanomuse/rooms/ideas/start', headers: {} })
  await host.handle(req, { writeHead(status) { assert.equal(status, 200); return this }, end() {} })
  assert.equal(scheduled.prompt, routine.prompt)
  assert.equal(scheduled.title, routine.title)
  assert.equal(host.view().ideas.items.find(item => item.id === routine.id).started, 'chat')
})

test('unloading removes the dictionaries but leaves a language owned by the harness selectable', t => {
  const { locale, unload } = fixture(t, 'ja', true)
  const translate = locale.bind('nanomuse')
  assert.equal(translate('langTag'), 'ja')
  unload()
  locale.setLocale('ja')
  assert.equal(translate('langTag'), 'langTag')
})
