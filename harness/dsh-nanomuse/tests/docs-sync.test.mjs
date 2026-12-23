import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import { DocsSync, docSha256, mergeMemoryMarkdown } from '../lib/docs-sync.js'
import { RelayError } from '../lib/relay.js'

function makeLocal(initial = {}) {
  const docs = {
    soul: { text: '', updatedAt: 0, untouched: true, ...initial.soul },
    user: { text: '', updatedAt: 0, untouched: true, ...initial.user },
    memory: { text: '', updatedAt: 0, untouched: true, ...initial.memory },
    identity: { text: '', updatedAt: 0, untouched: true, ...initial.identity },
  }
  const applied = []
  return {
    docs,
    applied,
    rawDoc(name) {
      return { ...docs[name] }
    },
    async applyRemoteDoc(name, text, updatedAt = Date.now()) {
      docs[name] = { text, updatedAt, untouched: !text.trim() }
      applied.push({ name, text, updatedAt })
    },
  }
}

describe('DocsSync', () => {
  it('merges MEMORY.md deterministically without duplicating existing bullets', () => {
    const remote = '# Memory\n- Lives in Shanghai\n- Uses macOS\n'
    const local = '# Memory\n- uses macos\n- Prefers concise answers\n'
    const merged = mergeMemoryMarkdown(local, remote)
    assert.match(merged, /Lives in Shanghai/)
    assert.match(merged, /Uses macOS/)
    assert.match(merged, /Prefers concise answers/)
    assert.equal((merged.match(/macos/gi) ?? []).length, 1)
  })

  it('skips untouched templates on syncAll and pulls remote documents cleanly', async () => {
    const local = makeLocal()
    const puts = []
    const relay = {
      async docs() {
        return {
          rev: 2,
          docs: [
            { name: 'soul', rev: 1, content: 'Be crisp and kind.', sha256: docSha256('Be crisp and kind.'), updatedAt: 1700000000, device: 'phone-1' },
            { name: 'user', rev: 2, content: '- Call me Alex', sha256: docSha256('- Call me Alex'), updatedAt: 1700000001, device: 'phone-1' },
          ],
        }
      },
      async putDoc(...args) {
        puts.push(args)
        throw new Error('should not push untouched docs')
      },
    }
    const sync = new DocsSync(relay, () => local, () => 'mac-1', async () => 'nm_tok')
    await sync.syncAll()
    assert.equal(local.docs.soul.text, 'Be crisp and kind.')
    assert.equal(local.docs.user.text, '- Call me Alex')
    assert.equal(puts.length, 0)
    assert.equal(sync.snapshot.sinceRev, 2)
  })

  it('stops quietly when connected to an older relay returning 404', async () => {
    const local = makeLocal({ soul: { text: 'Warm tone.', updatedAt: 1000, untouched: false } })
    let calls = 0
    const relay = {
      async docs() {
        calls++
        throw new RelayError(404, 'not_found', 'Not Found')
      },
      async putDoc() {
        calls++
        throw new Error('should not be called')
      },
    }
    const sync = new DocsSync(relay, () => local, () => 'mac-1', async () => 'nm_tok')
    await sync.syncAll()
    await sync.push('soul')
    assert.equal(calls, 1)
  })

  it('resolves 409 doc_conflict on memory by line-union merging and retrying once', async () => {
    const local = makeLocal({
      memory: { text: '# Memory\n- Uses macOS\n- Likes Neovim\n', updatedAt: 2000, untouched: false },
    })
    const putCalls = []
    const relay = {
      async docs() {
        return { rev: 0, docs: [] }
      },
      async putDoc(_tok, name, content, _dev, baseRev) {
        putCalls.push({ name, content, baseRev })
        if (putCalls.length === 1) {
          throw new RelayError(409, 'doc_conflict', 'stale base_rev', {
            current: {
              name: 'memory',
              rev: 5,
              content: '# Memory\n- Uses macOS\n- Prefers dark theme\n',
              sha256: docSha256('# Memory\n- Uses macOS\n- Prefers dark theme\n'),
              updated_at: 1900,
              device: 'phone-1',
            },
          })
        }
        return {
          name: 'memory',
          rev: 6,
          content,
          sha256: docSha256(content),
          updatedAt: 2100,
          device: 'mac-1',
          changed: true,
        }
      },
    }
    const sync = new DocsSync(relay, () => local, () => 'mac-1', async () => 'nm_tok')
    await sync.push('memory')
    assert.equal(putCalls.length, 2)
    assert.equal(putCalls[1].baseRev, 5)
    assert.match(putCalls[1].content, /Prefers dark theme/)
    assert.match(putCalls[1].content, /Likes Neovim/)
    assert.equal(sync.snapshot.revs.memory, 6)
  })

  it('ignores own device hub frames and clears state on reset', async () => {
    const local = makeLocal()
    let pulls = 0
    const relay = {
      async docs() {
        pulls++
        return { rev: 3, docs: [] }
      },
      async putDoc() {
        throw new Error('unused')
      },
    }
    const sync = new DocsSync(relay, () => local, () => 'mac-1', async () => 'nm_tok')
    sync.onHubFrame(3, ['soul'], 'mac-1')
    await new Promise((r) => setTimeout(r, 10))
    assert.equal(pulls, 0)
    sync.onHubFrame(3, ['soul'], 'phone-1')
    await new Promise((r) => setTimeout(r, 20))
    assert.equal(pulls, 1)
    sync.reset()
    assert.equal(sync.snapshot.sinceRev, 0)
  })

  it('stops retry loop when relay answers 413 too_large until doc content changes', async () => {
    const local = makeLocal({ memory: { text: '- huge memory\n', updatedAt: 1000, untouched: false } })
    let puts = 0
    const relay = {
      async docs() { return { rev: 0, docs: [] } },
      async putDoc() {
        puts += 1
        throw new RelayError(413, 'too_large', 'memory.md exceeds limit')
      },
    }
    const sync = new DocsSync(relay, () => local, () => 'desk-1', async () => 'tok')
    await sync.push('memory')
    await sync.push('memory')
    await sync.syncAll()
    assert.equal(puts, 1, 'same oversized hash is not retried repeatedly')
    local.docs.memory.text = '- trimmed memory\n'
    await sync.push('memory')
    assert.equal(puts, 2, 'edited document retries normally')
  })
})

