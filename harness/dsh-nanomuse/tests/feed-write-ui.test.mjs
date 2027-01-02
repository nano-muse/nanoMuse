import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import vm from 'node:vm'
import { transformSync } from 'esbuild'

// Exercise the panel's actual callbacks, including a rerender between editing and clicking.
// No browser subscriptions, timers, connector lookups or network are needed.
const { code } = transformSync(readFileSync(new URL('../src/client/FeedPanel.tsx', import.meta.url), 'utf8'), { loader: 'tsx', format: 'cjs' })
function panel(roomsCall, instructions = '', shared = []) {
  const state = []
  let cursor
  function useState(value) {
    const i = cursor++
    if (!(i in state)) state[i] = value
    return [state[i], next => { state[i] = next }]
  }
  const rooms = { ready: true, busy: { feed: false }, feed: { instructions, posts: [], routine: { on: false, time: '08:00', checkInScope: 'local' } } }
  const deps = {
    react: { useState, useRef: value => useState({ current: value })[0], useEffect() {}, createElement: (type, props, ...children) => ({ type, props: { ...props, children } }) },
    './prefs.ts': { usePrefs: () => ({ feedIntroSeen: true }) },
    './rooms.ts': { useRooms: () => rooms, useSharedRows: () => shared, roomsCall },
    './ui.tsx': { dayLabel: () => 'Today' },
    './api.ts': { failureText: (_t, error) => error.message },
  }
  const module = {}
  vm.runInNewContext(code, { require: name => deps[name] ?? {}, module })
  const render = module.exports.makeFeedPanel((key, args) => key === 'roomFrom' ? `From ${args.device}` : key)
  function find(key) {
    cursor = 0
    function visit(node) {
      if (!node?.props) return
      const { type, props } = node
      if (typeof type === 'function') return visit(type(props))
      if (type === key || props.role === key || (type === 'button' && (props.children.includes(key) || props.title === key))) return props
      for (const child of [props.footer, ...props.children].flat()) {
        const match = visit(child)
        if (match) return match
      }
    }
    const tree = render()
    const modal = tree.props.children.at(-1)
    return visit(modal ?? tree)
  }
  return find
}

test('Shared posts have a labelled section for each device and day, with literal text and no discussion action', () => {
  const day = new Date(2026, 3, 14, 12).getTime() / 1000
  const post = { id: '01', device: 'phone', device_name: 'Phone', title: 'Reading', text: '[Text](https://example.org/)', created_at: day }
  const from = [post, { ...post, id: '02', created_at: day - 86400 }, { ...post, device: 'tablet' }]
  const find = panel(() => assert.fail('No extra requests'), '', from)
  const first = find('section')
  assert.equal(first['aria-label'], 'From Phone · Today')
  assert.equal(first.children[1].length, 1)
  assert.equal(find('article').children[0].props.children[1].props.children[0], post.text)
  assert.equal(find('feedRemoveShared')['aria-label'], 'feedRemoveShared: Reading')
  assert.equal(find('feedDiscuss'), undefined)
  assert.equal(find('feedPrepare'), undefined)
})

test('editing then writing waits for persistence, keeps the draft after either failure and closes only on success', async () => {
  const calls = []
  let stage = 'save'
  const find = panel(async (path, body) => {
    calls.push(path)
    assert.equal(body.text, 'History of printing')
    assert.equal(body.scope, 'local')
    if (path === 'feed/instructions') {
      assert.equal(body.previous, '')
      if (stage === 'save') throw new Error('storage failed')
    } else {
      assert.equal(path, 'feed/write')
      return { status: stage === 'write' ? 'empty' : 'written' }
    }
  })
  assert.equal(find('feedWriteNow'), undefined)
  find('feedSettings').onClick()
  assert.equal(find('feedWriteNow').disabled, true)
  find('textarea').onChange({ currentTarget: { value: ' History of printing ' } })
  await find('feedWriteNow').onClick()
  assert.deepEqual(calls, ['feed/instructions'])
  assert.equal(find('alert').children[0], 'storage failed')
  stage = 'write'
  await find('feedWriteNow').onClick()
  assert.equal(find('alert').children[0], 'feedNoNewPost')
  assert.equal(find('textarea').value, ' History of printing ')
  stage = 'retry'
  await find('feedWriteNow').onClick()
  assert.equal(find('textarea'), undefined)
  assert.deepEqual(calls, ['feed/instructions', 'feed/instructions', 'feed/write', 'feed/write'])
})

test('a paused, empty feed can write from saved topics without changing the schedule or requesting research', async () => {
  const calls = []
  const find = panel(async (path, body) => { calls.push([path, body.text]); return { status: 'written' } }, 'Poetry')
  await find('feedWriteNow').onClick()
  find('feedSettings').onClick()
  find('input').onChange({ currentTarget: { checked: true } })
  await find('feedWriteNow').onClick()
  assert.equal(find('status').children[0], 'feedWrittenSettingsPending')
  assert.equal(find('input').checked, true)
  assert.deepEqual(calls, [['feed/write', 'Poetry'], ['feed/write', 'Poetry']])
})
