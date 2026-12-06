/**
 * The settings dialog, shaped like the Muse desktop's: a grouped nav on the
 * left — the everyday pages first (General, Account, Models, Agents,
 * Devices), then an *Advanced* group with every page the harness's other
 * plugins add — and the page on the right. It occupies `sidebar.settings`
 * (declared by our sidebar) and declares the `settings.*` seats the stock
 * shell declared, so every plugin's section, header action and onboarding
 * step lands as before; the General page is ours too and declares
 * `settings.general.item`, so the harness's own rows (permissions, language,
 * appearance, shortcuts…) mount in it. The onboarding coordinator mounts one
 * step while the main session is blank, as the stock shell did.
 */
import { useModalLayer } from '@deepseek-ai/dsh-client-ui-primitives'
import { createElement as h, Fragment, useCallback, useEffect, useId, useRef, useState, useSyncExternalStore, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { UpdateRow, AutomaticUpdateRow } from './About.tsx'
import { openStar } from './AccountPage.tsx'
import { call, type CloudStatus, type Translate, failureText } from './api.ts'
import { Avatar } from './Avatar.tsx'
import { openLink } from './bridge.ts'
import { settingsBus } from './bus.ts'
import { IconArchive, IconChevronLeft, IconChevronRight, IconClose, IconCpu, IconDatabase, IconDevices, IconFolder, IconHand, IconHelp, IconImage, IconKey, IconLink, IconLogOut, IconMessage, IconMic, IconPuzzle, IconScale, IconSearch, IconSettings, IconShield, IconSliders, IconSparkle, IconUser, IconVideo, IconWallet } from './icons.tsx'
import { openShortcutsReference } from './keys.ts'
import { useLive } from './live.ts'
import { ANNOUNCEMENTS_SECTION } from './Announcements.tsx'
import type { RenderSlot } from './MuseSidebar.tsx'
import { DATA_SECTION, REPO_URL } from './panels.ts'
import { AppBehaviorRows, ConversationRows, DeveloperRows, HotkeyField } from './Sections.tsx'
import { clearMarks, filterPages, hitLabel, markMatches, queryWords } from './settings-search.ts'
import { SKILLS_SECTION } from './Skills.tsx'

/** The pages that make up the everyday group, in Muse's order; the rest are Advanced. */
export const COMPUTER_SECTION = 'nanomuse-computer'
export { DATA_SECTION }
export const HELP_SECTION = 'nanomuse-help'
export const LEGAL_SECTION = 'nanomuse-legal'
export const WALLET_SECTION = 'nanomuse-wallet'
export const STORAGE_SECTION = 'nanomuse-storage'
export const CHANNELS_SECTION = 'nanomuse-channels'
export const HARNESS_SECTION = 'nanomuse-harness'
/** Desk-B's Media page (image and video models), as registered in `index.ts`. */
const MEDIA_SECTION = 'nanomuse-media'
/** Settings → Models (0.1.41): the four slots, right after General. */
const MODELS_SECTION = 'nanomuse-models'
const PRIMARY: readonly string[] = ['general', MODELS_SECTION, 'nanomuse-connectors', SKILLS_SECTION, COMPUTER_SECTION, MEDIA_SECTION, 'nanomuse-files', 'nanomuse-dictation', WALLET_SECTION, STORAGE_SECTION, 'nanomuse-permissions', CHANNELS_SECTION, 'nanomuse-devices', DATA_SECTION, ANNOUNCEMENTS_SECTION, HELP_SECTION, LEGAL_SECTION]

export interface SectionRow {
  id: string
  order: number
  label: string
}
export interface OnboardingStep {
  id: string
  order: number
}

import { type ShellStore } from './settings-shell.ts'
export { createShellStore, type ShellState, type ShellStore } from './settings-shell.ts'

/** The id our onboarding step is registered under (the shipped one, so the coordinator shows ours in that turn). */
const ONBOARDING_STEP = 'deepseek-official'

export interface MuseSettingsProps {
  t: Translate
  store: ShellStore
  renderSlot: RenderSlot
  useSections<S>(selector: (rows: readonly SectionRow[]) => S): S
  useOnboardingSteps<S>(selector: (rows: readonly OnboardingStep[]) => S): S
  /** The sessions store share, when the host passes it; without it onboarding runs once at boot. */
  useSessions?: (<S>(selector: (state: { phase: string; byId: Record<string, { blank: boolean; origin?: string; retainedBy: { mainView?: number } }> }) => S) => S) | undefined
}

function navIcon(id: string): ReactNode {
  switch (id) {
    case 'general': return h(IconSliders, { size: 16 })
    case 'nanomuse-cloud': return h(IconUser, { size: 16 })
    case 'models': return h(IconDatabase, { size: 16 })
    case MODELS_SECTION: return h(IconDatabase, { size: 16 })
    case 'agent-presets': return h(IconSparkle, { size: 16 })
    case 'nanomuse-devices': return h(IconDevices, { size: 16 })
    case COMPUTER_SECTION: return h(IconHand, { size: 16 })
    case MEDIA_SECTION: return h(IconVideo, { size: 16 })
    case 'nanomuse-connectors': return h(IconLink, { size: 16 })
    case SKILLS_SECTION: return h(IconPuzzle, { size: 16 })
    case 'nanomuse-files': return h(IconFolder, { size: 16 })
    case 'nanomuse-dictation': return h(IconMic, { size: 16 })
    case 'nanomuse-permissions': return h(IconShield, { size: 16 })
    case DATA_SECTION: return h(IconShield, { size: 16 })
    case WALLET_SECTION: return h(IconWallet, { size: 16 })
    case STORAGE_SECTION: return h(IconKey, { size: 16 })
    case CHANNELS_SECTION: return h(IconMessage, { size: 16 })
    case HARNESS_SECTION: return h(IconSliders, { size: 16 })
    case HELP_SECTION: return h(IconHelp, { size: 16 })
    case ANNOUNCEMENTS_SECTION: return h(IconMessage, { size: 16 })
    case LEGAL_SECTION: return h(IconScale, { size: 16 })
    case 'plugins': return h(IconPuzzle, { size: 16 })
    case 'archived-sessions': return h(IconArchive, { size: 16 })
    case 'account': return h(IconCpu, { size: 16 })
    default: return h(IconSettings, { size: 16 })
  }
}

interface PanelProps {
  /** The page the current one was opened from, when a link on it brought us here. */
  from: string | undefined
  onBack: () => void
  t: Translate
  rows: readonly SectionRow[]
  renderSlot: RenderSlot
  activeId: string | undefined
  onSelect(id: string): void
  onClose(): void
}

function SettingsPanel({ t, rows, renderSlot, activeId, from, onSelect, onBack, onClose }: PanelProps): ReactNode {
  const live = useLive()
  const [signingOut, setSigningOut] = useState(false)
  const [query, setQuery] = useState('')
  const [hits, setHits] = useState<{ element: HTMLElement; label: string }[]>([])
  const titleId = useId()
  const panel = useRef<HTMLDivElement>(null)
  const body = useRef<HTMLDivElement>(null)
  const nav = useRef<HTMLElement>(null)
  useModalLayer(panel, true, onClose)

  const active = rows.find((r) => r.id === activeId)?.id ?? rows[0]?.id
  const primary = PRIMARY.map((id) => rows.find((r) => r.id === id)).filter((r): r is SectionRow => r !== undefined)
  const advanced = rows.filter((r) => !PRIMARY.includes(r.id))
  const searching = queryWords(query).length > 0
  // the pages whose title answers the query, in the order the nav lists them
  const pageHits = filterPages([...primary, ...advanced], query)
  const matching = new Set(searching ? pageHits.map((row) => row.id) : [])

  // the query on the page that is open: the words that match are marked where they
  // stand and listed under the field, so a setting is found by its own words
  const asked = useRef('')
  useEffect(() => {
    const root = body.current
    if (root === null) {
      setHits([])
      return
    }
    const marked = markMatches(root, query)
    // a row's title and the line under it are one hit, not two
    const grouped = new Map<HTMLElement, { element: HTMLElement; label: string }>()
    for (const element of marked) {
      const key = element.parentElement ?? element
      if (!grouped.has(key)) grouped.set(key, { element, label: hitLabel(element) })
    }
    setHits([...grouped.values()])
    const first = marked[0]
    if (first !== undefined) first.scrollIntoView({ block: 'center' })
    // the hits are listed at the top of the nav, so the nav goes back to the top
    // when the query starts, or they would be out of sight
    if (query.trim() !== '' && asked.current.trim() === '') nav.current?.scrollTo({ top: 0 })
    asked.current = query
    return () => { clearMarks(root) }
  }, [query, active])

  // the page a link brought us from, named so the way back is one click (a jump into
  // Advanced from Models or General otherwise leaves the person to find the page again)
  const fromRow = from !== undefined && from !== active ? rows.find((r) => r.id === from) : undefined

  const cell = (row: SectionRow) => h('button', {
    key: row.id,
    type: 'button',
    // a page whose title answers the query is marked, the words that matched on
    // the page that is open are marked the same way
    className: `nm-settings-cell${row.id === active ? ' nm-active' : ''}${matching.has(row.id) ? ' nm-match' : ''}`,
    'aria-current': row.id === active ? 'true' : undefined,
    'data-modal-autofocus': row.id === active ? '' : undefined,
    onClick: () => onSelect(row.id),
  }, navIcon(row.id), h('span', { className: 'nm-settings-cell-label' }, row.label))

  const onSearchKey = (event: React.KeyboardEvent) => {
    if (event.key === 'Escape') {
      // the field clears first; an empty field leaves Escape to the dialog
      if (query.trim() === '') return
      event.preventDefault()
      setQuery('')
      return
    }
    if (event.key !== 'Enter') return
    event.preventDefault()
    const page = pageHits[0]
    if (page !== undefined) {
      onSelect(page.id)
      return
    }
    hits[0]?.element.scrollIntoView({ block: 'center' })
  }

  const [signOutError, setSignOutError] = useState<string | undefined>()
  const signOut = () => {
    setSigningOut(true)
    setSignOutError(undefined)
    void call('sign-out', {})
      .then(() => onClose())
      .catch((err: unknown) => setSignOutError(failureText(t, err)))
      .finally(() => setSigningOut(false))
  }

  return createPortal(
    h('div', { className: 'nm-settings-overlay', role: 'presentation' },
      h('div', { className: 'nm-settings-mask', 'aria-hidden': true, onClick: onClose }),
      h('div', { ref: panel, tabIndex: -1, className: 'nm-settings', role: 'dialog', 'aria-modal': true, 'aria-labelledby': titleId, 'data-shortcut-modal': 'settings' },
        h('nav', { ref: nav, className: 'nm-settings-nav' },
          h('div', { className: 'nm-settings-title', id: titleId, tabIndex: -1 }, renderSlot('settings.header', {}, { fallback: t('menuSettings') })),
          // the search: the pages by their title, and the words of the page that is open
          h('div', { className: 'nm-settings-search' },
            h('div', { className: 'nm-settings-search-box' },
              h(IconSearch, { size: 14 }),
              h('input', {
                type: 'text',
                className: 'nm-settings-search-input',
                placeholder: t('settingsSearch'),
                'aria-label': t('settingsSearch'),
                value: query,
                'data-modal-autofocus': '',
                onChange: (e: React.ChangeEvent<HTMLInputElement>) => setQuery(e.currentTarget.value),
                onKeyDown: onSearchKey,
              }))),
          searching
            ? h('div', { className: 'nm-settings-results' },
                hits.length > 0
                  ? h(Fragment, null,
                      h('div', { className: 'nm-settings-group' }, t('settingsSearchOnPage')),
                      hits.map((hit, index) => h('button', {
                        key: `${index}-${hit.label}`,
                        type: 'button',
                        className: 'nm-settings-cell',
                        onClick: () => hit.element.scrollIntoView({ block: 'center' }),
                      }, h('span', { className: 'nm-settings-cell-label' }, hit.label))))
                  : null,
                hits.length === 0 && pageHits.length === 0
                  ? h('div', { className: 'nm-settings-empty' }, t('searchNone'))
                  : null)
            : null,
          primary.map(cell),
          advanced.length > 0 ? h('div', { className: 'nm-settings-group' }, t('navAdvanced')) : null,
          advanced.map(cell),
          live.cloud.signedIn
            ? h('div', { className: 'nm-settings-foot' },
                h('button', { type: 'button', className: 'nm-settings-cell', disabled: signingOut, onClick: signOut },
                  h(IconLogOut, { size: 16 }), h('span', { className: 'nm-settings-cell-label' }, signingOut ? t('signingOut') : t('signOut'))),
                signOutError ? h('div', { className: 'nm-ob-error', role: 'alert', style: { padding: '4px 12px' } }, signOutError) : null)
            : null),
        h('div', { className: 'nm-settings-content' },
          h('div', { className: 'nm-settings-head' },
            fromRow
              ? h('button', { type: 'button', className: 'nm-cn-back nm-settings-back', 'data-testid': 'nm-settings-back', 'aria-label': t('navBackTo', { page: fromRow.label }), onClick: onBack }, h(IconChevronLeft, { size: 16 }), fromRow.label)
              : null,
            renderSlot('settings.action', {}),
            h('button', { type: 'button', className: 'nm-close', onClick: onClose },
              h(IconClose, { size: 14 }),
              h('span', { className: 'nm-hidden' }, renderSlot('settings.close', {}, { fallback: t('close') })))),
          h('div', { ref: body, className: 'nm-settings-body', key: active },
            active !== undefined ? renderSlot('settings.section', { close: onClose }, { only: active }) : null)))),
    document.body)
}

export function MuseSettings(props: MuseSettingsProps): ReactNode {
  const { t, store, renderSlot, useSections, useOnboardingSteps, useSessions } = props
  const { open, activeId, from } = useSyncExternalStore(store.subscribe, store.getSnapshot, store.getSnapshot)
  const rows = useSections((s) => s)
  const steps = useOnboardingSteps((s) => s)
  const [requested, setRequested] = useState<string | undefined>()
  const [completed, setCompleted] = useState<ReadonlySet<string>>(() => new Set())

  // While mounted, the rail's menu and the header's face open the dialog through the bus.
  useEffect(() => {
    settingsBus.open = () => { store.open(); return true }
    settingsBus.openSection = (id) => { store.openSection(id); return true }
    return () => { settingsBus.open = undefined; settingsBus.openSection = undefined }
  }, [store])

  // Onboarding runs while the main session is blank (first boot, or a fresh
  // blank chat with nothing done yet) — exactly the stock coordinator's fact.
  const sessionsBlank = typeof useSessions === 'function'
    ? useSessions((state) => {
        const main = Object.values(state.byId).find((s) => (s.retainedBy.mainView ?? 0) > 0)
        return state.phase === 'ready' && (main === undefined || main.blank)
      })
    : true
  // The phone's `hasSessions`: some chat (not a subagent's) already has messages. The first
  // run reads it to decide whether its pages are due on a ready install.
  const hasSessions = typeof useSessions === 'function'
    ? useSessions((state) => state.phase === 'ready' && Object.values(state.byId).some((s) => !s.blank && s.origin !== 'subagent'))
    : false
  const step = requested !== undefined
    ? steps.find((s) => s.id === requested)
    : sessionsBlank ? steps.find((s) => !completed.has(s.id)) : undefined
  useEffect(() => { if (!sessionsBlank) setCompleted(new Set()) }, [sessionsBlank])
  // Signing out puts the window back to the way it first opened — the welcome
  // screen with Sign in — the way the Muse desktop does; the person can still
  // leave it for a key of their own from there.
  const signedIn = useLive().cloud.signedIn
  const wasSignedIn = useRef(signedIn)
  useEffect(() => {
    if (wasSignedIn.current && !signedIn) {
      store.close()
      setCompleted(new Set())
      const ours = steps.find((s) => s.id === ONBOARDING_STEP) ?? steps[0]
      if (ours) setRequested(ours.id)
    }
    wasSignedIn.current = signedIn
  }, [signedIn, steps, store])
  const stepSeen = useRef(step)
  useEffect(() => {
    const appeared = stepSeen.current === undefined && step !== undefined
    stepSeen.current = step
    if (appeared && open) store.close()
  }, [step, open, store])
  const complete = useCallback((id: string) => {
    setRequested(undefined)
    setCompleted((previous) => (previous.has(id) ? previous : new Set([...previous, id])))
  }, [])
  // Help → "See the first run again" reopens the flow on purpose.
  useEffect(() => {
    settingsBus.openOnboarding = (id) => { store.close(); setRequested(id) }
    return () => { settingsBus.openOnboarding = undefined }
  }, [store])

  return h('div', { className: 'nm-settings-seat' },
    // A real trigger for anything that looks for one (the rail's fallback, assistive tech).
    h('button', { type: 'button', className: 'nm-hidden', 'aria-haspopup': 'dialog', 'aria-expanded': open, onClick: () => store.open() },
      renderSlot('settings.trigger', { wide: false }, { fallback: t('menuSettings') })),
    renderSlot('settings.launcher', {
      wide: false,
      settingsOpen: open,
      openSettings: () => store.open(),
      openOnboarding: (id: string) => { store.close(); setRequested(id) },
    }, { fallback: null }),
    open ? h(SettingsPanel, { t, rows, renderSlot, activeId, from, onSelect: (id) => store.select(id), onBack: () => store.back(), onClose: () => store.close() }) : null,
    step !== undefined
      ? renderSlot('settings.onboarding', {
          stepId: step.id,
          explicit: requested !== undefined,
          hasSessions,
          complete: () => complete(step.id),
          openSection: (id: string) => store.openSection(id),
        }, { only: step.id })
      : null)
}

/**
 * The General page, laid out as Muse's: the account card, usage bars, language,
 * appearance (the mode; no theme-colour swatches, as on the phone), app behaviour,
 * shortcuts, about. The harness's
 * other General rows live on the Advanced › Harness page.
 */
export function makeGeneralSection(t: Translate, version: string) {
  return function GeneralSection({ renderSlot }: { renderSlot: RenderSlot }): ReactNode {
    const live = useLive()
    const [status, setStatus] = useState<CloudStatus | undefined>()
    useEffect(() => {
      let alive = true
      call<CloudStatus>('status').then((s) => { if (alive) setStatus(s) }).catch(() => undefined)
      return () => { alive = false }
    }, [live.cloud.signedIn])
    const account = status?.account
    // the pool in yuan when the relay sends it (0.14+), the token figures otherwise
    const pool = account?.spend && !account.spend.unlimited && account.spend.grant !== undefined && account.spend.grant > 0 ? account.spend : undefined
    const poolLeft = pool ? (pool.left ?? Math.max(0, (pool.grant ?? 0) - pool.total)) : 0
    const fmtYuan = (n: number) => `¥${n.toFixed(n % 1 === 0 ? 0 : 2)}`
    const used = pool
      ? Math.min(100, Math.round((pool.total / (pool.grant ?? 1)) * 100))
      : account && !account.tokens.unlimited && account.tokens.granted > 0 ? Math.min(100, Math.round((account.tokens.used / account.tokens.granted) * 100)) : 0
    const spent = pool ? poolLeft <= 0 : Boolean(account && !account.tokens.unlimited && account.tokens.granted > 0 && account.tokens.remaining <= 0)
    return h('div', { className: 'nm-general nm-section' },
      // the account card
      h('div', { className: 'nm-card' },
        h('button', { type: 'button', className: 'nm-row nm-row-button', onClick: () => { settingsBus.openSection?.('nanomuse-cloud') } },
          h('span', { className: 'nm-row-icon' }, h(Avatar, { size: 28, profile: live.profile, mood: 'idle' })),
          h('div', { className: 'nm-row-main' },
            h('span', { className: 'nm-row-title' }, t('gnAccount')),
            h('span', { className: 'nm-row-sub' }, live.cloud.signedIn ? t('gnAccountSub', { hint: live.cloud.hint }) : t('gnAccountSignIn'))),
          h('span', { className: 'nm-row-chevron' }, h(IconChevronRight, { size: 16 }))),
        // which models draw the pictures and the clips: the Media page, where they are chosen
        h('button', { type: 'button', className: 'nm-row nm-row-button', onClick: () => { if (!settingsBus.openSection?.(MEDIA_SECTION)) settingsBus.openSection?.('nanomuse-cloud') } },
          h('span', { className: 'nm-row-icon' }, h(IconImage, { size: 18 })),
          h('div', { className: 'nm-row-main' },
            h('span', { className: 'nm-row-title' }, t('vrImageVideo')),
            h('span', { className: 'nm-row-sub' }, t('vrImageVideoSub'))),
          h('span', { className: 'nm-row-chevron' }, h(IconChevronRight, { size: 16 })))),
      // usage
      h('h2', null, t('gnUsage')),
      h('div', { className: 'nm-card nm-usage' },
        account
          ? h(Fragment, null,
              h('div', { className: 'nm-usage-row' },
                h('span', { className: 'nm-usage-plan' }, account.member ? t('gnPlanMember') : t('gnPlanFree')),
                h('span', { className: 'nm-usage-pct' }, account.tokens.unlimited ? t('gnUnlimited') : t('gnUsed', { n: used }))),
              account.tokens.unlimited ? null : h('div', { className: 'nm-usage-bar', role: 'progressbar', 'aria-valuenow': used, 'aria-valuemin': 0, 'aria-valuemax': 100 }, h('span', { style: { width: `${used}%` } })),
              h('div', { className: 'nm-usage-fine' }, account.tokens.unlimited ? t('gnUnlimitedSub') : pool ? t('gnLeftYuan', { left: fmtYuan(poolLeft), grant: fmtYuan(pool.grant ?? 0) }) : t('gnRemaining', { n: account.tokens.remaining.toLocaleString() })),
              // near the end of the pool (the relay's 80% heads-up): the ways on are in the account page
              pool && !spent && (pool.warn || used >= 80)
                ? h('button', { type: 'button', className: 'nm-usage-link', style: { background: 'none', border: 0, padding: 0, cursor: 'pointer', font: 'inherit' }, onClick: () => { settingsBus.openSection?.('nanomuse-cloud') } }, t('gnNearlyOut'))
                : null,
              // the pool is spent: the one ask the project makes
              spent
                ? h(Fragment, null,
                    h('button', { type: 'button', className: 'nm-usage-link', style: { background: 'none', border: 0, padding: 0, cursor: 'pointer', font: 'inherit' }, onClick: () => { settingsBus.openSection?.('nanomuse-cloud') } }, t('gnWaysOn')),
                    h('a', { className: 'nm-usage-link', href: REPO_URL, target: '_blank', rel: 'noopener noreferrer', onClick: (e: { preventDefault(): void }) => { e.preventDefault(); openStar() } }, t('gnStarOut')))
                : null)
          : h('div', { className: 'nm-usage-fine' }, live.cloud.signedIn ? t('loading') : t('gnUsageSignedOut'))),
      // language: the harness's own row
      h('div', { className: 'nm-card nm-harness-rows' }, renderSlot('settings.general.item', {}, { only: 'language' })),
      // appearance: the mode (the harness's switch, which carries its own title)
      h('div', { className: 'nm-card nm-harness-rows' }, renderSlot('settings.general.item', {}, { only: 'appearance' })),
      h(ConversationRows, { t }),
      h(AppBehaviorRows, { t }),
      // shortcuts
      h('h2', null, t('gnShortcuts')),
      h('div', { className: 'nm-card' },
        h('div', { className: 'nm-row' },
          h('div', { className: 'nm-row-main' },
            h('span', { className: 'nm-row-title' }, t('gnQuickChat')),
            h('span', { className: 'nm-row-sub' }, t('gnQuickChatSub'))),
          h(HotkeyField, { t })),
        h('button', { type: 'button', className: 'nm-row nm-row-button', onClick: () => openShortcutsReference() },
          h('div', { className: 'nm-row-main' }, h('span', { className: 'nm-row-title' }, t('menuShortcuts'))),
          h('span', { className: 'nm-row-chevron' }, h(IconChevronRight, { size: 16 })))),
      // about
      h('h2', null, t('gnAbout')),
      h('div', { className: 'nm-card' },
        h(UpdateRow, { t, bundle: version }),
        h(AutomaticUpdateRow, { t }),
        // going to GitHub from here counts as the star being done: the asks stop (C1)
        h('button', { type: 'button', className: 'nm-row nm-row-button', onClick: () => openStar(REPO_URL) },
          h('div', { className: 'nm-row-main' },
            h('span', { className: 'nm-row-title' }, t('gnStar')),
            h('span', { className: 'nm-row-sub' }, t('gnStarSub'))),
          h('span', { className: 'nm-row-chevron' }, h(IconChevronRight, { size: 16 })))),
      h(DeveloperRows, { t }))
  }
}

/** Advanced › Harness: every General row the harness and its plugins add, none lost. */
export function makeHarnessSection(t: Translate) {
  return function HarnessSection({ renderSlot }: { renderSlot: RenderSlot }): ReactNode {
    return h('div', { className: 'nm-general nm-section' },
      h('p', null, t('hsLead')),
      h('div', { className: 'nm-card nm-harness-rows' }, renderSlot('settings.general.item', {})))
  }
}
