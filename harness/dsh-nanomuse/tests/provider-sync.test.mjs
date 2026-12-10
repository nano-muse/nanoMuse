import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  ProviderSync,
  canonicalSyncId,
  isLoopbackUrl,
  providerPayloadHash,
} from '../lib/provider-sync.js'
import { RelayError } from '../lib/relay.js'

function makeLocal(initial = []) {
  const map = new Map(initial.map((e) => [e.syncId, e]))
  const applied = []
  const removed = []
  return {
    map,
    applied,
    removed,
    async listSyncable() {
      return [...map.values()]
    },
    async resolveByLocalId(localId) {
      return [...map.values()].find((e) => e.localId === localId)
    },
    async applyRemote(record) {
      applied.push(record)
      map.set(record.id, {
        localId: record.id,
        syncId: record.id,
        updatedAt: record.updatedAt * 1000,
        payload: {
          provider: record.provider ?? 'custom',
          label: record.label ?? '',
          protocol: record.protocol ?? 'openai',
          baseUrl: record.baseUrl ?? '',
          appendV1: record.appendV1 ?? false,
          apiKey: record.apiKey ?? '',
          models: record.models ?? [],
          customModels: record.customModels ?? false,
          capabilities: record.capabilities ?? ['chat'],
          customUserAgent: record.customUserAgent ?? '',
          azureMode: record.azureMode ?? false,
          enabled: record.enabled !== false,
        },
      })
    },
    async removeRemote(syncId) {
      removed.push(syncId)
      map.delete(syncId)
    },
  }
}

describe('ProviderSync helpers', () => {
  it('identifies loopback URLs and allows remote/LAN URLs', () => {
    assert.equal(isLoopbackUrl('http://localhost:11434/v1'), true)
    assert.equal(isLoopbackUrl('http://127.0.0.1:8080/v1'), true)
    assert.equal(isLoopbackUrl('http://127.0.1.1:8000/v1'), true)
    assert.equal(isLoopbackUrl('http://[::1]:11434/v1'), true)
    assert.equal(isLoopbackUrl('http://0.0.0.0:11434/v1'), true)
    assert.equal(isLoopbackUrl('http://ollama.localhost:11434/v1'), true)
    assert.equal(isLoopbackUrl('ftp://example.com/v1'), true)
    assert.equal(isLoopbackUrl(''), true)
    assert.equal(isLoopbackUrl('https://api.openai.com/v1'), false)
    assert.equal(isLoopbackUrl('https://relay.example.com/v1'), false)
    assert.equal(isLoopbackUrl('http://192.168.1.20:11434/v1'), false)
  })

  it('produces cross-platform canonical sync IDs', () => {
    assert.equal(
      canonicalSyncId('bailian', 'openai', 'https://dashscope.aliyuncs.com/compatible-mode/v1', ['https://dashscope.aliyuncs.com/compatible-mode/v1']),
      'bailian',
    )
    assert.equal(
      canonicalSyncId('gemini', 'gemini', 'https://generativelanguage.googleapis.com/v1beta', ['https://generativelanguage.googleapis.com/v1beta/openai']),
      'gemini',
    )
    assert.equal(
      canonicalSyncId('xai', 'openai', 'https://api.x.ai/v1', ['https://api.x.ai/v1']),
      'xai',
    )
    const a = canonicalSyncId('custom', 'openai', 'https://relay.example.com/v1')
    const b = canonicalSyncId('custom', 'openai', 'https://RELAY.EXAMPLE.COM')
    assert.equal(a, b)
    assert.match(a, /^custom-[0-9a-f]{12}$/)
    // Catalogue vendor pointed at a third-party proxy gets a custom hash ID
    const proxy = canonicalSyncId('openai', 'openai', 'https://proxy.example.com/v1', ['https://api.openai.com/v1'])
    assert.match(proxy, /^custom-[0-9a-f]{12}$/)
  })
})

