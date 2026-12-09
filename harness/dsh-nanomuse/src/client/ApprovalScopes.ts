/** The controls beside the harness approval card for saved permissions and refusal feedback. */
import { appLabel } from '../desk.ts'
import { call, type Translate } from './api.ts'
import { recordApproval } from './prefs.ts'
import { subscribeLive, type PendingApproval } from './live.ts'

const SWEEP_DELAY_MS = 60

export function renderApprovalScopes(t: Translate): () => void {
  let pending: PendingApproval[] = []
  let scheduled: ReturnType<typeof setTimeout> | undefined
  let stopped = false

  /** A card can only answer when exactly one matching request is waiting. */
  const questionFor = (panel: HTMLElement): PendingApproval | undefined => {
    const sessionId = panel.closest('[data-conversation-session]')?.getAttribute('data-conversation-session') ?? ''
    if (!sessionId) return undefined
    const scoped = pending.filter((a) => a.sessionId === sessionId)
    const approval = scoped.length === 1 ? scoped[0] : undefined
    return approval?.app || approval?.acceptsReason ? approval : undefined
  }

  const strip = (approval: PendingApproval): HTMLElement => {
    const node = document.createElement('div')
    node.className = 'nm-ap-scope'
    node.setAttribute('data-nm-approval', approval.id)
    const label = document.createElement('span')
    label.className = 'nm-ap-scope-label'
    label.textContent = t('apScopeLead')
    if (approval.app) node.append(label)
    const button = (text: string, scope: 'schedule' | 'conversation' | 'always') => {
      const b = document.createElement('button')
      b.type = 'button'
      b.className = 'nm-pill nm-pill-ghost nm-pill-sm'
      b.textContent = text
      b.addEventListener('click', () => {
        for (const other of node.querySelectorAll('button')) other.disabled = true
        recordApproval({ at: Date.now(), toolName: approval.toolName, reason: approval.summaryZh || approval.summary, outcome: 'allowed' })
        void call(`approvals/${encodeURIComponent(approval.id)}`, { approved: true, scope, reason: '' }).catch(() => {
          for (const other of node.querySelectorAll('button')) other.disabled = false
        })
      })
      node.append(b)
    }
    if (approval.app) {
      if (approval.scheduleId) button(t('stageAlwaysTask'), 'schedule')
      else button(t('stageAlwaysChat'), 'conversation')
      button(t('stageAlwaysApp', { app: appLabel(approval.app).slice(0, 20) }), 'always')
    }
    if (!approval.acceptsReason) return node
    const decline = document.createElement('details')
    decline.className = 'nm-ap-decline'
    const summary = document.createElement('summary')
    summary.textContent = t('denyWithReason')
    const input = document.createElement('textarea')
    input.className = 'nm-field'
    input.maxLength = 400
    input.rows = 2
    input.placeholder = t('denyReasonPlaceholder')
    input.setAttribute('aria-label', t('denyReasonPlaceholder'))
    const deny = document.createElement('button')
    deny.type = 'button'
    deny.textContent = t('stageDeny')
    deny.className = 'nm-pill nm-pill-ghost nm-pill-sm'
    const status = document.createElement('span')
    status.setAttribute('role', 'status')
    deny.addEventListener('click', () => {
      deny.disabled = true
      status.textContent = ''
      void call(`approvals/${encodeURIComponent(approval.id)}`, { approved: false, reason: input.value }).catch(() => {
        deny.disabled = false
        status.textContent = t('denyReasonFailed')
      })
    })
    decline.append(summary, input, deny, status)
    if (approval.previousRefusal) {
      const history = document.createElement('span')
      history.className = 'nm-ap-scope-label'
      history.textContent = t('previousRefusal', { reason: approval.previousRefusal })
      node.append(history)
    }
    node.append(decline)
    return node
  }

  const sweep = () => {
    scheduled = undefined
    const seen = new Set<HTMLElement>()
    for (const panel of document.querySelectorAll<HTMLElement>('[data-approval-key]')) {
      const approval = questionFor(panel)
      if (!approval) continue
      let node = panel.previousElementSibling as HTMLElement | null
      if (!node?.classList.contains('nm-ap-scope') || node.getAttribute('data-nm-approval') !== approval.id) {
        if (node?.classList.contains('nm-ap-scope')) node.remove()
        node = strip(approval)
        panel.insertAdjacentElement('beforebegin', node)
      }
      seen.add(node)
    }
    // a strip whose card or question is gone
    for (const node of document.querySelectorAll<HTMLElement>('.nm-ap-scope')) if (!seen.has(node)) node.remove()
  }
  const schedule = () => {
    if (scheduled || stopped) return
    scheduled = setTimeout(() => window.requestAnimationFrame(sweep), SWEEP_DELAY_MS)
  }
  /** Whether a mutation is one the strips made themselves: no sweep for those. */
  const ours = (m: MutationRecord): boolean => {
    const target = m.target instanceof Element ? m.target : m.target.parentElement
    if (target?.closest('.nm-ap-scope')) return true
    const nodes = [...m.addedNodes, ...m.removedNodes]
    return nodes.length > 0 && nodes.every((n) => n instanceof Element && n.classList.contains('nm-ap-scope'))
  }
  const observer = new MutationObserver((records) => {
    if (records.some((m) => !ours(m))) schedule()
  })
  observer.observe(document.body, { childList: true, subtree: true })
  const offLive = subscribeLive((live) => {
    const key = live.approvals.map((a) => `${a.id}:${a.app}:${a.scheduleId}`).join('|')
    if (key === pending.map((a) => `${a.id}:${a.app}:${a.scheduleId}`).join('|')) return
    pending = live.approvals
    schedule()
  })
  schedule()
  return () => {
    stopped = true
    observer.disconnect()
    offLive()
    if (scheduled) clearTimeout(scheduled)
    for (const node of document.querySelectorAll<HTMLElement>('.nm-ap-scope')) node.remove()
  }
}
