import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { setImmediate as flush } from 'node:timers/promises'
import vm from 'node:vm'
import { transformSync } from 'esbuild'

// Exercise both entry points using the actual sidebar callbacks. Keep the host
// and its sync notifications separate: a revision may precede the POST response.
const { code } = transformSync(readFileSync(new URL('../src/client/MuseChats.tsx', import.meta.url), 'utf8'), { loader: 'tsx', format: 'cjs' })

function sidebar({ archived, confirm, reply, failArchive = false }) {
  const events = [], hooks = []
  let cursor, revision = 0, sync = { enabled: true }
  function useState(initial) {
    const i = cursor++
    if (!(i in hooks)) hooks[i] = typeof initial === 'function' ? initial() : initial
    return [hooks[i], next => { hooks[i] = typeof next === 'function' ? next(hooks[i]) : next }]
  }
  function useEffect(fn, deps) {
    const i = cursor++
    if (!hooks[i] || deps.some((d, j) => d !== hooks[i][j])) {
      hooks[i]?.cleanup?.()
      hooks[i] = { ...deps, cleanup: fn() }
    }
  }
  async function call(route, body) {
    if (route === 'sync/state') return sync
    if (route === 'sync/archived') return events.push(`ack:${body.sessionIds.join(',')}`)
    events.push(`${route}:${body.sessionId}`)
    return reply()
  }
  const deps = {
    react: { useState, useEffect, useRef: value => useState({ current: value })[0], createElement: (type, props, ...children) => ({ type, props: { ...props, children: children.flat() } }) },
    './api.ts': { call },
    './live.ts': { useLive: () => ({ sync: { rev: revision } }) },
    './rooms.ts': { useRooms: () => ({ batches: [], checkIns: [] }) },
  }
  const module = {}
  vm.runInNewContext(code, { require: name => deps[name] ?? {}, module, window: { confirm } })
  const ids = ['main', 'side']
  const byId = Object.fromEntries(ids.map((id, updatedAt) => [id, { id, updatedAt, displayTitle: id, retainedBy: {} }]))
  function render() {
    cursor = 0
    const root = module.exports.MuseChats({
      t: key => key,
      useSessions: select => select({ ids, byId }),
      useWorkspaces: select => select({ archivedSessionIds: archived ? ['side'] : [], pinnedSessionIds: [] }),
      actions: { async archiveSession(id) { events.push(`archive:${id}`); if (failArchive) throw new Error('busy') } },
    })
    const nodes = []
    function visit(node) {
      if (!node?.props) return
      if (typeof node.type === 'function' && !node.props.items) return visit(node.type(node.props))
      nodes.push(node.props)
      node.props.children.forEach(visit)
    }
    visit(root)
    return nodes
  }
  function menu(index, id) {
    const more = render().filter(p => p['aria-label'] === 'chMore')[index]
    more.ref({})
    more.onClick()
    const menu = render().find(p => p.items)
    menu.onClose()
    menu.items.find(item => item.id === id).onSelect()
  }
  if (archived) menu(0, 'archived')
  return {
    events,
    remove: () => archived ? render().find(p => p.children.includes('chDelete')).onClick() : menu(2, 'delete'),
    alert: () => render().find(p => p.role === 'alert')?.children[0],
    async notify(state) { sync = state; revision++; render(); await flush(); render(); await flush() },
  }
}

for (const archived of [false, true]) {
  const list = archived ? 'archived' : 'side'
  test(`${list} chat: cancellation and missing confirmation never submit a deletion`, async () => {
    for (const confirm of [() => false, undefined]) {
      const ui = sidebar({ archived, confirm })
      ui.remove()
      await flush()
      assert.deepEqual(ui.events, [])
      assert.equal(ui.alert(), confirm ? undefined : 'chDeleteFailed')
    }
  })

  test(`${list} chat: rejected and unconfirmed deletions show an error without archiving`, async () => {
    for (const reply of [() => Promise.reject(new Error('host down')), () => undefined, () => ({ cleared: 'side' }), () => ({ cleared: ['other'] })]) {
      const ui = sidebar({ archived, confirm: () => true, reply })
      ui.remove()
      await flush()
      assert.deepEqual(ui.events, ['sync/delete-conversation:side'])
      assert.equal(ui.alert(), 'chDeleteFailed')
    }
  })

  test(`${list} chat: a queued offline deletion waits for the exact receipt, even after a live update`, async () => {
    const { promise, resolve } = Promise.withResolvers()
    const ui = sidebar({ archived, confirm: () => true, reply: () => promise })
    ui.remove()
    const state = { enabled: true, available: false, toArchive: ['side'], cleared: ['other', 'side'] }
    await ui.notify(state)
    assert.deepEqual(ui.events, ['sync/delete-conversation:side'])
    resolve(state)
    await flush()
    assert.deepEqual(ui.events, ['sync/delete-conversation:side', ...archived ? [] : ['archive:side'], 'ack:side'])
    assert.equal(ui.alert(), undefined)
  })
}

test('failed host archival is reported and stays in the retry queue', async () => {
  const ui = sidebar({ confirm: () => true, reply: () => ({ cleared: ['side'] }), failArchive: true })
  ui.remove()
  await flush()
  assert.deepEqual(ui.events, ['sync/delete-conversation:side', 'archive:side'])
  assert.equal(ui.alert(), 'chDeleteArchiveFailed')
})
