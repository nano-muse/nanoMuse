import assert from 'node:assert/strict'
import { test } from 'node:test'
import { AnnouncementStore, ANNOUNCEMENT_MAX_BYTES, ANNOUNCEMENT_REFRESH_MS, announcementAge, announcementReceipt, announcementText, announcementURL, currentAnnouncements, fetchAnnouncements, parseAnnouncements } from '../lib/announcements.js'

const notice = (overrides = {}) => ({
  id: 'service-notice', revision: 1, published_at: 100, expires_at: 300,
  title: { en: 'Service update', zh: '服务更新' }, body: { en: '<b>Plain text</b>', zh: '纯文本' },
  action: { url: 'https://example.org/community/', label: { en: 'Community', zh: '社区' } }, ...overrides,
})
const feed = (items = [notice()], now = 200) => ({ announcements: items, server_time: now })
function storage() {
  const data = new Map()
  return { getItem: key => data.get(key) ?? null, setItem: (key, value) => data.set(key, value) }
}

test('notices remain text, use Chinese when available and fall back to English', () => {
  const [item] = parseAnnouncements(feed()).announcements
  assert.equal(announcementText(item.body, 'en'), '<b>Plain text</b>')
  assert.equal(announcementText(item.title, 'zh-CN'), '服务更新')
  assert.equal(announcementText({ en: 'English' }, 'zh'), 'English')
  assert.equal(parseAnnouncements(feed([notice({ title: { en: '😀'.repeat(160) }, body: { en: '😀'.repeat(4000) } })])).announcements.length, 1)
})

test('bad entries do not hide valid notices; duplicate IDs and overlong text are rejected', () => {
  const data = feed([null, notice({ id: '../bad' }), notice({ id: 'long', body: { en: 'x'.repeat(4001) } }), notice(), notice({ revision: 2 })])
  assert.equal(parseAnnouncements(data).announcements.length, 1)
  assert.throws(() => parseAnnouncements(feed(Array(21).fill(notice()))))
  assert.throws(() => parseAnnouncements({ ...feed(), server_time: '200' }))
  assert.equal(parseAnnouncements(feed([notice({ revision: 0 }), notice({ expires_at: 50 })])).announcements.length, 0)
})

test('only HTTPS actions without credentials survive validation', () => {
  for (const url of ['javascript:alert(1)', 'file:///tmp/a', 'http://example.org', 'https://user:password@example.org', 'https://user%40name@example.org']) {
    assert.equal(announcementURL(url), undefined)
    assert.equal(parseAnnouncements(feed([notice({ action: { url, label: { en: 'Open' } } })])).announcements[0].action, null)
  }
  assert.equal(announcementURL('https://example.org/a'), 'https://example.org/a')
})

test('scheduled and expired notices are hidden using server time, including cached notices', () => {
  const data = parseAnnouncements(feed([notice(), notice({ id: 'later', published_at: 250 }), notice({ id: 'old', expires_at: 200 })]))
  assert.deepEqual(currentAnnouncements(data).map(item => item.id), ['service-notice'])
  assert.deepEqual(currentAnnouncements(data, 50_000).map(item => item.id), ['later', 'service-notice'])
  assert.deepEqual(currentAnnouncements(data, 100_000), [])
})

test('relay fetch uses a public GET, no credential, bounded timeout and no redirect', async () => {
  let args
  const result = await fetchAnnouncements('https://example.org/relay/', async (...received) => {
    args = received
    return Response.json(feed())
  })
  assert.equal(args[0], 'https://example.org/relay/v1/announcements')
  assert.deepEqual(args[1].headers, { accept: 'application/json' })
  assert.equal(args[1].credentials, 'omit')
  assert.equal(args[1].redirect, 'error')
  assert.ok(args[1].signal instanceof AbortSignal)
  assert.equal(result.announcements.length, 1)
})

test('relay fetch rejects oversized chunks even with a false Content-Length', async () => {
  let cancelled = false
  const response = new Response(new ReadableStream({
    start(controller) { controller.enqueue(new Uint8Array(ANNOUNCEMENT_MAX_BYTES + 1)) },
    cancel() { cancelled = true },
  }), { headers: { 'content-length': '1' } })
  await assert.rejects(fetchAnnouncements('https://example.org', async () => response), /too large/)
  assert.equal(cancelled, true)
  await assert.rejects(fetchAnnouncements('https://example.org', async () => new Response('unavailable', { status: 503 })))
})

