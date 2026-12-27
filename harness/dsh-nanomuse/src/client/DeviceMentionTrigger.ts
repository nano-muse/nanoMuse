/**
 * `@` mention autocomplete for online devices linked on nanoMuse Cloud.
 * Registers with `dsh-client-ui-input-trigger` above `@file` / `@session` (`order: -10`)
 * so typing `@` in the desktop composer immediately lists online phones and computers.
 */
import type { Translate } from './api.ts'
import { peekLive, subscribeLive, type LiveDevice } from './live.ts'

export interface DeviceMentionCandidate {
  readonly name: string
  readonly label?: string
  readonly description?: string
  readonly section?: string
  readonly value?: string
}

export interface DeviceMentionTriggerSource {
  readonly trigger: '@'
  readonly name: string
  readonly order: number
  readonly showGroupTitle: boolean
  candidates(_session: unknown, req: { query: string }): Promise<readonly DeviceMentionCandidate[]>
  onPick(pick: { candidate: DeviceMentionCandidate }): { text: string } | undefined
  lexicon(): readonly string[]
  subscribeLexicon(_session: unknown, listener: () => void): () => void
}

function onlineOtherDevices(): LiveDevice[] {
  const live = peekLive()
  return live.hub.devices.filter((d) => d.id !== live.hub.deviceId && d.kind !== 'web' && d.online)
}

export function formatDeviceMention(device: Pick<LiveDevice, 'id' | 'name'>, all: readonly Pick<LiveDevice, 'id' | 'name'>[]): string {
  const dup = all.some((other) => other.id !== device.id && other.name.toLowerCase() === device.name.toLowerCase())
  return dup ? `@${device.name} [${device.id}] ` : `@${device.name} `
}

export function buildDeviceMentionCandidates(
  t: Translate,
  query: string,
  devices: readonly LiveDevice[] = onlineOtherDevices(),
): DeviceMentionCandidate[] {
  const q = query.trim().toLowerCase()
  const matched = devices
    .filter((d) => !q || d.name.toLowerCase().includes(q) || d.id.toLowerCase().includes(q))
    .sort((a, b) => {
      const aPrefix = q && a.name.toLowerCase().startsWith(q) ? 0 : 1
      const bPrefix = q && b.name.toLowerCase().startsWith(q) ? 0 : 1
      if (aPrefix !== bPrefix) return aPrefix - bPrefix
      return a.name.localeCompare(b.name)
    })
  const section = t('otherDevices')
  return matched.map((d) => ({
    name: d.name,
    label: d.name,
    description: [d.os || d.kind, t('deviceOnline')].filter(Boolean).join(' · '),
    section,
    value: formatDeviceMention(d, devices),
  }))
}

export function createDeviceMentionSource(t: Translate): DeviceMentionTriggerSource {
  return {
    trigger: '@',
    name: 'nanomuse-devices',
    order: -10,
    showGroupTitle: false,
    async candidates(_session, req) {
      return buildDeviceMentionCandidates(t, req.query)
    },
    onPick({ candidate }) {
      if (!candidate.value) return undefined
      return { text: candidate.value }
    },
    lexicon() {
      return onlineOtherDevices().map((d) => d.name)
    },
    subscribeLexicon(_session, listener) {
      let prev = ''
      return subscribeLive((live) => {
        const next = live.hub.devices
          .filter((d) => d.id !== live.hub.deviceId && d.kind !== 'web' && d.online)
          .map((d) => `${d.id}:${d.name}`)
          .join('\n')
        if (next === prev) return
        prev = next
        listener()
      })
    },
  }
}