it('a local write does not skip another document changed offline or overwrite a pending local edit on echo', async () => {
  const local = makeLocal()
  const since = []
  const doc = (name, rev, content) => ({ name, rev, content, sha256: docSha256(content), updatedAt: rev, device: 'phone' })
  const rows = [doc('user', 1, 'original')]
  const relay = {
    async docs(_token, from) {
      since.push(from)
      return { rev: rows.length, docs: rows.filter(row => row.rev > from) }
    },
    async putDoc(_token, name, content) {
      const row = doc(name, rows.length + 1, content)
      rows.push(row)
      return row
    },
  }
  const sync = new DocsSync(relay, () => local, () => 'desktop', async () => 'token')
  await sync.pull()
  rows.push(doc('soul', 2, 'changed elsewhere'))
  local.docs.user.text = 'here'
  await sync.push('user')
  local.docs.user.text = 'still editing'
  await sync.pull()
  assert.deepEqual(since, [0, 1])
  assert.equal(local.docs.soul.text, 'changed elsewhere')
  assert.equal(local.docs.user.text, 'still editing')
  assert.equal(sync.snapshot.sinceRev, 3)
})

it('a late docs response after account reset cannot write the next account or its cursor', async () => {
  const local = makeLocal()
  const waiting = Promise.withResolvers()
  const reply = Promise.withResolvers()
  const sync = new DocsSync({ docs: async () => { waiting.resolve(); return reply.promise } }, () => local, () => 'desktop', async () => 'token')
  const pull = sync.pull()
  await waiting.promise
  sync.reset()
  reply.resolve({ rev: 4, docs: [{ name: 'identity', rev: 4, content: 'old', sha256: docSha256('old'), updatedAt: 2 }] })
  await pull
  assert.deepEqual(local.applied, [])
  assert.equal(sync.snapshot.sinceRev, 0)
})

it('a failed local docs write leaves the revision available for the next pull', async () => {
  const local = makeLocal()
  const apply = local.applyRemoteDoc
  const row = { name: 'identity', rev: 2, content: 'other', sha256: docSha256('other'), updatedAt: 2 }
  const relay = { docs: async (_token, since) => ({ rev: 2, docs: since < 2 ? [row] : [] }) }
  const sync = new DocsSync(relay, () => local, () => 'desktop', async () => 'token')
  local.applyRemoteDoc = async () => { throw new Error('disk full') }
  await assert.rejects(sync.pull(), /disk full/)
  local.applyRemoteDoc = apply
  await sync.pull()
  assert.equal(local.docs.identity.text, 'other')
})