describe('ProviderSync', () => {
  it('pulls remote providers, pushes missing local providers, and skips unchanged duplicates', async () => {
    const local = makeLocal([
      {
        localId: 'bailian',
        syncId: 'bailian',
        updatedAt: 1700000100000,
        payload: {
          provider: 'bailian',
          label: 'Bailian',
          protocol: 'openai',
          baseUrl: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
          appendV1: true,
          apiKey: 'sk-bailian',
          models: ['qwen-max'],
          customModels: false,
          capabilities: ['chat', 'vision'],
          enabled: true,
        },
      },
    ])
    const puts = []
    let rev = 1
    const relay = {
      async providers() {
        return {
          enabled: true,
          rev,
          count: 1,
          providers: [
            {
              id: 'custom-abcdef012345',
              rev: 1,
              updatedAt: 1700000000,
              device: 'phone-1',
              deleted: false,
              provider: 'custom',
              label: 'My Relay',
              protocol: 'openai',
              baseUrl: 'https://relay.example.com/v1',
              appendV1: true,
              apiKey: 'sk-relay-secret',
              models: ['gpt-5.4'],
              customModels: true,
              capabilities: ['chat'],
              enabled: true,
            },
          ],
        }
      },
      async putProvider(_tok, id, payload) {
        puts.push({ id, payload })
        rev += 1
        return { id, rev, updatedAt: 1700000200, device: 'mac-1', deleted: false, changed: true }
      },
      async setProvidersSyncEnabled() { throw new Error('unused') },
      async deleteProviderSync() { throw new Error('unused') },
      async wipeProvidersSync() { throw new Error('unused') },
    }
    const sync = new ProviderSync(relay, local, () => 'mac-1', async () => 'nm_tok')
    await sync.syncAll()
    assert.equal(local.applied.length, 1)
    assert.equal(local.applied[0].id, 'custom-abcdef012345')
    assert.equal(puts.length, 1)
    assert.equal(puts[0].id, 'bailian')
    assert.equal(sync.view().count, 2)

    // Second push of unchanged local provider is skipped
    await sync.pushByLocalId('bailian')
    assert.equal(puts.length, 1)
  })

  it('applies remote tombstones and pushes local deletions', async () => {
    const local = makeLocal([
      {
        localId: 'deepseek',
        syncId: 'deepseek',
        updatedAt: 1700000000000,
        payload: {
          provider: 'deepseek',
          label: 'DeepSeek',
          protocol: 'openai',
          baseUrl: 'https://api.deepseek.com/v1',
          appendV1: true,
          apiKey: 'sk-ds',
          models: ['deepseek-chat'],
          customModels: false,
          capabilities: ['chat'],
          enabled: true,
        },
      },
    ])
    const deletedIds = []
    const relay = {
      async providers() {
        return {
          enabled: true,
          rev: 4,
          count: 0,
          providers: [
            { id: 'deepseek', rev: 4, updatedAt: 1700000500, device: 'phone-1', deleted: true },
          ],
        }
      },
      async putProvider() { throw new Error('unused') },
      async setProvidersSyncEnabled() { throw new Error('unused') },
      async deleteProviderSync(_tok, id) {
        deletedIds.push(id)
        return { id, rev: 5, updatedAt: 1700000600, device: 'mac-1', deleted: true, changed: true }
      },
      async wipeProvidersSync() { throw new Error('unused') },
    }
    const sync = new ProviderSync(relay, local, () => 'mac-1', async () => 'nm_tok')
    await sync.pull(false)
    assert.deepEqual(local.removed, ['deepseek'])
    await sync.pushDeleted('openrouter')
    assert.deepEqual(deletedIds, ['openrouter'])
  })

  it('handles toggle off/on and deleteRemote without silently re-uploading wiped entries', async () => {
    const local = makeLocal([
      {
        localId: 'openrouter',
        syncId: 'openrouter',
        updatedAt: 1700000000000,
        payload: {
          provider: 'openrouter',
          label: 'OpenRouter',
          protocol: 'openai',
          baseUrl: 'https://openrouter.ai/api/v1',
          appendV1: true,
          apiKey: 'sk-or',
          models: ['openai/gpt-5.4'],
          customModels: false,
          capabilities: ['chat'],
          enabled: true,
        },
      },
    ])
    let enabled = true
    let rev = 1
    let puts = 0
    const relay = {
      async providers() {
        return { enabled, rev, count: enabled ? puts : 0, providers: [] }
      },
      async setProvidersSyncEnabled(_tok, next) {
        enabled = next
        rev += 1
        return { enabled, rev, count: 0 }
      },
      async putProvider(_tok, id) {
        puts += 1
        rev += 1
        return { id, rev, updatedAt: 1700000200, device: 'mac-1', deleted: false, changed: true }
      },
      async deleteProviderSync() { throw new Error('unused') },
      async wipeProvidersSync() {
        rev += 1
        return { enabled, rev, count: 0, deleted: 1 }
      },
    }
    const sync = new ProviderSync(relay, local, () => 'mac-1', async () => 'nm_tok')
    await sync.syncAll()
    assert.equal(puts, 1)

    // Wipe remote: count becomes 0, untouched local row is NOT re-uploaded on syncAll
    const wiped = await sync.deleteRemote()
    assert.equal(wiped.count, 0)
    await sync.syncAll()
    assert.equal(puts, 1)

    // Toggle off -> on clears hashes and re-uploads local provider
    const off = await sync.setEnabled(false)
    assert.equal(off.enabled, false)
    assert.equal(off.count, 0)
    await sync.pushByLocalId('openrouter')
    assert.equal(puts, 1)

    const on = await sync.setEnabled(true)
    assert.equal(on.enabled, true)
    assert.equal(puts, 2)
    assert.ok(providerPayloadHash(local.map.get('openrouter').payload).length === 64)
  })

  it('degrades quietly on older relays returning 404 and respects hub frames', async () => {
    const local = makeLocal()
    let calls = 0
    const relay = {
      async providers() {
        calls += 1
        throw new RelayError(404, 'not_found', 'Not Found')
      },
      async putProvider() { throw new Error('should not run') },
      async setProvidersSyncEnabled() { throw new Error('should not run') },
      async deleteProviderSync() { throw new Error('should not run') },
      async wipeProvidersSync() { throw new Error('should not run') },
    }
    const sync = new ProviderSync(relay, local, () => 'mac-1', async () => 'nm_tok')
    await sync.syncAll()
    assert.equal(sync.view().unsupported, true)
    await sync.pull(true)
    assert.equal(calls, 1)

    // Reset + test hub frame filtering
    sync.reset()
    let pulls = 0
    const sync2 = new ProviderSync(
      {
        ...relay,
        async providers() {
          pulls += 1
          return { enabled: true, rev: 7, count: 0, providers: [] }
        },
      },
      local,
      () => 'mac-1',
      async () => 'nm_tok',
    )
    sync2.onHubFrame(7, ['bailian'], 'mac-1')
    await new Promise((r) => setTimeout(r, 15))
    assert.equal(pulls, 0)
    sync2.onHubFrame(7, ['bailian'], 'phone-1')
    await new Promise((r) => setTimeout(r, 20))
    assert.equal(pulls, 1)
    sync2.onHubFrame(8, [], 'phone-1', false)
    assert.equal(sync2.view().enabled, false)

    // refreshState re-probes after an earlier 404 so upgrading the relay clears unsupported
    let upgraded = false
    const upgradingSync = new ProviderSync(
      {
        ...relay,
        async providers() {
          if (!upgraded) throw new RelayError(404, 'not_found', 'Not Found')
          return { enabled: true, rev: 1, count: 0, providers: [] }
        },
      },
      local,
      () => 'mac-1',
      async () => 'nm_tok',
    )
    await upgradingSync.syncAll()
    assert.equal(upgradingSync.view().unsupported, true)
    upgraded = true
    const refreshed = await upgradingSync.refreshState()
    assert.equal(refreshed.unsupported, false)
    assert.equal(refreshed.enabled, true)
  })
})
