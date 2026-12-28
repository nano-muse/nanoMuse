import { createElement as h, useEffect, useState, useSyncExternalStore, type ReactNode } from 'react'
import { AnnouncementStore, announcementAge, announcementReceipt, announcementText, announcementURL, currentAnnouncements, type Announcement, type AnnouncementFeed } from '../announcements.ts'
import { call, type Translate } from './api.ts'
import { openLink } from './bridge.ts'
import { IconBell, IconChevronRight, IconClose } from './icons.tsx'
import { useLive } from './live.ts'
import { Sheet } from './ui.tsx'

export const ANNOUNCEMENTS_SECTION = 'nanomuse-announcements'
const store = new AnnouncementStore({
  getItem: key => window.localStorage.getItem(key),
  setItem: (key, value) => window.localStorage.setItem(key, value),
}, () => call<AnnouncementFeed & { scope: string }>('announcements'))

/** Runs once per window. Foreground refreshes never participate in a chat request. */
export function AnnouncementRuntime(): ReactNode {
  const scope = useLive().cloud.announcementScope ?? ''
  useEffect(() => {
    store.setScope(scope)
    const refresh = () => { if (document.visibilityState !== 'hidden') void store.refresh() }
    refresh()
    window.addEventListener('focus', refresh)
    const receiptsChanged = (event: StorageEvent) => {
      if (event.key === null || event.key === 'nanomuse:announcement-receipts') store.reloadReceipts()
    }
    window.addEventListener('storage', receiptsChanged)
    document.addEventListener('visibilitychange', refresh)
    const timer = window.setInterval(refresh, 60_000)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('focus', refresh)
      window.removeEventListener('storage', receiptsChanged)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [scope])
  return null
}

function useAnnouncements() {
  const scope = useLive().cloud.announcementScope ?? ''
  const state = useSyncExternalStore(store.subscribe, store.snapshot)
  const [now, setNow] = useState(Date.now)
  const hasTimed = Boolean(scope && scope === state.scope && state.feed.announcements.some((i) => i.expires_at != null))
  useEffect(() => {
    if (!hasTimed) return
    const tick = () => setNow(Date.now())
    const timer = window.setInterval(tick, 30_000)
    document.addEventListener('visibilitychange', tick)
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', tick) }
  }, [hasTimed])
  const items = scope && scope === state.scope ? currentAnnouncements(state.feed, announcementAge(state, Math.max(now, Date.now()))) : []
  return { state, items }
}

function Detail({ item, t, onClose }: { item: Announcement; t: Translate; onClose(): void }): ReactNode {
  const lang = t('langTag')
  return h(Sheet, { title: announcementText(item.title, lang), closeLabel: t('close'), onClose },
    h('p', { className: 'nm-fine' }, t('annOfficial')),
    h('p', { className: 'nm-announcement-body' }, announcementText(item.body, lang)),
    item.action ? h('button', {
      type: 'button', className: 'nm-row nm-row-button', onClick: () => {
        const url = announcementURL(item.action?.url)
        if (url) openLink(url)
      },
    }, h('span', { className: 'nm-row-main' }, announcementText(item.action.label, lang)), h(IconChevronRight, { size: 16 })) : null)
}

/** A small official card above the composer, separate from agent messages. */
export function AnnouncementBanner({ t }: { t: Translate }): ReactNode {
  const { state, items } = useAnnouncements()
  const [selected, setSelected] = useState<string | null>(null)
  const item = items.find(item => !state.dismissed.includes(announcementReceipt(state.scope, item)))
  const detail = items.find(item => announcementReceipt(state.scope, item) === selected)
  if (!item && !detail) return null
  return h('div', null,
    item ? h('aside', { className: 'nm-headsup nm-announcement', 'aria-label': t('annOfficial') },
      h('span', { className: 'nm-headsup-icon' }, h(IconBell, { size: 16 })),
      h('button', { type: 'button', className: 'nm-announcement-open', onClick: () => setSelected(announcementReceipt(state.scope, item)) },
        h('span', { className: 'nm-fine' }, t('annOfficial')),
        h('span', null, announcementText(item.title, t('langTag'))),
        h('span', { className: 'nm-fine' }, t('annRead'))),
      h('button', { type: 'button', className: 'nm-icon-btn nm-headsup-close', 'aria-label': t('annDismiss'), title: t('annDismiss'), onClick: () => store.dismiss(item) }, h(IconClose, { size: 14 }))) : null,
    detail ? h(Detail, { item: detail, t, onClose: () => setSelected(null) }) : null)
}

export function AnnouncementsSection({ t }: { t: Translate }): ReactNode {
  const { state, items } = useAnnouncements()
  const [selected, setSelected] = useState<string | null>(null)
  const detail = items.find(item => announcementReceipt(state.scope, item) === selected)
  return h('div', { className: 'nm-section' },
    h('p', null, t('annIntro')),
    h('button', { type: 'button', className: 'nm-pill nm-pill-ghost', style: { alignSelf: 'flex-start' }, disabled: state.loading, onClick: () => { void store.refresh(true) } }, t(state.loading ? 'loading' : 'refresh')),
    state.failed ? h('p', { role: 'status' }, t('annUnavailable')) : null,
    !items.length && !state.loading && !state.failed ? h('p', null, t('annEmpty')) : null,
    items.length ? h('div', { className: 'nm-card' }, items.map(item => h('button', {
      key: item.id, type: 'button', className: 'nm-row nm-row-button', onClick: () => setSelected(announcementReceipt(state.scope, item)),
    }, h(IconBell, { size: 18 }),
    h('span', { className: 'nm-row-main' }, h('span', { className: 'nm-row-title' }, announcementText(item.title, t('langTag'))),
      h('span', { className: 'nm-row-sub' }, new Date(item.published_at * 1000).toLocaleDateString(t('langTag')))),
    h(IconChevronRight, { size: 16 })))) : null,
    detail ? h(Detail, { item: detail, t, onClose: () => setSelected(null) }) : null)
}