test('refresh is deduplicated and throttled; explicit refresh can withdraw a cached notice', async () => {
  let now = 1000, calls = 0, data = feed()
  const store = new AnnouncementStore(storage(), async () => { calls++; return { ...data, scope: 'relay-account-a' } }, () => now)
  store.setScope('relay-account-a')
  await Promise.all([store.refresh(), store.refresh()])
  await store.refresh()
  assert.equal(calls, 1)
  now += ANNOUNCEMENT_REFRESH_MS
  await store.refresh()
  assert.equal(calls, 2)
  data = feed([])
  await store.refresh(true)
  assert.equal(calls, 3)
  assert.equal(store.snapshot().feed.announcements.length, 0)
})

test('failed refresh keeps previous valid state without blocking other work', async () => {
  let failing = false
  const store = new AnnouncementStore(storage(), async () => {
    if (failing) throw new Error('offline')
    return { ...feed(), scope: 'a' }
  })
  store.setScope('a')
  await store.refresh()
  failing = true
  await store.refresh(true)
  assert.equal(store.snapshot().loading, false)
  assert.equal(store.snapshot().failed, true)
  assert.equal(store.snapshot().feed.announcements.length, 1)
})

test('account or relay switch drops old in-flight responses and cached notices', async () => {
  const requests = []
  const store = new AnnouncementStore(storage(), () => new Promise(resolve => requests.push(resolve)))
  store.setScope('relay-one-account-a')
  const a = store.refresh()
  store.setScope('relay-two-account-b')
  assert.equal(store.snapshot().feed.announcements.length, 0)
  const b = store.refresh()
  requests[0]({ ...feed(), scope: 'relay-one-account-a' })
  await a
  assert.equal(store.snapshot().loading, true)
  requests[1]({ ...feed([]), scope: 'relay-two-account-b' })
  await b
  assert.equal(store.snapshot().scope, 'relay-two-account-b')
  assert.equal(store.snapshot().feed.announcements.length, 0)
})

test('dismissal persists per relay/account/id/revision and does not hide revised notices', async () => {
  const disk = storage()
  const request = async () => ({ ...feed(), scope: 'relay-account-a' })
  const store = new AnnouncementStore(disk, request)
  store.setScope('relay-account-a')
  store.dismiss(notice())
  const restarted = new AnnouncementStore(disk, request)
  restarted.setScope('relay-account-a')
  assert.ok(restarted.snapshot().dismissed.includes(announcementReceipt('relay-account-a', notice())))
  assert.ok(!restarted.snapshot().dismissed.includes(announcementReceipt('relay-account-b', notice())))
  assert.ok(!restarted.snapshot().dismissed.includes(announcementReceipt('relay-account-a', notice({ revision: 2 }))))
  await restarted.refresh()
  assert.equal(restarted.snapshot().feed.announcements.length, 1, 'settings can reopen dismissed notices')
})

test('unavailable local storage and account changes during fetch fail without throwing into the UI', async () => {
  const store = new AnnouncementStore({ getItem() { throw Error('denied') }, setItem() { throw Error('full') } }, async () => ({ ...feed(), scope: 'other-account' }))
  store.setScope('a')
  store.dismiss(notice())
  await store.refresh()
  assert.equal(store.snapshot().failed, true)
  assert.equal(store.snapshot().feed.announcements.length, 0)
})

test('dismissals from another window are preserved and can be synchronized', () => {
  const disk = storage(), request = async () => ({ ...feed(), scope: 'a' })
  const first = new AnnouncementStore(disk, request), second = new AnnouncementStore(disk, request)
  first.setScope('a'); second.setScope('a')
  first.dismiss(notice())
  second.dismiss(notice({ id: 'second' }))
  first.reloadReceipts()
  assert.equal(first.snapshot().dismissed.length, 2)
  assert.equal(second.snapshot().dismissed.length, 2)
})

test('wall-clock rollback does not prolong cached notices or prevent refreshing', async () => {
  let wall = 1_000_000, mono = 1000, calls = 0
  const store = new AnnouncementStore(storage(), async () => { calls++; return { ...feed(), scope: 'a' } }, () => wall, () => mono)
  store.setScope('a'); await store.refresh()
  wall -= 3_600_000; mono += 100_000
  assert.deepEqual(currentAnnouncements(store.snapshot().feed, announcementAge(store.snapshot(), wall, mono)), [])
  mono += ANNOUNCEMENT_REFRESH_MS
  await store.refresh()
  assert.equal(calls, 2)
})
