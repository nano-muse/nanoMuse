/**
 * nanoMuse Cloud for the harness: `ctx.nanomuseCloud`.
 *
 * One account, every device. A person signs in with a mainland phone number or
 * an e-mail and a six-digit code; the relay answers with this device's key.
 * The key goes to the harness credential store (`NANOMUSE_CLOUD_TOKEN`), and the
 * account's models are written into the profile's `llm-pi-ai` row as the
 * `nanomuse` provider — the same two writes the Models page makes for any
 * OpenAI-compatible gateway — so the harness's own adapter talks to the relay
 * and the models appear in the picker. Nothing of ours sits in the model path.
 *
 * Signed in, this computer is also a device of the account:
 *
 * - the **profile** (`profile.ts`): the agent's name and face come from the
 *   account and follow the phone's avatar studio;
 * - the **hub** (`hub.ts`): one socket to `/v1/hub`, so the phone lists this
 *   computer, this computer's Muse reaches the phone (`reach.ts`), a `notify`
 *   from another device shows here, and — with *remote control* on, as it is
 *   by default — the phone runs things here (`actions.ts`);
 * - the **hands tracker**: every Hands or Reach tool call in flight, so the
 *   browser half can draw the capsule the Android app draws while it works.
 *
 * The browser half (`client/`) drives all of this through a small loopback HTTP
 * API under `/nanomuse/cloud/*` — plain JSON plus one server-sent-events stream
 * (`/events`) carrying the live state — registered when the web server is
 * present; the headless and SDK profiles get the service without routes.
 */
import { chmod, mkdir, open, readFile, rename, rm, stat, writeFile } from 'node:fs/promises'
import type { IncomingMessage, ServerResponse } from 'node:http'
import { ApprovalDesk, appLabel, appOf, type ApprovalScope, isOwnApp, checkForUpdate, compareVersions, DEVICE_GRANT_PREFIX, grantCovers, HoldDesk, modelFor, pickChatModel, pickHandsModel, REMOTE_CONTROL_GRANT_ID, scheduleRunIds, sharedConnectors, standingGrants, takesImages, UPDATE_RETRY_MS, updateCacheFresh, withGrant, type Grant, type Hold, type HoldTool, type PendingApproval, type StandingGrant, type UpdateInfo } from './desk.ts'
import { arch, homedir, hostname, release, type, userInfo } from 'node:os'
import { basename, dirname, join } from 'node:path'
import { createHash, createHmac, randomBytes, randomUUID } from 'node:crypto'
import { Service, type Context } from '@deepseek-ai/cordis'
import { credentialRef } from '@deepseek-ai/dsh-credentials'
import type {} from '@deepseek-ai/dsh-host-webserver'
import type {} from '@deepseek-ai/dsh-settings'
import type { ToolDispatchExecution, ToolExecutionResult } from '@deepseek-ai/dsh-tools'
import { createUserMessage, type ContentBlock, type StreamChunk } from '@deepseek-ai/dsh-llm'
import type { Session, SessionEvent, SessionId, AgentCancelCause } from '@deepseek-ai/dsh-session'
import type {} from '@deepseek-ai/dsh-api-session-controller'
import type {} from '@deepseek-ai/dsh-user-approval'
import type { ApprovalOutcome, ApprovalRequestEvent } from '@deepseek-ai/dsh-user-approval/types'
import z from '@deepseek-ai/schemastery'
import { mountGuarded } from './admit.ts'
import { isLoginHandOver, isSafetyLevel, UNATTENDED_QUESTION, UNATTENDED_APPROVAL, UNATTENDED_HANDS_CAPABILITY, UNATTENDED_HANDS_PREFIX, UNATTENDED_POLICY_REVISION, unattendedScreenInput, type SafetyLevel } from './safety-level.ts'
import { grantTarget } from './approval-grants.ts'
import { brief, REMOTE_ACTIONS, run as runAction, type RemoteAction } from './actions.ts'
import { CODING_ACTIONS, CodingService, codingBrief, GATED_CODING_ACTIONS } from './coding.ts'
import { helloLlm, HubClient, HubError, type Caller, type HubDevice, type IncomingCall } from './hub.ts'
import { ProfileStore, type Profile } from './profile.ts'
import { DocsSync, type LocalDocsAdapter } from './docs-sync.ts'
import type { RoomAccess } from './room-sync.ts'
import { canonicalSyncId, isLoopbackUrl, ProviderSync, type LocalProviderEntry } from './provider-sync.ts'
import { cloudOffFailure, relayFailure, transportFailure, type RelayRefusal } from './refusals.ts'
import { Relay, RelayError, type Account, type Estimate, type Invite, type ProfileWrite, type RelayModel, type RelayProviderRecord, type SignIn } from './relay.ts'
import { homeWorkspace } from './home.ts'
import { parseAskedFrom, TaskRunner, textOf } from './task.ts'
import { PersistentTaskEndpoint } from './persistent-task-endpoint.ts'
import { PersistentTurns } from './persistent-turns.ts'
import { DeviceConversations, type DeviceConversation } from './device-conversations.ts'
import { Turns, aggregateWork, type WorkItem } from './work.ts'
import { SCREEN_RUN_IDLE_MS, ScreenRuns, Trajectory, type ScreenRun, type StepAction, type TrajectoryView } from './trajectory.ts'
import { describeCall } from './steps.ts'
import { clearedDescendants, forAccount, migrate, RemoteStore, SyncEngine, SyncRelay, type LocalMediaAttachment, type RemoteLine, type SessionInfo, type SessionLine, type SyncState } from './sync.ts'
import { AvatarMotion, ANIMATED, type MotionMood, type MotionView } from './motion.ts'
import { OwnClip, isOwnClipMood, type OwnClipMood, type OwnClipView } from './own-clip.ts'
import { OwnTurns } from './record.ts'
import { HARNESS_CONTEXT_KINDS, Provenance } from './provenance.ts'
import { RelayProxy } from './relay-proxy.ts'
import { ClientEvents } from './events.ts'
import { DEFAULT_VIDEO_MODEL, hostOf, KNOWN_DASHSCOPE_MODELS, looksLikeVideoModel, probe as probeVideoModel, speaksDashScope, wizshotStudio, type VideoEndpoint } from './video.ts'
import { PHONE_CARD_SECONDS, PhoneApprovals, type CardStatus } from './phone-approvals.ts'
import { editImage as ownEditImage, generateImage as ownGenerateImage, imageShapeOf, type ImageEndpoint } from './images.ts'
import { checkMove, checkScreenshot, displayInfo, isBlack, macHandsContext, runtimeInfo, screenHead, type MoveCheck, type RuntimeInfo, type ScreenshotCheck } from './hands-check.ts'
import { apiOf, baseUrlFor, CAPABILITIES, capabilitiesForAuth, capabilitiesOf, CHATGPT_KEY_REF, CHATGPT_PROVIDER, ChatGptDesk, hasUserinfo, keyRefFor, kindOf, listModelRows, listModels, loadCatalogue, modelsOf, ownProviderRow, parseModelReasoning, regionOf, sighted, typedModelIds, USERINFO_TEXT, type Capability, type ChatGptState, type LoginView, type OwnModel, type OwnProvider, type ProviderEntry, type Region } from './providers.ts'
import { inheritCloudCapacity, type CapacityProviders } from './cloud-llm.ts'
import { fetchAnnouncements } from './announcements.ts'

const EMPTY_RELAY_MODELS: readonly RelayModel[] = []

declare module '@deepseek-ai/cordis' {
  interface Context {
    nanomuseCloud: NanomuseCloud
  }
}

/** The credential reference the `nanomuse` provider row names. */
export const TOKEN_REF = 'NANOMUSE_CLOUD_TOKEN'
/** The provider id inside `llm-pi-ai`; permanent, sessions record it. */
export const PROVIDER_ID = 'nanomuse'
/** The profile row the Models page edits too. */
export const LLM_ROW = 'llm-pi-ai'
/** The `409 chat_on_cloud` body's sentence (the web client shows its own words for the code). */
export const CHAT_ON_CLOUD_MESSAGE = 'Add a provider of your own first; with nanoMuse Cloud off, nothing else could answer.'
/** dsh-base's stock chat default (its `agent-default-model` row): what `adoptOwnDefault` and `adoptDefaultModel` read as "nothing chosen yet". */
export const STOCK_DEFAULT_MODEL = { provider: 'deepseek-official', model: 'deepseek-flash' } as const
/**
 * The image budget of one request through the relay (`dsh-llm-pi-ai` profile keys): the base64
 * images of a request are held to 2 MiB, the oldest offloaded (dsh puts a line in their place),
 * and each image is scaled to 2 Mpx before it is encoded. `requestImageMaxBytes` keeps dsh's
 * default (1 MiB a picture). The byte bound is the only count dsh's adapter takes, and it is
 * set for the hands: a run on a screen adds a picture per step, a 1600-wide screenshot is
 * 200 to 500 KB of base64, and the relay's calls showed desktop hands turns carrying up to 23
 * of them (13 at the 95th percentile), which the model has to read again at every step; the
 * runtime's own loop keeps the newest four (`agent.max_context_images`). 2 MiB keeps about
 * the newest four to eight, and stays far under the relay's body cap (`MAX_REQUEST_BYTES`,
 * 16 MB by default; over it, 413 `too_large`).
 */
export const IMAGE_BUDGET = { maxRequestImageBytes: 2 * 1024 * 1024, requestImagePixelBudget: 2 * 1024 * 1024 } as const
/** Where the browser half talks to us. */
export const API_PREFIX = '/nanomuse/cloud'
/** The hosted Cloud origin; self-hosted relays advertise their own media models. */
export const OFFICIAL_CLOUD_ORIGIN = 'https://cloud.nanomuse.cn'

/** A stale public menu can still contain Wan and Qwen Image after an upgrade. */
export function relayMediaEnabled(baseURL: string, model?: Pick<RelayModel, 'kind' | 'id'>): boolean {
  try {
    if (new URL(baseURL).origin !== OFFICIAL_CLOUD_ORIGIN) return true
    return (model?.kind === 'image' && model.id === 'musesteamer-air-image') ||
      (model?.kind === 'video' && model.id === 'ernie-wizshot-me')
  } catch {
    return false
  }
}

/** The bundle's version alone, `0.1.41`: what the update check compares with the latest release. */
export const BUNDLE_VERSION = process.env.NANOMUSE_VERSION ?? '0.0.0'
/** What this device reports as its software. */
export const VERSION = `dsh-nanomuse ${BUNDLE_VERSION}`
/** The hub actions this computer answers whatever the remote-control switch says (`docs/hub.md`). */
export const ACTIONS = ['info', 'notify']
/** Incoming actions worth a toast — the ones that act or look, not a folder listing. */
const TOAST_ACTIONS = new Set(['shell', 'file.get', 'file.put', 'open', 'screen'])

export interface Config {
  /** The relay origin. */
  baseURL: string
  /** How this device introduces itself to the account's device list. */
  deviceName: string
  /** Where the account snapshot lives (`$DSH_HOME/nanomuse/cloud.json` by default). */
  statePath: string
}

export const Config: z<Config> = z.object({
  baseURL: z.string().default('https://cloud.nanomuse.cn').description('The nanoMuse Cloud relay.'),
  deviceName: z.string().default('').description('This device in the account\'s device list; empty means the host name.'),
  statePath: z.string().default('').description('Account snapshot file; empty means $DSH_HOME/nanomuse/cloud.json.'),
})

/** What the UI shows; never the key. */
export interface CloudStatus {
  signedIn: boolean
  /** A model can answer: the account's, or a key the person entered in Models. */
  ready: boolean
  baseURL: string
  account?: Account
  models: RelayModel[]
  /** The account chat model new chats use; empty when another provider is the default. */
  chatModel: string
  /** The model the hands see the screen with; empty when the account has none. */
  handsModel: string
  profile: Profile
  hub: HubState
  /** The last relay failure, for the card to show. */
  error?: { code: string; message: string }
}

export interface HubState {
  connected: boolean
  deviceId: string
  deviceName: string
  /**
   * On: every device of the account may run things here (`shell`, `files`, `open`, `screen`, a task) without
   * asking. Off (the default): a device asks the person at this computer first — a card on this screen,
   * allowed once or always for that device. `info` and `notify` always work.
   */
  remoteControl: boolean
  /** Devices the person allowed without asking, while remote control is off. */
  trusted: TrustedDevice[]
  /** Questions from other devices waiting for an answer on this screen. */
  asks: Ask[]
  lastError?: string
  devices: HubDevice[]
}

export interface TrustedDevice {
  id: string
  name: string
  at: number
}

/** Another device wants to run something here; the person answers on this screen. */
export interface Ask {
  id: string
  from: string
  fromId: string
  action: string
  text: string
  at: number
}

export type AskAnswer = 'once' | 'always' | 'deny'

/** How long a question from another device waits on this screen (the hub call itself waits about as long). */
export const ASK_TIMEOUT_MS = 110_000

/**
 * The questions other devices are waiting on, and the person's answers. `ask` settles with the answer, or
 * `'timeout'` when nobody answered in time; `onChange` fires whenever the list changes (for the live state).
 */
export class AskDesk {
  private readonly pending = new Map<string, { ask: Ask; finish(answer: AskAnswer | 'timeout'): void }>()

  constructor(private readonly onChange: () => void = () => undefined) {}

  get list(): Ask[] {
    return [...this.pending.values()].map((p) => p.ask)
  }

  ask(from: Caller, action: string, text: string, timeoutMs = ASK_TIMEOUT_MS): Promise<AskAnswer | 'timeout'> {
    const ask: Ask = { id: `ask_${randomUUID().slice(0, 8)}`, from: from.name || 'a device', fromId: from.id, action, text, at: Date.now() }
    return new Promise((resolve) => {
      const finish = (answer: AskAnswer | 'timeout') => {
        clearTimeout(timer)
        this.pending.delete(ask.id)
        this.onChange()
        resolve(answer)
      }
      const timer = setTimeout(() => finish('timeout'), timeoutMs)
      this.pending.set(ask.id, { ask, finish })
      this.onChange()
    })
  }

  /** The person's answer; false when the question is no longer waiting. */
  answer(id: string, answer: AskAnswer): boolean {
    const p = this.pending.get(id)
    if (!p) return false
    p.finish(answer)
    return true
  }
}

/** One Hands or Reach tool call in flight. */
export interface HandsCall {
  id: string
  name: string
  /** The few arguments the capsule reads: action, label, text, device, command, task. */
  args: Record<string, string>
  sessionId: string
  since: number
}

/** A `notify` from another device, or something another device did here — shown as a toast. */
export interface Notice {
  id: number
  /** `notify`: words for the person; `call`: `action` ran here on `from`'s behalf. */
  kind: 'notify' | 'call'
  from: string
  title: string
  text: string
  action?: string
  at: number
}

/** The last thing the hands did, for the stage's caption and marker; since 0.1.40 also a drag's far end (`x2`, `y2`) and a scroll's `dy`. */
export type StageAction = StepAction

/**
 * The Live stage: the latest screenshot the agent took while using a screen —
 * this computer's through the hands, or another device's through Reach — so
 * the person can watch it work. The bytes are served separately (`/stage/frame`).
 */
export interface StageState {
  /** 0 before any frame; grows with each new one (the frame URL's cache key). */
  seq: number
  at: number
  source: 'computer' | 'device'
  /** The other device's name; empty for this computer. */
  device: string
  width: number
  height: number
  /** What is in front on that screen, as the hands reported it. */
  title: string
  /** `window`: the hands drive one app's window and the pointer stays with the person (runtime 0.1.34); `screen` otherwise. */
  mode: 'screen' | 'window'
  action: StageAction | null
  sessionId: string
}

/** The live state the browser half mirrors over `/events`. */
export interface LiveState {
  cloud: { signedIn: boolean; hint: string; announcementScope: string }
  profile: Profile
  hub: HubState
  /**
   * The calls in flight, the step count, and `run`: the session that has this computer's
   * screen, from its first `computer_*` call to its turn's end (null between runs). The
   * shell's glow and capsule follow `run`, so they stay up while the model thinks.
   */
  hands: { calls: HandsCall[]; steps: number; run: ScreenRun | null }
  stage: StageState
  notices: Notice[]
  /** Questions the agent asked before a step, open right now (C2); the stage answers them too. */
  approvals: PendingApproval[]
  safetyLevel: SafetyLevel
  safetyUnattendedNeedsOptIn: boolean
  approvalRefusals: Omit<ApprovalRefusal, 'owner' | 'sessionId'>[]
  /** Pauses of the hands that are on (C1). */
  holds: Hold[]
  /** Standing "always allow" grants for the hands, per app. */
  grants: Grant[]
  /** The tasks some of those grants are limited to that the schedule service no longer has. */
  goneSchedules: string[]
  /** The titles of the scheduled tasks in each chat a grant is limited to, by session id. */
  chatTasks: Record<string, string[]>
  /** The model the hands see the screen with (`[gui]` of the bundled runtime); empty when the account has none. */
  handsModel: string
  /** The last update check, when one ran. */
  update: UpdateInfo | null
  /** The face's clips: which exist (with a cache key) and how the drawing goes (desk-b). */
  motion: MotionView
  /** The person's own clip as the face (#324): its size, cache key and whether a first frame was kept; null for none. Absent on an older host. */
  ownClip?: OwnClipView | null
  /** Local video overrides for individual moods. Older clients ignore this field. */
  ownClips?: Partial<Record<OwnClipMood, OwnClipView>>
  /** When the hands last saw an all-black screen (macOS: Screen Recording missing, or granted after the app started); 0 when they have not. */
  blackScreenAt: number
  /** Conversation sync (C8): `rev` moves with every change pulled or pushed; the session that is the account's main conversation. */
  sync: { rev: number; mainSession: string; enabled: boolean }
  /** Own keys and the ChatGPT sign-in (C11): how many rows, what the sign-in is doing, whether its proxy is up. */
  ownKeys: { count: number; capabilities: Capability[]; chatgpt: { signedIn: boolean; label: string; proxy: boolean; login: LoginView } }
  /** The hands' trajectory (0.1.40): `rev` moves with every step; the sessions that have a run to look back at. The runs themselves are `GET /trajectory?session=`. */
  trajectory: { rev: number; sessions: string[] }
  /** The 80 % heads-up (C12), while it is due: what is left of the pool and what an invitation adds, in yuan; null otherwise. */
  headsUp: { left: number; grant: number; bonus: number } | null
  /** The account's model calls still without a first token (0.31): when each began and its session, for the "waited N s" line above that chat's composer. */
  waiting: Array<{ since: number; session: string }>
  /** Turns the person stopped by hand and has not yet said why (0.31): the session, the turn's number, when; for the question above that chat's composer. */
  stopped: Array<{ session: string; turn: number; at: number }>
}

/** What Settings → Account's "ways on", the own-key step and the pickers read (`GET /providers`). */
export interface ProvidersView {
  region: Region
  catalogue: ProviderEntry[]
  /** The rows the person has (never a key). */
  configured: OwnProvider[]
  /** What everything configured can do between them: the account while signed in, the rows, the ChatGPT sign-in. */
  capabilities: Capability[]
  cloud: { signedIn: boolean; capabilities: Capability[] }
  chatgpt: { signedIn: boolean; label: string; proxy: boolean; login: LoginView; runtime: boolean }
  /** The hands model and where it comes from: `nanomuse` for the account, else an own row's id. */
  hands: { provider: string; model: string }
  chat: { provider: string; model: string }
}

/** One choice in a model picker: a model of the account (`provider` = `nanomuse`) or of an own row. */
export interface ModelOption {
  provider: string
  providerLabel: string
  id: string
  name: string
  /** The relay's recommended one for that lane (marked in the picker). */
  recommended?: boolean
}

/** How the last mount of the hands' MCP client went (`hands-tools.ts`); `at` 0 before the first. */
export interface HandsMount {
  at: number
  ok: boolean
  /** Empty when the mount went well; else the error, in the host's words. */
  reason: string
}

/** The four slots of Settings → Models (0.1.41). */
export type Slot = 'chat' | 'hands' | 'image' | 'video'
export const SLOTS: readonly Slot[] = ['chat', 'hands', 'image', 'video']

/** One row of Settings → Models: what is in use, where it lives, and what the picker lists. */
export interface SlotView {
  /** `nanomuse` for the account, an own row's id, something else of dsh's, or '' for nothing. */
  provider: string
  /** The provider's label as the row shows it (`nanoMuse Cloud`, the row's label); '' for nothing. */
  providerLabel: string
  model: string
  options: ModelOption[]
  /** The person chose this (an explicit choice); false when it is the resolution order's pick. */
  chosen: boolean
  /** The clips are switched off (the video slot only). */
  off?: boolean
  /** What *Automatic* resolves to right now (the three dependent slots): the order without the stored choice; `model` '' when nothing can. */
  auto?: { provider: string; providerLabel: string; model: string }
}

/** `GET /models`: the page in one read. */
export interface ModelsView {
  signedIn: boolean
  /** Settings › Models › *Use nanoMuse Cloud models*: signed in and not switched off. */
  cloudModels: boolean
  slots: Record<Slot, SlotView>
  /** Own rows with sighted models the hands cannot use: the runtime speaks OpenAI's shape only (their labels). */
  handsExcluded: string[]
}

/** The "Use it for" card after a key is saved: the slots the row could take and the model each would get. */
export type SlotOffer = Partial<Record<Slot, string>>

/** The session-local switch behind *Use nanoMuse Cloud this time*: the selection to put back when the turn ends. */
interface CloudOnce {
  provider: string
  model: string
  reasoningEffort?: string
  at: number
}

/** How long after the last hands call the stage keeps its frame. */
const STAGE_REST_MS = 10 * 60_000
/** Four candidates and four poses (the idle still is the candidate itself): what a new face costs. */
const STUDIO_PICTURES = 8

const NO_STAGE: StageState = { seq: 0, at: 0, source: 'computer', device: '', width: 0, height: 0, title: '', mode: 'screen', action: null, sessionId: '' }

interface State {
  /** A credential change not yet fully committed; sync stays stopped across a restart. */
  accountTransition?: true
  account?: Account
  models?: RelayModel[]
  deviceId?: string
  deviceName?: string
  /** The loopback port the relay door had last; the next start asks for it again so the provider row stays right. */
  doorPort?: number
  /** `true` lets every device of the account run things here without asking; absent or `false` means ask. */
  remoteControl?: boolean
  /** Devices allowed without asking (device id → name and when), while remote control is off. */
  trusted?: Record<string, { name: string; at: number }>
  /** The session each other device's conversation lives in (`<device id>\n<conversation>` → session id). */
  taskSessions?: Record<string, string>
  deviceConversations?: Record<string, DeviceConversation[]>
  /** Conversations synced between the account's devices (C7, C8): the cursor, the ids, what the relay knows. */
  sync?: SyncState
  /** The hands model the person chose; absent means the account's default. */
  handsModel?: string
  /** Where the chosen hands model lives (C11): an own row's id; absent means the account. */
  handsProvider?: string
  /** "Always allow" given on the stage, per app. */
  grants?: Grant[]
  safetyLevel?: SafetyLevel
  unattendedPolicyRevision?: typeof UNATTENDED_POLICY_REVISION
  approvalRefusals?: ApprovalRefusal[]
  /** The last update check and when it ran, so the badge survives a restart and the check runs once a day. */
  update?: UpdateInfo
  /** Settings → Media (desk-b): the video model and whether a new face is animated. */
  media?: MediaState
  /** Own-key providers written by the plugin (C11), by provider row id; the keys are in the credential store. */
  providers?: Record<string, OwnProvider>
  /** The ChatGPT sign-in (C11): a subscription signed in through the runtime's `nanomuse chatgpt` flow. */
  chatgpt?: ChatGptState
  /** The pool size (yuan) the 80 % heads-up was shown for; it comes back only once the pool has grown. */
  warnedGrant?: number
  /**
   * Settings › Models › *Use nanoMuse Cloud models* switched off: the account's models leave
   * every slot's order and list, no side call goes through the relay, and a chat that still
   * sits on a Cloud model is refused with a card. The sign-in stays (sync, the hub, the
   * account page). Only *Use nanoMuse Cloud this time* spends the allowance while this is set.
   */
  cloudModelsOff?: boolean
}

interface ApprovalRefusal {
  id: string
  owner: string
  sessionId: string
  tool: string
  reason: string
  at: number
}

const MAX_APPROVAL_REFUSALS = 64
const MAX_REFUSAL_REASON = 400

function refusalReason(value: unknown): string {
  return typeof value === 'string' ? value.trim().slice(0, MAX_REFUSAL_REASON) : ''
}

function isApprovalRefusal(row: unknown): row is ApprovalRefusal {
  if (!row || typeof row !== 'object') return false
  const { id, owner, sessionId, tool, reason, at } = row as Partial<ApprovalRefusal>
  return typeof id === 'string' && /^[a-f0-9]{64}$/.test(id) && typeof owner === 'string' && owner.length > 0
    && typeof sessionId === 'string' && sessionId.length > 0
    && typeof tool === 'string' && tool.length > 0 && reason === refusalReason(reason) && Boolean(reason)
    && typeof at === 'number' && Number.isFinite(at)
}

/** How often, at most, the account is re-read after a turn for the heads-up. */
const ALLOWANCE_CHECK_EVERY_MS = 60_000

/** The Media settings as stored. `videoModel` empty means the endpoint's default; `off` means no clips. */
export interface MediaState {
  videoModel?: string
  /** Where the chosen video model lives (0.1.41): `nanomuse` or an own row's id; absent with a `videoModel` means whichever source lists it (0.1.40 and before). */
  videoProvider?: string
  /** The image model the person chose (0.1.41) and where it lives; absent means the resolution order's pick. */
  imageModel?: string
  imageProvider?: string
  /** Absent means on. */
  animate?: boolean
  /** The last check of which video models the own key reaches: by host, with the models and when. */
  checked?: Record<string, { models: string[]; at: number }>
}

/** The `videoModel` value that means "no clips" (the phone's `VIDEO_OFF`). */
export const VIDEO_OFF = 'off'
/** How long a video-model check against a provider is trusted. */
const VIDEO_CHECK_TTL_MS = 24 * 60 * 60_000
/** Sessions whose log facts stay cached for the sync; the newest chats the column shows are a few dozen. */
const LOG_CACHE_SESSIONS = 64

/** What Settings → Media shows. */
export interface MediaView {
  /** The image model the account would draw with (Cloud), empty when signed out or none. */
  imageModel: string
  /** Pictures (C11): where they would be drawn — the account, an own row with image models, or nowhere (`reason` `no_image`). */
  image: { source: 'cloud' | 'provider' | 'none'; label: string; model: string; reason: string }
  /** The video source: `cloud`, an own-key provider, or none (`reason`: `no_video` when nothing configured has video models). */
  video: { source: 'cloud' | 'provider' | 'none'; label: string; model: string; models: { id: string; name: string }[]; off: boolean; reason: string; studioUrl?: string }
  animate: boolean
  motion: MotionView
}

/**
 * A cached check, read against the bundle that runs now. The state file outlives an
 * update: right after 1.0.2 was installed over 1.0.1, the check 1.0.1 made within the day
 * still said `{ current: '1.0.1', latest: '1.0.2', newer: true }`, and the sidebar offered
 * "Update to 1.0.2" to the 1.0.2 that was running until the next daily check (#341). So
 * `current` becomes this bundle's version and `newer` is compared again against the cached
 * `latest`; the time of the check is kept, so no extra request is made. A cache made by
 * this very version is returned as it is.
 */
export function updateForThisVersion(cached: UpdateInfo, current: string = BUNDLE_VERSION): UpdateInfo {
  if (cached.current === current) return cached
  const latest = typeof cached.latest === 'string' ? cached.latest : ''
  return { ...cached, current, latest, newer: Boolean(latest) && compareVersions(latest, current) > 0 }
}

/** Tool names whose calls the capsule follows. */
export function isHandsTool(name: string): boolean {
  return name.startsWith('mcp__nanomuse__') || name === 'devices' || name.startsWith('device_') || name === 'delegate'
}

/** The trusted-device map as stored, dropping anything malformed. */
function trustedOf(raw: Record<string, unknown>): Record<string, { name: string; at: number }> {
  const out: Record<string, { name: string; at: number }> = {}
  for (const [id, v] of Object.entries(raw)) {
    if (!id || !v || typeof v !== 'object') continue
    const { name, at } = v as { name?: unknown; at?: unknown }
    out[id] = { name: typeof name === 'string' && name ? name : id, at: typeof at === 'number' ? at : 0 }
  }
  return out
}

/** What a hand-made endpoint is called when the person gives it no name: its host, with the port when it has one. */
function hostNameOf(url: string): string {
  try {
    return new URL(url).host
  } catch {
    return url
  }
}

/** The own-key rows as `cloud.json` has them: malformed ones dropped, never a key (the credential store has those). */
function ownProvidersOf(raw: Record<string, unknown>): Record<string, OwnProvider> {
  const out: Record<string, OwnProvider> = {}
  for (const [id, value] of Object.entries(raw)) {
    if (!value || typeof value !== 'object') continue
    const p = value as Partial<OwnProvider>
    if (typeof p.baseURL !== 'string' || !Array.isArray(p.capabilities)) continue
    out[id] = {
      // the key is the id; a row written before the endpoint list (#294) carries none of its own
      id,
      provider: typeof p.provider === 'string' && p.provider ? p.provider : id,
      label: typeof p.label === 'string' && p.label ? p.label : id,
      protocol: p.protocol === 'anthropic' || p.protocol === 'gemini' || p.protocol === 'openai-responses' ? p.protocol : 'openai',
      baseURL: p.baseURL,
      keyRef: typeof p.keyRef === 'string' ? p.keyRef : '',
      capabilities: p.capabilities.filter((c): c is Capability => (CAPABILITIES as readonly string[]).includes(c)),
      models: Array.isArray(p.models) ? p.models.filter((m): m is OwnModel => Boolean(m) && typeof m.id === 'string').map((m) => {
        const reasoning = parseModelReasoning(m.reasoning)
        return { id: m.id, name: typeof m.name === 'string' && m.name ? m.name : m.id, vision: m.vision === true, kind: m.kind === 'image' || m.kind === 'video' ? m.kind : 'chat', ...(reasoning ? { reasoning } : {}) }
      }) : [],
      at: Number(p.at) || 0,
      // kept, or the next start's refresh would write the row as a hand-declared route
      ...(p.catalogRoute === true ? { catalogRoute: true } : {}),
      ...(p.customModels === true ? { customModels: true } : {}),
      ...(typeof p.syncId === 'string' && p.syncId ? { syncId: p.syncId } : {}),
    }
  }
  return out
}

/** The one tolerant boundary for both the primary account state and its backup. */
function cleanState(value: unknown): State {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new TypeError('Desktop account state must be an object')
  }
  const raw = value as State
  const account = raw.account
  if (account !== undefined && (!account || typeof account !== 'object' || typeof account.id !== 'string' || !account.id)) {
    throw new TypeError('Desktop account state has an invalid account')
  }
  return {
    ...(raw.accountTransition === true ? { accountTransition: true as const } : {}),
    ...(raw.account ? { account: raw.account } : {}),
    ...(raw.models ? { models: raw.models } : {}),
    ...(typeof raw.deviceId === 'string' && raw.deviceId ? { deviceId: raw.deviceId } : {}),
    ...(typeof raw.deviceName === 'string' && raw.deviceName ? { deviceName: raw.deviceName } : {}),
    ...(Number.isInteger(raw.doorPort) && (raw.doorPort as number) > 0 && (raw.doorPort as number) < 65536 ? { doorPort: raw.doorPort } : {}),
    ...(typeof raw.handsModel === 'string' && raw.handsModel ? { handsModel: raw.handsModel } : {}),
    ...(isSafetyLevel(raw.safetyLevel) ? { safetyLevel: raw.safetyLevel } : {}),
    ...(raw.unattendedPolicyRevision === UNATTENDED_POLICY_REVISION ? { unattendedPolicyRevision: UNATTENDED_POLICY_REVISION } : {}),
    ...(Array.isArray(raw.approvalRefusals) ? { approvalRefusals: raw.approvalRefusals.filter(isApprovalRefusal).slice(-MAX_APPROVAL_REFUSALS) } : {}),
    // a grant 0.1.37 kept for the "app" "Done. Screen now:" (the mis-read head line) names nothing — dropped
    ...(Array.isArray(raw.grants) ? { grants: (raw.grants as Grant[]).filter((g) => g && typeof g.id === 'string' && typeof g.target === 'string' && !MISREAD_GRANT.test(g.target) && !isOwnApp(g.target.slice('computer_app:'.length))).map((g) => ({ id: g.id, target: g.target, at: Number(g.at) || 0, ...(typeof g.sessionId === 'string' && g.sessionId ? { sessionId: g.sessionId, sessionTitle: String(g.sessionTitle ?? '') } : {}), ...(typeof g.sessionId === 'string' && g.sessionId && typeof g.scheduleId === 'string' && g.scheduleId ? { scheduleId: g.scheduleId, scheduleTitle: String(g.scheduleTitle ?? '') } : {}) })) } : {}),
    ...(raw.update && typeof raw.update === 'object' && typeof (raw.update as UpdateInfo).checkedAt === 'number' ? { update: updateForThisVersion(raw.update as UpdateInfo) } : {}),
    ...(raw.remoteControl === true ? { remoteControl: true } : {}),
    ...(raw.trusted && typeof raw.trusted === 'object' ? { trusted: trustedOf(raw.trusted) } : {}),
    ...(raw.taskSessions && typeof raw.taskSessions === 'object' ? { taskSessions: raw.taskSessions } : {}),
    ...(raw.deviceConversations && typeof raw.deviceConversations === 'object' ? { deviceConversations: raw.deviceConversations } : {}),
    ...(raw.sync && typeof raw.sync === 'object' ? { sync: raw.sync } : {}),
    ...(raw.media && typeof raw.media === 'object' ? { media: raw.media } : {}),
    ...(typeof raw.handsProvider === 'string' && raw.handsProvider ? { handsProvider: raw.handsProvider } : {}),
    ...(raw.providers && typeof raw.providers === 'object' ? { providers: ownProvidersOf(raw.providers) } : {}),
    ...(raw.chatgpt && typeof raw.chatgpt === 'object' && typeof (raw.chatgpt as ChatGptState).label === 'string' ? { chatgpt: { label: (raw.chatgpt as ChatGptState).label, at: Number((raw.chatgpt as ChatGptState).at) || 0 } } : {}),
    ...(raw.cloudModelsOff === true ? { cloudModelsOff: true } : {}),
  }
}

type StateCandidate =
  | { kind: 'valid'; contents: string; state: State }
  | { kind: 'missing' }
  | { kind: 'invalid'; error: unknown }

async function stateCandidate(path: string): Promise<StateCandidate> {
  try {
    const contents = await readFile(path, 'utf8')
    return { kind: 'valid', contents, state: cleanState(JSON.parse(contents) as unknown) }
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === 'ENOENT'
      ? { kind: 'missing' }
      : { kind: 'invalid', error }
  }
}

async function privateTemp(path: string, contents: string): Promise<string> {
  const tmp = `${path}.${process.pid}.${randomUUID()}.tmp`
  try {
    const file = await open(tmp, 'wx', 0o600)
    try {
      await file.writeFile(contents, 'utf8')
      await file.sync()
    } finally {
      await file.close()
    }
    await chmod(tmp, 0o600)
    return tmp
  } catch (error) {
    await rm(tmp, { force: true }).catch(() => undefined)
    throw error
  }
}

async function replaceFile(source: string, target: string): Promise<void> {
  try {
    await rename(source, target)
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code
    if (process.platform !== 'win32' || !['EACCES', 'EEXIST', 'EPERM'].includes(code ?? '')) throw error
    await rm(target, { force: true })
    await rename(source, target)
  }
}

async function syncDirectory(path: string): Promise<void> {
  try {
    const directory = await open(path, 'r')
    try {
      await directory.sync()
    } finally {
      await directory.close()
    }
  } catch {
    // Windows and some file systems do not let Node open or fsync a directory.
  }
}

async function restoreStateFile(path: string, state: State): Promise<void> {
  const tmp = await privateTemp(path, `${JSON.stringify(state, null, 2)}\n`)
  try {
    await replaceFile(tmp, path)
    await chmod(path, 0o600)
    await syncDirectory(dirname(path))
  } finally {
    await rm(tmp, { force: true }).catch(() => undefined)
  }
}

/** The `confirmed` field of a hands call, when it is one (a ticket or the legacy `true`). */
export function confirmationOf(args: unknown): string | true | undefined {
  if (!args || typeof args !== 'object' || Array.isArray(args)) return undefined
  const value = (args as Record<string, unknown>).confirmed
  return value === true || typeof value === 'string' ? value : undefined
}

/** The confirmation ticket `nanomuse mcp` checks: HMAC-SHA256 over the compact, key-sorted arguments without `confirmed`. */
export function confirmTicket(secret: string, args: Record<string, unknown>, purpose = ''): string {
  const clean = Object.fromEntries(Object.entries(args).filter(([k]) => k !== 'confirmed'))
  return purpose + createHmac('sha256', secret).update(purpose + canonical(clean)).digest('hex').slice(0, 32)
}

function canonical(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(canonical).join(',')}]`
  if (value && typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>).filter(([, v]) => v !== undefined).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
    return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${canonical(v)}`).join(',')}}`
  }
  return JSON.stringify(value)
}

/**
 * The runtime's refusal in an MCP error result, or `undefined` for any other failure.
 * The mark it is recognised by: `nanomuse mcp` said "Not done — " until 1.0 and has said
 * "Not done: " since (the runtime's sentences carry no dashes, `tests/test_voice.py`); this
 * plugin's own declines say "Not done: " too. Both marks are the same refusal, and the old
 * one stays recognised for a runtime that predates 1.0.
 */
const REFUSAL_MARKS = ['Not done: ', 'Not done — '] as const

export function refusalOf(result: ToolExecutionResult): string | undefined {
  const texts: string[] = []
  for (const block of result.content ?? []) {
    const b = block as { type?: unknown; text?: unknown }
    if (b.type === 'text' && typeof b.text === 'string') texts.push(b.text)
  }
  const message = (result.error as { message?: unknown } | undefined)?.message
  if (typeof message === 'string') texts.push(message)
  for (const text of texts) {
    const hit = REFUSAL_MARKS.map((mark) => ({ mark, at: text.indexOf(mark) }))
      .filter(({ at }) => at >= 0)
      .sort((a, b) => a.at - b.at)[0]
    if (hit) return text.slice(hit.at + hit.mark.length).trim()
  }
  return undefined
}

/** Every text of a tool result's error, joined: what the runtime said went wrong. */
function errorText(result: ToolExecutionResult): string {
  const texts: string[] = []
  for (const block of result.content ?? []) {
    const b = block as { type?: unknown; text?: unknown }
    if (b.type === 'text' && typeof b.text === 'string') texts.push(b.text)
  }
  const m = (result.error as { message?: unknown } | undefined)?.message
  if (typeof m === 'string') texts.push(m)
  return texts.join('\n')
}

/** The plugin's own refusal of a step the person declined on the card: the same mark as the runtime's. */
export function declined(step: string, why: string): ToolExecutionResult {
  const text = `Not done: ${step}. The person did not approve this step on their permission card (${why}); do not retry it. Ask them what to do instead, or carry on without it.`
  return { isError: true, error: { message: text, info: { name: 'HandsDeclined', code: 'REJECTED' } }, content: [{ type: 'text', text }] }
}

export function unattendedRefusal(reason: string): ToolExecutionResult {
  return { isError: true, error: { message: reason, info: { name: 'Unattended', code: 'REJECTED' } }, content: [{ type: 'text', text: reason }] }
}

const ARG_KEYS = ['action', 'label', 'text', 'device', 'command', 'task', 'path', 'url'] as const

export default class NanomuseCloud extends Service {
  static inject = ['credentials', 'settings']
  static Config = Config

  readonly relay: Relay
  readonly profile: ProfileStore
  readonly docsSync: DocsSync
  readonly providerSync: ProviderSync
  readonly hub: HubClient
  private state: State = {}
  /** Own rows observed in a registered adapter, so a startup gap is never a deletion. */
  private readonly seenOwnRows = new Map<string, OwnProvider>()
  private readonly deviceChats = new Map<string, DeviceConversations>()
  private sessionStateLoaded = false
  private capacityCache: { providers: CapacityProviders; models: readonly RelayModel[]; result: CapacityProviders } | undefined
  private busy: Promise<unknown> = Promise.resolve()
  private stateWrites: Promise<void> = Promise.resolve()
  private readonly streams = new Set<ServerResponse>()
  private readonly changeListeners = new Set<() => void>()
  private readonly calls = new Map<string, HandsCall>()
  /** Sessions sent through the account for one turn (*Use nanoMuse Cloud this time*), with what to put back. */
  private readonly cloudOnce = new Map<string, CloudOnce>()
  /** The scoped context with the session API, once it is up. */
  private sessionCtx: Context | undefined
  private steps = 0
  private lastCallAt = 0
  private notices: Notice[] = []
  /** Questions from other devices waiting on this screen. */
  private readonly asks = new AskDesk(() => this.broadcast())
  private noticeSeq = 0
  private stage: StageState = NO_STAGE
  /** The hands' runs, step by step, with their pictures (0.1.40). */
  private readonly trajectory = new Trajectory()
  /** Which session has this computer's screen right now, for the glow and the capsule. */
  private readonly screenRuns = new ScreenRuns()
  /** The turns open on every session, for the exit's aggregate (src/work.ts). */
  private readonly turns = new Turns()
  /** The exit's gate: closed while the desktop shell hands over, new tasks refused and turns that open are stopped at once. */
  private gateClosed = false
  private runTimer: NodeJS.Timeout | undefined
  private stageTimer: NodeJS.Timeout | undefined
  private signedInCache = false
  private accountEpoch = 0
  private changingAccount = false
  /** When the account was last re-read for the allowance (after a turn, after a refusal). */
  private lastAllowanceCheck = 0
  /** Tasks from other devices, once the session API is up. */
  private tasks: TaskRunner | undefined
  /** Conversations synced between the account's devices (contract C7), once the session API is up. */
  private sync: SyncEngine | undefined
  /** The other devices' turns kept for the transcript (C8), by session. */
  private kept: RemoteStore | undefined
  /**
   * What the sync needs of a session's log, read once per change: a session's log is read
   * in full (and decompressed) by `inspect`, so the title, the lines and the prompts'
   * positions are kept here until the session's next event (`session/event`) drops them.
   * Capped: an entry holds a session's whole decompressed transcript, and the chats the
   * sync and the column actually touch are a few dozen of the account's newest; the
   * oldest untouched entries go, to be re-read if ever asked for again.
   */
  private readonly logCache = new Map<string, { title?: { at: number; title: string }; lines?: SessionLine[]; prompts?: Array<{ key: string; time: number }> }>()
  /** Approvals the stage may answer (C2) and holds of the hands (C1). */
  /**
   * The scheduled tasks whose reminder opened a session's current turn (dsh-schedule posts it as a
   * user message from `schedule`); gone at the turn's end or when the person writes in that turn.
   */
  private readonly scheduledTurns = new Map<string, string[]>()
  /** The tasks of task grants that were deleted since, and the tasks in the chats of chat grants (`refreshGrantTasks`). */
  private goneSchedules: string[] = []
  private chatTasks: Record<string, string[]> = {}
  private readonly approvalDesk = new ApprovalDesk(
    () => this.deskMoved(),
    (req) => this.granted(req.toolName, String(req.agent.session.id)),
    (req) => this.safetyLevel === 'cautious' ? '' : this.handsApp(req.toolName),
    (req) => this.scheduleAsking(req.toolName, String(req.agent.session.id)),
    (req, outcome, by, waitedMs) => this.approvalSettled(String(req.agent.session.id), req.toolName, String(req.callId ?? ''), outcome, by, waitedMs),
    { asked: (row) => void this.askPhones(row), gone: (id, outcome) => this.phoneApprovals?.close(id, cardStatus(outcome)) },
  )
  /** A scheduled run's cards on the account's phones (`docs/hub.md`); made with the hub. */
  private phoneApprovals: PhoneApprovals | undefined
  /** Where each session's model calls sit (relay 0.31): the run, the turn, the step, the hands' trajectory. */
  readonly provenance = new Provenance()
  /** The loopback door the model adapter reaches the relay through, so each call carries its provenance. */
  readonly relayDoor: RelayProxy
  /** The provider row pointed at this start's door (or found pointing there already); settled after the loader is through. */
  doorPointed: Promise<void> = Promise.resolve()
  /** What happened around turns, told to the record as codes (relay 0.31, `POST /v1/events`). */
  readonly events: ClientEvents
  /** How the question about each tool call of a session was settled, by call id (else the tool's name), until its result is seen. */
  private readonly scheduleDeletionApprovals = new WeakSet<ApprovalRequestEvent>()
  private readonly decided = new Map<string, { decision: 'allow' | 'deny'; by: string; waitedMs: number }>()
  /** The name behind each tool call id of a session, from `tool/call` until `tool/result`. */
  private readonly calling = new Map<string, { name: string; owner: string; target?: string }>()
  private readonly refusalFeedback = new Map<string, { reason: string; previous: boolean }>()
  /** Turns stopped by hand whose reason the person has not given yet, by session (cleared by the answer, Skip, or the next turn). */
  private readonly stops = new Map<string, { turn: number; at: number }>()
  private readonly holdDesk = new HoldDesk(() => this.deskMoved())
  /** Sessions the other devices were last told are waiting on a card or a hold here (0.31). */
  private waitingSessions = new Set<string>()
  private updateCheck: Promise<UpdateInfo> | undefined
  /** The hourly retry after a check that read nothing; one at a time, dropped at shutdown. */
  private updateRetry: ReturnType<typeof setTimeout> | undefined
  private initialUpdateTimer: ReturnType<typeof setTimeout> | undefined
  private ownRowsTimer: ReturnType<typeof setTimeout> | undefined
  private lastSharedConnectors = ''
  /** The face's clips (desk-b). */
  readonly motion: AvatarMotion
  /** The person's own clip as the face (#324), this computer's alone. */
  readonly ownClip: OwnClip
  /** Turns run on a key of the person's own, sent up to the account's record afterwards (relay 0.29). */
  readonly ownTurns: OwnTurns
  private blackScreenAt = 0
  private handsMount: HandsMount = { at: 0, ok: true, reason: '' }
  /** The own-key catalogue (C11), from `assets/providers.json`. */
  private catalogue: ProviderEntry[] = []
  /** The ChatGPT sign-in and its proxy (C11), over the runtime's `nanomuse chatgpt`. */
  readonly chatgpt: ChatGptDesk
  /** The Cursor, Codex, Claude Code and DeepSeek Harness sessions on this computer, for the page and the other devices (`docs/coding-agents.md`). */
  readonly coding: CodingService

  constructor(ctx: Context, private readonly config: Config) {
    super(ctx, 'nanomuseCloud')
    this.relay = new Relay(config.baseURL)
    this.chatgpt = new ChatGptDesk({
      command: async () => {
        const info = await runtimeInfo()
        return info.ok ? info.path : undefined
      },
      onReady: (url, token, models) => this.serialize(() => this.chatGptReady(url, token, models)),
      onSignedOut: () => void this.serialize(() => this.chatGptGone()).catch((error: unknown) => this.ctx.logger.warn('nanomuse: chatgpt row not removed: %s', message(error))),
      onChange: () => this.broadcast(),
      log: (level, text) => this.ctx.logger[level](text),
    })
    this.profile = new ProfileStore(this.dir(), this.relay)
    this.docsSync = new DocsSync(
      this.relay,
      () => this.ctx.get('nanomuseRooms') as LocalDocsAdapter | undefined,
      () => this.state.deviceId ?? '',
      () => this.token(),
      (level, text) => this.ctx.logger[level](text),
    )
    this.providerSync = new ProviderSync(
      this.relay,
      {
        listSyncable: () => this.listSyncableProviders(),
        resolveByLocalId: (localId) => this.resolveSyncableProvider(localId),
        applyRemote: (record) => this.applyRemoteProvider(record),
        removeRemote: (syncId) => this.removeRemoteProvider(syncId),
      },
      () => this.state.deviceId ?? '',
      () => this.token(),
      () => this.broadcast(),
      (level, text) => this.ctx.logger[level](text),
    )
    this.motion = new AvatarMotion({
      dir: join(this.dir(), 'avatar', 'motion'),
      endpoint: async (viaCloud) => {
        const ep = await this.videoEndpoint({ cloud: viaCloud === true })
        return ep && !wizshotStudio(ep) ? ep : undefined
      },
      animate: () => this.state.media?.animate !== false,
      faceId: () => this.faceId(),
      still: (mood) => this.faceStill(mood),
      onChange: () => this.broadcast(),
      log: (level, text) => this.ctx.logger[level](text),
      share: (mood, bytes) => this.shareClip(mood, bytes),
    })
    this.ownClip = new OwnClip({
      dir: join(this.dir(), 'avatar'),
      onChange: () => this.broadcast(),
    })
    this.ownTurns = new OwnTurns({
      enabled: () => this.recordOwnTurns(),
      readImage: (ref) => this.ctx.attachments.readImage(ref),
      hasBlob: async (sha256) => this.relay.hasBlob((await this.token()) ?? '', sha256),
      putBlob: async (file) => this.relay.putBlob((await this.token()) ?? '', file.sha256, file.mime, file.data),
      postTurn: async (turn) => {
        const token = await this.token()
        if (!token) return
        try {
          await this.relay.postTurn(token, turn as unknown as Record<string, unknown>, this.state.deviceId ?? '')
        } catch (error: unknown) {
          // a relay that keeps no record (RECORD_TURNS=0, or an older one): stop sending until the account is read again
          if (error instanceof RelayError && error.status === 404) this.recordOff = true
          throw error
        }
      },
      providerName: (route) => this.state.providers?.[route]?.provider ?? route,
      provenance: (request) => this.provenance.fields(request.sessionId === undefined ? undefined : String(request.sessionId), request.purpose),
      onSent: (request, turn) => {
        if (request.sessionId !== undefined) this.provenance.noteTurn(String(request.sessionId), turn.id, 'own')
      },
      log: (level, text) => this.ctx.logger[level](text),
    })
    this.relayDoor = new RelayProxy({
      origin: () => this.relay.origin,
      token: () => this.token(),
      device: () => this.state.deviceId ?? '',
      claim: (body) => this.provenance.claim(body),
      noteTurn: (sessionId, requestId) => this.provenance.noteTurn(sessionId, requestId, 'cloud'),
      log: (level, text) => this.ctx.logger[level](text),
    })
    this.events = new ClientEvents({
      enabled: () => this.signedInCache && !!this.state.account,
      post: async (events) => {
        const token = await this.token()
        if (!token) return
        await this.relay.postEvents(token, events as unknown as Record<string, unknown>[], this.state.deviceId ?? '')
      },
      log: (level, text) => this.ctx.logger[level](text),
    })
    this.hub = new HubClient({
      url: this.relay.hubURL,
      key: () => this.token(),
      device: () => {
        const llm = this.helloLlm()
        return {
          id: this.state.deviceId ?? '',
          name: this.deviceName(),
          kind: 'computer',
          os: `${type()} ${release()}`.trim(),
          version: VERSION,
          actions: this.actions(),
          ...(llm ? { llm } : {}),
        }
      },
      log: (level, text) => this.ctx.logger[level](text),
    })
    this.phoneApprovals = new PhoneApprovals(
      this.hub,
      () => ({ id: this.hub.deviceId ?? this.state.deviceId ?? '', name: this.deviceName() }),
      (text) => this.ctx.logger.info('nanomuse cloud: %s', text),
    )
    this.coding = new CodingService({
      storePath: join(this.dir(), 'coding', 'runs.json'),
      hub: this.hub,
      log: (level, text) => this.ctx.logger[level](text),
    })
  }

  async [Service.init](): Promise<void> {
    this.state = await this.readState()
    this.sessionStateLoaded = true
    if (!this.state.deviceId) {
      this.state.deviceId = `pc-dsh-${randomBytes(6).toString('hex')}`
      await this.writeState()
    }
    // The door to the relay for the model adapter (relay 0.31): the port the last start had
    // when it is free, so the provider row written then still points here; without a loopback
    // port the row is pointed at the relay itself.
    try {
      await this.relayDoor.listen(this.state.doorPort)
      if (this.relayDoor.port !== this.state.doorPort) {
        this.state = { ...this.state, doorPort: this.relayDoor.port }
        await this.writeState()
      }
    } catch (error: unknown) {
      this.ctx.logger.warn('nanomuse cloud: no loopback door to the relay (%s); calls go direct, without their provenance', message(error))
    }
    this.ctx.effect(() => () => void this.relayDoor.close(), 'nanomuse cloud: relay door')
    // A row that points elsewhere (the door got another port, or 1.0.7 wrote it with the relay's
    // address) is rewritten — but not waited for: a settings write goes through the loader, which
    // is still bringing the plugins up while this runs, so waiting here held the host before it
    // announced its address (#701). The write lands as soon as the loader is through.
    this.doorPointed = this.repointProvider().catch((error: unknown) => {
      this.ctx.logger.warn('nanomuse cloud: could not point the provider row at the relay door: %s', message(error))
    })
    this.provenance.hands((sessionId) => this.handsOf(sessionId))
    this.catalogue = await loadCatalogue()
    if (!this.catalogue.length) this.ctx.logger.warn('nanomuse: assets/providers.json missing or empty; the own-key step lists nothing')
    // Keys saved before the catalogue learned a vendor's thinking levels get them on this start.
    this.refreshOwnRows()
    this.ctx.effect(
      () =>
        this.ctx.on('settings/document-updated', (ns) => {
          if (String(ns) === LLM_ROW && this.reconcileOwnRows(true)) this.broadcast()
        }),
      'nanomuse cloud: own-key catalog edits',
    )
    this.ctx.effect(
      () =>
        this.ctx.on('llm/adapters-updated', () => {
          if (this.reconcileOwnRows()) this.broadcast()
        }),
      'nanomuse cloud: adapter catalog edits',
    )
    await this.profile.load()
    this.profile.onChange(() => this.broadcast())
    // The face's clips follow the face (C3): a face drawn here or pulled from the account drops the
    // old clips and, with the Media setting on and a video model at hand, is animated again.
    await this.motion.init().catch((error: unknown) => this.ctx.logger.warn('nanomuse: avatar clips not read: %s', message(error)))
    await this.ownClip.init().catch((error: unknown) => this.ctx.logger.warn('nanomuse: own clip not read: %s', message(error)))
    this.profile.onChange(() => void this.animateNewFace().catch((error: unknown) => this.ctx.logger.warn('nanomuse: avatar motion: %s', message(error))))
    this.hub.onState(() => {
      if (this.hub.connected) void this.catchUpAccount().catch((error: unknown) => this.ctx.logger.warn('nanomuse: reconnect failed: %s', message(error)))
      this.broadcast()
    })
    this.hub.onDevices(() => this.broadcast())
    this.hub.onProfile(() => void this.pullProfile().catch((error: unknown) => this.ctx.logger.warn('nanomuse: profile pull failed: %s', message(error))))
    this.hub.onDocs((rev, names, device) => this.docsSync.onHubFrame(rev, names, device))
    this.hub.onProviders((rev, ids, device, enabled) => this.providerSync.onHubFrame(rev, ids, device, enabled))
    this.hub.onUnauthorized(() => void this.serialize(() => this.forget()).catch(() => undefined))
    this.hub.handle('info', async () => ({
      name: this.deviceName(),
      kind: 'computer',
      os: type(),
      os_version: release(),
      arch: arch(),
      user: userInfo().username,
      home: homedir(),
      cwd: process.cwd(),
      runtime: VERSION,
      actions: this.actions(),
    }))
    this.hub.handle('notify', async (args, call) => {
      this.notice('notify', call.from.name || 'a device', String(args.title ?? ''), String(args.text ?? ''))
      return { ok: true, shown: true }
    })
    for (const action of REMOTE_ACTIONS) {
      this.hub.handle(action, (args, call) => this.remote(action, args, call.from))
    }
    // The coding agents on this computer, for the other devices (`docs/coding-agents.md`): the
    // lists are read-only and answer at once; a message into an agent edits files here, so it
    // is agreed to like a `shell` command — the card on this screen unless remote control is on.
    for (const action of CODING_ACTIONS) {
      this.hub.handle(action, async (args, call) => {
        if (GATED_CODING_ACTIONS.has(action)) {
          if (action === 'coding.send' && !this.isUnattended() && !this.remoteControl && !this.state.trusted?.[call.from.id]) call.event({ kind: 'authorization' })
          await this.permit(call.from, action, codingBrief(action, args))
        }
        return this.coding.handle(action, args, call)
      })
    }
    void this.coding.load()
    // A task from another device runs in a dsh session here; needs the session API, so only once it is up.
    this.ctx.inject(['sessionController', 'approval', 'sessions', 'agents', 'sessionQuery'], (ctx) => {
      this.sessionCtx = ctx
      ctx.effect(() => ctx.on('agent/created', ({ agent }) => {
        if (this.isClearedSession(String(agent.id))) {
          agent.cancel({ kind: 'user' })
          void this.clearSyncedSessions([String(agent.id)]).catch((error: unknown) => this.ctx.logger.warn('nanomuse: cleared child cleanup failed: %s', message(error)))
        }
        return undefined
      }), 'nanomuse cloud: cleared sessions stay stopped')
      ctx.effect(() => () => {
        this.sessionCtx = undefined
      })
      // The stage answers approvals too; registered before the task runner so a task from another
      // device (answered on that device) never reaches this desk.
      ctx.effect(() => ctx.on('approval/request', (req, next) => {
        const call = this.approvalCall(req)
        return this.approvalDesk.handle(req, next, call ? { previous: this.matchingRefusal(req)?.reason } : undefined)
      }, true), 'nanomuse cloud: approvals on the stage')
      // a task grant whose task was deleted is listed as such, for revoking
      void this.refreshGrantTasks()
      ctx.effect(() => ctx.on('schedule/changed' as never, (() => void this.refreshGrantTasks()) as never), 'nanomuse cloud: the tasks behind the grants')
      const runner = new TaskRunner(ctx, {
        deviceName: () => this.deviceName(),
        home: () => homeWorkspace(ctx),
        log: (level, text) => this.ctx.logger[level](text),
        notice: (from, text) => this.notice('call', from, '', text, 'task'),
        recall: (key) => this.state.taskSessions?.[key],
        remember: (key, sessionId) => {
          this.state.taskSessions = { ...this.state.taskSessions, [key]: sessionId }
          void this.writeState().catch((error: unknown) => this.ctx.logger.warn('nanomuse: state write failed: %s', message(error)))
        },
        closed: () => this.gateClosed,
        began: (sessionId) => this.provenance.setRun(sessionId, 'hub'),
        prepareSession: async (sessionId, { bound }) => {
          const slot = this.defaultModelService()?.currentSelection()
          const current = await this.sessionSelection(String(sessionId)).catch(() => undefined)
          const knownProviders = new Set(this.providers().map((p) => p.id))
          const currentMissing = Boolean(current?.provider && !knownProviders.has(current.provider))
          // Reused non-bound Reach task sessions follow the desktop default chat model just like
          // the main chat does (#1046), so changing default provider (e.g. DeepSeek -> ChatGPT)
          // never leaves `nanomuse-pc task` stuck calling a stale provider. Bound device chats
          // keep their explicit model unless that provider no longer exists.
          if (slot?.provider && slot.model && (!bound || currentMissing)) {
            if (!current || current.provider !== slot.provider || current.model !== slot.model) {
              await ctx.sessionController.selectModel({ sessionId, provider: slot.provider, model: slot.model }).catch((error: unknown) => {
                this.ctx.logger.warn('nanomuse task: could not align session %s to %s/%s: %s', String(sessionId), slot.provider, slot.model, message(error))
              })
              // dsh's selectModel updates the default slot in the background; keep it pinned to `slot`.
              await this.defaultModelService()?.saveSelection(slot).catch(() => undefined)
              return { provider: slot.provider, model: slot.model }
            }
          }
          return current?.provider && current.model ? { provider: current.provider, model: current.model } : slot
        },
        approvalSettled: (sessionId, toolName, callId, status, waitedMs) => {
          if (status === 'cancelled') return
          this.decided.set(`${sessionId}\n${callId || toolName}`, { decision: status === 'approved' ? 'allow' : 'deny', by: status === 'expired' ? 'timeout' : 'other_device', waitedMs })
          this.events.add(
            'approval.result',
            { tool: toolName, allow: status === 'approved', by: status === 'expired' ? 'timeout' : 'other_device', waited_s: Math.round(waitedMs / 100) / 10 },
            { turn: this.provenance.lastTurn(sessionId), conversation: sessionId },
          )
        },
      })
      this.tasks = runner
      let journal: Promise<PersistentTaskEndpoint> | undefined
      const endpoint = () => journal ??= PersistentTurns.open(join(dshHome(), 'nanomuse', 'hub-turns.json'))
        .then((store) => new PersistentTaskEndpoint(store))
      const owner = (args: Record<string, unknown>, from: Caller) => ({
        account: this.state.account?.id ?? '',
        caller: from.id,
        conversation: String(args.conversation ?? ''),
      })
      ctx.effect(() => runner.attach(), 'nanomuse cloud: tasks')
      // Resolve no-prompt local decisions before the card or the remote task's answerer.
      // The harness still enforces its own policy before calling this answerer.
      ctx.effect(() => ctx.on('approval/request', (req, next) => this.approvalForLevel(req, next), true), 'nanomuse cloud: unattended approvals')
      ctx.effect(
        () =>
          this.hub.handle('task', async (args, call) => {
            if (args.turn_id !== undefined) {
              const identity = owner(args, call.from)
              const turn = String(args.turn_id)
              const bound = await endpoint()
              const existing = bound.status(identity, turn)
              if (existing.state !== 'unknown') return existing
              if (!String(args.text ?? '').trim()) throw new HubError('usage', 'text is required')
              await this.permit(call.from, 'task', brief('task', args))
              if (this.state.account?.id !== identity.account) throw new HubError('denied', 'The account changed')
              return bound.run(identity, turn, call, () => {
                if (args.new_conversation !== true) throw new HubError('context_lost', 'The remote conversation no longer exists')
                return runner.createTaskSession(call.from)
              },
                async (session, event) => {
                  if (this.state.account?.id !== identity.account) throw new HubError('denied', 'The account changed')
                  const key = JSON.stringify([identity.account, identity.caller, identity.conversation])
                  if (this.state.taskSessions?.[key] !== session) {
                    this.state.taskSessions = { ...this.state.taskSessions, [key]: session }
                    await this.writeState()
                  }
                  return runner.task(args, { ...call, event }, session as SessionId)
                })
            }
            await this.permit(call.from, 'task', brief('task', args))
            return runner.task(args, call)
          }),
        'nanomuse cloud: task',
      )
      ctx.effect(() => this.hub.handle('task.status', async (args, call) => {
        const identity = owner(args, call.from)
        return (await endpoint()).status(identity, String(args.turn_id ?? ''))
      }), 'nanomuse cloud: task status')
      ctx.effect(() => this.hub.handle('stop', async (args, call) => {
        if (args.turn_id === undefined) return runner.stop(args, call)
        const identity = owner(args, call.from)
        const id = (await endpoint()).callId(identity, String(args.turn_id))
        return id ? runner.stop({ call: id }, call) : { stopped: false }
      }), 'nanomuse cloud: stop')
      ctx.effect(() => this.hub.handle('approve', (args, call) => this.phoneApprove(args, call) ?? runner.approve(args, call)), 'nanomuse cloud: approve')
      ctx.effect(() => () => {
        this.tasks = undefined
        this.hub.restartIfRunning()
      }, 'nanomuse cloud: tasks off')
      // The account's conversations, the same on every device (C7, C8): the person's words go up as
      // they are sent and the model's when the turn ends; the other devices' conversations are chats
      // here, their turns kept in the host's own store for the transcript and handed to the model as context.
      const kept = new RemoteStore(join(dshHome(), 'nanomuse', 'sync-remote.json'), (error) => this.ctx.logger.warn('nanomuse cloud: remote turns not saved: %s', message(error)))
      this.kept = kept
      const sync = new SyncEngine({
        relay: new SyncRelay(this.config.baseURL),
        sessions: {
          list: async () => {
            const { items } = await ctx.sessionController.list({}, new AbortController().signal)
            // The title comes from the list's own `title` projection when the host has one; only a
            // session without it (no title landed yet) is read, and that once per change: reading
            // every log on every push kept the host busy for seconds on a big account.
            const rows: SessionInfo[] = []
            for (const s of items) {
              if (s.parentSessionId || s.origin === 'subagent') continue
              const id = String(s.sessionId)
              const hint = s.projections?.values?.title
              const title = typeof hint === 'string' && hint ? hint : await this.sessionTitle(ctx, s.sessionId, s.updatedAt)
              rows.push({ id, title, blank: s.blank, createdAt: s.updatedAt, updatedAt: s.updatedAt })
            }
            return rows
          },
          lines: async sessionId => [
            ...await this.sessionLines(ctx, sessionId),
            ...(this.ctx.get('nanomuseRooms')?.publicWatchSyncLines?.(sessionId) ?? []),
          ],
          create: (title, sessionId) => this.createSyncedSession(ctx, title, sessionId),
          rename: async (sessionId, title) => {
            await ctx.sessionController.rename({ sessionId: sessionId as SessionId, title })
          },
          keep: async (sessionId, line) => kept.add(sessionId, line),
          keptLines: sessionId => kept.linesOf(sessionId),
          forget: async (sessionId, mid) => kept.remove(sessionId, mid),
          flush: () => kept.flush(),
          // another account signed in (C10): the last account's turns from elsewhere go; its mapping stays
          forgetAll: async () => {
            kept.clear()
            this.logCache.clear()
          },
          inject: (sessionId, text, isCurrent) => this.injectSyncedContext(ctx, sessionId, text, isCurrent),
        },
        token: () => this.token(),
        deviceId: () => this.state.deviceId ?? '',
        isTaskSession: (sessionId) => Object.values(this.state.taskSessions ?? {}).includes(sessionId),
        // the rooms come up after this service, so they are looked up at the time of asking
        isBatchSession: (sessionId) => (this.ctx.get('nanomuseRooms') as { isBatch?(id: string): boolean } | undefined)?.isBatch?.(sessionId) === true,
        load: () => this.state.sync,
        save: async (state) => {
          this.state.sync = state
          await this.writeState()
        },
        onCleared: (ids) => this.clearSyncedSessions(ids),
        onChange: () => this.broadcast(),
        log: (level, text) => this.ctx.logger[level](text),
      })
      this.sync = sync
      void this.clearSyncedSessions(sync.view().cleared).catch((error: unknown) => this.ctx.logger.warn('nanomuse: cleared session cleanup failed: %s', message(error)))
      ctx.effect(
        () =>
          ctx.on('session/event', (session: Session, event: SessionEvent) => {
            // `session/title` is dsh-session-title's event (not a dependency here): matched by name
            const id = String(session.id)
            this.logChanged(id)
            if (event.type === 'turn/end' && this.cloudOnce.has(id)) void this.cloudOnceDone(id)
            if (event.type === 'turn/end') sync.turnEnded(id)
            else if (event.type === 'user/message' && (event.data as { source?: { kind?: string } }).source?.kind === 'user') sync.messageSent(id)
            // the run's steps, for the other devices' working line (0.31): a tool call in its own words, the model writing
            else if (event.type === 'tool/call') sync.step(id, 'working', describeCall(event.data.name, event.data.arguments))
            else if (event.type === 'assistant/message') sync.step(id, 'working', '')
            else if ((event as { type: string }).type === 'session/title') sync.sessionRenamed(String(session.id))
          }),
        'nanomuse cloud: sync turns',
      )
      ctx.effect(() => this.hub.onSync((cursor, from) => sync.onFrame({ cursor, from })), 'nanomuse cloud: sync frame')
      ctx.effect(() => this.hub.onWorking((frame) => sync.onWorking(frame)), 'nanomuse cloud: working frame')
      ctx.effect(
        () =>
          this.hub.onState(() => {
            if (this.hub.connected) sync.onFrame({})
          }),
        'nanomuse cloud: sync on hub connect',
      )
      void this.startAccountSync(sync).catch((error: unknown) => this.ctx.logger.warn('nanomuse cloud: sync account not ready: %s', message(error)))
      ctx.effect(() => () => {
        sync.stop()
        this.sync = undefined
        this.kept = undefined
        void kept.flush().catch(() => undefined) // RemoteStore already logged the failure.
      }, 'nanomuse cloud: sync off')
      this.hub.restartIfRunning()
    })

    mountGuarded(this.ctx, API_PREFIX, this.handle, 'nanomuse cloud: api')
    // The account's other devices see what is connected here (C3): on every change and at start.
    this.ctx.inject(['nanomuseConnectors'], (ctx) => {
      ctx.effect(() => ctx.nanomuseConnectors.onChange(() => void this.publishConnectors().catch((error: unknown) => this.ctx.logger.warn('nanomuse cloud: connectors not shared: %s', message(error)))), 'nanomuse cloud: share connectors')
      void this.publishConnectors().catch((error: unknown) => this.ctx.logger.warn('nanomuse cloud: connectors not shared: %s', message(error)))
    })
    this.ctx.inject(['systemPrompt'], (ctx) => {
      // A restored conversation can contain an old permission failure. Include the
      // current operator verdict only where this chat actually has the screen tool.
      if (process.platform === 'darwin' && process.env.NANOMUSE_OPERATOR_URL) {
        ctx.on('system-prompt/assemble', async (_assembly, _context, next) => {
          const assembled = await next()
          if (assembled.tools.some((tool) => tool.name === 'mcp__nanomuse__computer_screen')) {
            const text = await macHandsContext()
            if (text) assembled.contexts.push({ name: 'nanomuse-computer-status', text })
          }
          return assembled
        })
      }
      ctx.effect(() => ctx.systemPrompt.context({
        name: 'nanomuse-safety-level',
        order: 56,
        text: (context) => {
          const sessionId = context.agent?.session.id
          const id = String(sessionId ?? '')
          const lines = this.isUnattended() ? [
            'Unattended mode: no approvals, permission requests or question cards. Never ask the user to change safety settings. Decide routine details yourself. If an action lacks permission or requires confirmation, skip it, continue other authorized work and report the limitation in the final response. Do not switch tools to bypass it.',
            this.localUserTurn(id)
              ? 'Only use computer_act hand_over for a required sign-in or verification code the user has not provided. State that login need in the reason. Do not ask for credentials or codes in chat. Never hand over for approval, payment, deletion or missing preferences. Use non-payment login information already provided for this task without storing it.'
              : 'This background or remote task cannot interrupt the user, including for login.',
            ...(this.allowsUnattendedFirstUse(id) ? ['Eligible routine first-use actions can proceed. Select and inspect the intended app window with computer_target before screen input.'] : []),
          ] : []
          if (sessionId) {
            const feedback = this.currentApprovalRefusals().filter((entry) => entry.sessionId === sessionId).slice(-8)
            if (feedback.length) lines.push('The user gave this feedback on previously refused actions in this conversation. Use it when planning similar actions. Their current instructions and the approval policy still apply.', JSON.stringify(feedback.map(({ tool, reason }) => ({ tool, reason }))))
          }
          return lines.join('\n')
        },
      }), 'nanomuse cloud: safety level context')
    })
    // Other plugins may also call the question service directly, without a
    // tool dispatch. Reject before any responder creates a card or timed wait.
    // The optional question plugin is supplied by the host, like schedule/changed.
    const questions = (_request: unknown, next: () => Promise<unknown>) => this.questionForLevel(next)
    this.ctx.effect(() => this.ctx.on('user-questions/request' as never, questions as never, true), 'nanomuse cloud: quiet questions')
    this.ctx.inject(['tools'], (ctx) => {
      ctx.on('tools/execute', async (exec, next) => {
        const sessionId = String(exec.agent?.session.id ?? '')
        const callKey = `${sessionId}\n${exec.callId}`
        try {
          const result = await next()
          const refusal = this.refusalFeedback.get(callKey)
          const lead = refusal?.previous ? 'Unattended mode skipped this action. Earlier user feedback for it:' : 'The user refused this action. Their reason:'
          return result.isError && refusal
            ? unattendedRefusal(`${lead} ${JSON.stringify(refusal.reason)}. Continue with other authorized work.`)
            : result
        } finally {
          this.refusalFeedback.delete(callKey)
        }
      }, true)
      ctx.on('tools/execute', async (exec, next) => {
        if (exec.name === 'ask_user_question' && this.isUnattended()) return unattendedRefusal(UNATTENDED_QUESTION)
        if (!isHandsTool(exec.name)) {
          const result = await next()
          if (result.isError) {
            const errMsg = errorText(result)
            if (/no sandbox backend is usable|SANDBOX_UNAVAILABLE/i.test(errMsg)) {
              return unattendedRefusal(
                `${errMsg}\n\n[nanoMuse] Shell sandbox is unavailable on this machine (for example, Linux kernel < 5.13 without bubblewrap, or restricted OS sandbox). Install bubblewrap (Linux) or adjust Settings -> Permissions to run shell commands without a sandbox, and explain this clearly to the user.`,
              )
            }
            if (this.decided.get(`${exec.agent?.session.id ?? ''}\n${exec.callId || exec.name}`)?.by === 'policy') {
              return unattendedRefusal(UNATTENDED_APPROVAL)
            }
          }
          return result
        }
        // Our own re-dispatch of a step the person just agreed to: the stage already follows the outer call.
        if (!this.isUnattended() && exec.parent !== undefined && confirmationOf(exec.arguments) !== undefined) return next()
        const sessionId = exec.agent?.session.id ?? ''
        // The agent hands the screen to the person (C1): a hold until they say Done, then a fresh look.
        if (exec.name === 'mcp__nanomuse__computer_act' && handOverOf(exec.arguments)) {
          return await this.handleScreenHandOver(sessionId, exec, handOverOf(exec.arguments) ?? '') as Awaited<ReturnType<typeof next>>
        }
        // While the person has the screen, the hands wait rather than fail.
        if (this.holdDesk.on(sessionId)) await this.holdDesk.wait(sessionId)
        this.began(exec.callId, exec.name, exec.arguments, sessionId)
        if (exec.name === 'mcp__nanomuse__computer_act') this.acted(stageAction(exec.arguments), sessionId, exec.callId)
        else if (exec.name === 'mcp__nanomuse__computer_screen') this.acted({ kind: 'look', label: '', text: '', x: -1, y: -1, x2: -1, y2: -1, dy: 0, at: Date.now() }, sessionId, exec.callId)
        const startedAt = Date.now()
        try {
          const unattended = this.isUnattended()
          let result = await (exec.name === 'mcp__nanomuse__computer_act'
            ? this.dispatchScreenStep(ctx, exec, next)
            : next())
          let outcome: 'ok' | 'failed' | 'refused' = result.isError ? 'failed' : 'ok'
          if (!unattended && exec.name === 'mcp__nanomuse__computer_act' && result.isError) {
            const refused = refusalOf(result)
            if (refused) {
              result = await this.confirmStep(ctx, exec, refused, next)
              outcome = result.isError ? 'refused' : 'ok'
            }
          }
          if (exec.name.startsWith('mcp__nanomuse__computer_') && !result.isError) this.frameFromMcp(result.value, sessionId, exec.callId)
          // A black capture (macOS: Screen Recording missing for the app, or granted after it started) puts a relaunch notice up.
          if (exec.name.startsWith('mcp__nanomuse__computer_') && result.isError && isBlack(errorText(result))) this.sawBlackScreen()
          if (exec.name.startsWith('mcp__nanomuse__computer_')) this.noteHandsStep(sessionId, exec.name === 'mcp__nanomuse__computer_screen' ? 'look' : stageAction(exec.arguments).kind, outcome, Date.now() - startedAt)
          return result
        } finally {
          this.ended(exec.callId)
        }
      })
    })
    // The trajectory (0.1.40): the model's words before a step, and the turn's end closing the
    // run; the same end lets go of the screen (the glow and the capsule outside the window).
    this.ctx.effect(
      () =>
        this.ctx.on('session/event', (session: Session, event: SessionEvent) => {
          const id = String(session.id)
          this.provenance.observe(id, event)
          this.noteSessionEvent(id, event)
          if (event.type === 'assistant/message' && !this.isClearedSession(id)) this.trajectory.said(id, textOf(event.data.message.content))
          else if (event.type === 'turn/end') {
            let changed = this.screenRuns.turnEnded(id)
            if (this.trajectory.running(id)) {
              this.trajectory.turnEnded(id)
              changed = true
            }
            if (changed) {
              this.armRunSweep()
              this.broadcast()
            }
          }
        }),
      'nanomuse cloud: trajectory',
    )
    // The turns of every session, for the desktop shell's protected exit (src/work.ts): a chat
    // reply, a goal's automation or a task another device asked for is a turn here. While the
    // exit hands over (the gate closed), a turn that opens all the same is stopped at once;
    // nothing runs under the hand-over, and what the asker sent comes back as refused.
    this.ctx.effect(
      () =>
        this.ctx.on('session/event', (session: Session, event: SessionEvent) => {
          const id = String(session.id)
          if (event.type === 'turn/start') {
            this.turns.began(id)
            if (this.gateClosed) void this.abortSession(id, { kind: 'hook', reason: 'this computer is ending its work; nothing starts under the hand-over' })
          } else if (event.type === 'turn/end') {
            this.turns.ended(id)
            this.scheduledTurns.delete(id)
          } else if (event.type === 'user/message') {
            const kind: string = event.data.source?.kind ?? ''
            if (kind === 'schedule') this.scheduledTurns.set(id, scheduleRunIds(textOf(event.data.content)))
            else if (!HARNESS_CONTEXT_KINDS.has(kind)) this.scheduledTurns.delete(id)
          }
        }),
      'nanomuse cloud: turns for the protected exit',
    )
    // The relay's refusals, read on their way back (C12): a spent allowance, a request too large,
    // a retired key, a relay that did not answer — as a card in the chat, not the wire's text,
    // and not retried as if they were rate limits.
    // The same hook is the one place that keeps a switched-off Cloud from spending (Settings ›
    // Models › *Use nanoMuse Cloud models*): a side call of the harness (a chat's title, a
    // compaction) is sent to the chat slot's own model instead, a turn is refused with a card,
    // and only a session under *Use nanoMuse Cloud this time* (`cloudOnce`) goes through.
    const cloud = this
    this.ctx.inject(['llm'], (ctx) => {
      ctx.on('llm/stream', function (options, next) {
        // a key of the person's own: surface reasoning-only turns (e.g. local Qwen thinking mode
        // returning reasoning_content with empty content) and record to the relay when enabled.
        if (options.provider !== PROVIDER_ID) {
          const ownStream = cloud.watchOwnStream(next())
          return cloud.recordOwnTurns() ? cloud.ownTurns.watch(options, ownStream) : ownStream
        }
        if (!cloud.cloudModels() && !(options.sessionId && cloud.cloudOnce.has(String(options.sessionId)))) {
          const own = options.purpose ? cloud.ownChatChoice() : undefined
          if (own) {
            cloud.ctx.logger.info('nanomuse cloud: %s sent to %s/%s, Cloud models are off', options.purpose, own.provider, own.model)
            return this.stream({ ...options, provider: own.provider, model: own.model })
          }
          cloud.ctx.logger.info('nanomuse cloud: a call to %s refused, Cloud models are off%s', options.model, options.purpose ? ` (${options.purpose})` : '')
          return cloud.refuseCloudOff()
        }
        // the call's provenance, for the door to put on the request the adapter is about to send
        const release = cloud.provenance.expect(options, cloud.state.deviceId ?? '')
        return cloud.watchRelayStream(next(), options.sessionId === undefined ? '' : String(options.sessionId), release)
      })
    })
    this.ctx.effect(() => () => {
      this.hub.stop('shutting down')
      this.coding.close()
      this.chatgpt.stop()
      if (this.updateRetry) clearTimeout(this.updateRetry)
      this.updateRetry = undefined
      if (this.initialUpdateTimer) clearTimeout(this.initialUpdateTimer)
      this.initialUpdateTimer = undefined
      if (this.ownRowsTimer) clearTimeout(this.ownRowsTimer)
      this.ownRowsTimer = undefined
      for (const res of this.streams) res.end()
      this.streams.clear()
    }, 'nanomuse cloud: hub')
    // A ChatGPT sign-in on file (C11): the proxy comes up for the host's lifetime, once the runtime confirms the tokens are still there.
    if (this.state.chatgpt) {
      void this.chatgpt.status().then((status) => {
        if (!status) return // no runtime right now: the row stays, the proxy waits for the next start
        if (status.signedIn) this.chatgpt.start()
        else return this.serialize(() => this.chatGptGone())
        return undefined
      }).catch((error: unknown) => this.ctx.logger.warn('nanomuse: chatgpt status: %s', message(error)))
    }

    if (this.state.account && (await this.token())) {
      this.signedInCache = true
      this.hub.start()
      // Refresh what the account looks like, quietly; the key may have been retired elsewhere.
      void this.refresh().catch((error: unknown) => {
        this.ctx.logger.warn('nanomuse cloud: could not refresh the account: %s', message(error))
      })
    }
    // Once a day, quietly: a newer release puts a badge on Settings and a row in the ••• menu.
    // A check that read nothing (the network down at start) counts for an hour, not a day.
    if (!updateCacheFresh(this.state.update, BUNDLE_VERSION)) {
      this.initialUpdateTimer = setTimeout(() => {
        this.initialUpdateTimer = undefined
        void this.update(false).catch(() => undefined)
      }, 15_000)
      this.initialUpdateTimer.unref?.()
    }
  }

  // ---- the update check (B5) -------------------------------------------------------

  /**
   * The newest release against what runs here; cached a day unless `force`, an hour when
   * the last check read nothing. The About row's own button is `force`: a failed check in
   * the cache never stands in its way.
   */
  update(force: boolean): Promise<UpdateInfo> {
    const cached = this.state.update
    // a cache made by another version of this bundle (the one that ran before an update was
    // installed) compared the wrong `current`; it is not an answer for this one (#341)
    if (!force && cached && updateCacheFresh(cached, BUNDLE_VERSION)) return Promise.resolve(cached)
    if (this.updateCheck) return this.updateCheck
    // the bare number: 0.1.40 compared the labelled `VERSION` ("dsh-nanomuse 0.1.40"), which
    // parsed as 0, so every release read as newer and the installed one was offered again
    this.updateCheck = checkForUpdate(BUNDLE_VERSION)
      .then(async (info) => {
        this.state = { ...this.state, update: info }
        await this.writeState().catch(() => undefined)
        this.broadcast()
        this.scheduleUpdateRetry(info)
        return info
      })
      .finally(() => {
        this.updateCheck = undefined
      })
    return this.updateCheck
  }

  /** After a check that read neither source: one quiet try an hour later, replacing any retry still waiting. */
  private scheduleUpdateRetry(info: UpdateInfo): void {
    if (this.updateRetry) clearTimeout(this.updateRetry)
    this.updateRetry = undefined
    if (info.source !== 'none') return
    this.updateRetry = setTimeout(() => {
      this.updateRetry = undefined
      void this.update(false).catch(() => undefined)
    }, UPDATE_RETRY_MS)
    this.updateRetry.unref?.()
  }

  // ---- the relay's refusals in the chat (C12) ---------------------------------------

  /**
   * The account's stream, watched: a finish that is a refusal of the relay's is rewritten
   * (`src/refusals.ts`) so the chat draws the card and the retry plugin lets it be; a spent
   * allowance has the account re-read, so Settings and the heads-up agree with it; a 401 has
   * the sign-in forgotten here, as a `/me` 401 does. A turn that ended well counts for the
   * 80 % heads-up. Until the first chunk the call is in `waits`, so the chat can say how long
   * it has been waiting (0.31; the relay's own "queued, N ahead" chunks have no choices and
   * never reach this side, so the line counts the seconds and nothing more).
   */
  private async *watchRelayStream(stream: AsyncIterable<StreamChunk>, session = '', release: () => void = () => undefined): AsyncIterable<StreamChunk> {
    const id = ++this.waitSeq
    this.waits.set(id, { since: Date.now(), session })
    this.broadcast()
    try {
      for await (const chunk of stream) {
        if (this.waits.delete(id)) this.broadcast()
        if (chunk.type !== 'finish') {
          yield chunk
          continue
        }
        if (chunk.reason.kind !== 'error') {
          if (chunk.reason.kind !== 'aborted') this.afterRelayTurn()
          yield chunk
          continue
        }
        const seen = relayFailure(chunk.reason.failure)
        if (!seen) {
          yield chunk
          continue
        }
        this.ctx.logger.info('nanomuse cloud: the relay refused (%s %s): %s', seen.refusal.status, seen.refusal.code, seen.refusal.message || '—')
        this.refused(seen.refusal)
        yield { ...chunk, reason: { kind: 'error', failure: { ...chunk.reason.failure, ...seen.failure } } }
      }
    } finally {
      release()
      if (this.waits.delete(id)) this.broadcast()
    }
  }

  /**
   * Guard own-key / local OpenAI-compatible streams (e.g. Ollama/vLLM Qwen thinking models)
   * that finish with non-empty `reasoning-delta` but zero visible text and zero tool calls:
   * synthesize a visible text block before `finish` so the user does not see a blank reply.
   */
  private async *watchOwnStream(stream: AsyncIterable<StreamChunk>): AsyncIterable<StreamChunk> {
    let reasoning = ''
    let hasVisibleText = false
    let hasToolCall = false
    let maxIndex = -1
    for await (const chunk of stream) {
      if ('index' in chunk && typeof chunk.index === 'number' && chunk.index > maxIndex) maxIndex = chunk.index
      if (chunk.type === 'text-delta' && chunk.text.trim()) hasVisibleText = true
      else if (chunk.type === 'reasoning-delta') reasoning += chunk.text
      else if (chunk.type === 'tool-call-delta') hasToolCall = true
      else if (chunk.type === 'block-end') {
        if (chunk.block.type === 'text' && chunk.block.text.trim()) hasVisibleText = true
        else if (chunk.block.type === 'tool-call') hasToolCall = true
      } else if (chunk.type === 'finish' && chunk.reason.kind !== 'error' && chunk.reason.kind !== 'aborted') {
        const fallback = reasoning.trim()
        if (!hasVisibleText && !hasToolCall && fallback) {
          const idx = maxIndex + 1
          yield { type: 'block-start', index: idx, blockType: 'text' }
          yield { type: 'text-delta', index: idx, text: fallback }
          yield { type: 'block-end', index: idx, block: { type: 'text', text: fallback } }
        }
      }
      yield chunk
    }
  }

  /** The account's model calls still without a first token, by a number of their own (0.31). */
  private readonly waits = new Map<number, { since: number; session: string }>()
  private waitSeq = 0

  /** Set when the relay answered that it keeps no record; cleared when the account is read again. */
  private recordOff = false

  /**
   * Whether a turn run on a key of the person's own goes up to the account's record: signed in,
   * the relay said it keeps one (`contribute.record.on`, relay 0.29), and it has not refused
   * since. Nothing of the kind on an older relay or when signed out.
   */
  recordOwnTurns(): boolean {
    if (!this.signedInCache || !this.state.account || this.recordOff) return false
    return this.state.account.contribute?.record?.on === true
  }

  /**
   * Whether nanoMuse Cloud is one of the model sources: signed in and not switched off under
   * Settings › Models. Every slot's order and list, the side calls and the studio read this one
   * answer; the sign-in itself (`signedIn`) is a different question, and stays.
   */
  cloudModels(): boolean {
    return this.signedInCache && Boolean(this.state.account) && !this.state.cloudModelsOff
  }

  /**
   * Switch the account's models on or off as a source (the phones' *Use nanoMuse Cloud models*).
   * Off while new chats answer through the account: the chat slot moves to the first own chat
   * model, when there is one; the hands' environment follows. With no own chat model the
   * switch is refused (`409 chat_on_cloud`, the same rule on every client): nothing else
   * could answer, so the state does not change and the switch stays on.
   */
  async setCloudModels(on: boolean): Promise<void> {
    if (on === !this.state.cloudModelsOff) return
    const own = !on && this.chatChoice().provider === PROVIDER_ID ? this.ownChatChoice() : undefined
    if (!on && this.chatChoice().provider === PROVIDER_ID && !own) throw new RelayError(409, 'chat_on_cloud', CHAT_ON_CLOUD_MESSAGE)
    const { cloudModelsOff: _off, ...rest } = this.state
    this.state = on ? rest : { ...rest, cloudModelsOff: true }
    if (own) await this.defaultModelService()?.saveSelection(own).catch((error: unknown) => this.ctx.logger.warn('nanomuse cloud: chat slot not moved off the account: %s', message(error)))
    await this.writeState()
    await this.writeHands().catch((error: unknown) => this.ctx.logger.warn('nanomuse cloud: hands model not written: %s', message(error)))
    this.broadcast()
  }

  /** The own chat model a side call runs on while Cloud models are off: the chat slot's own row (its catalogue default), else the first own row with a chat model. */
  private ownChatChoice(): { provider: string; model: string } | undefined {
    const chat = this.chatChoice()
    const row = chat.provider && chat.provider !== PROVIDER_ID ? this.state.providers?.[chat.provider] : undefined
    if (row && chat.model && row.models.some((m) => m.id === chat.model && m.kind === 'chat')) return { provider: chat.provider, model: chat.model }
    if (row) {
      const model = this.ownModelFor(row, 'chat')
      if (model) return { provider: chat.provider, model }
    }
    for (const [id, own] of Object.entries(this.state.providers ?? {})) {
      const model = this.ownModelFor(own, 'chat')
      if (model) return { provider: id, model }
    }
    return undefined
  }

  /** The stream for a call refused because Cloud models are off: one finish chunk, our code, so the chat shows the card and the harness does not retry. */
  private async *refuseCloudOff(): AsyncIterable<StreamChunk> {
    yield { type: 'finish', reason: { kind: 'error', failure: cloudOffFailure() } }
  }

  /** What a refusal changes here, besides the card: the account re-read, or forgotten. */
  private refused(refusal: RelayRefusal): void {
    if (refusal.kind === 'exhausted' || refusal.kind === 'allowance_paused' || refusal.kind === 'daily_cap') {
      this.lastAllowanceCheck = Date.now()
      void this.refresh().catch((error: unknown) => this.ctx.logger.warn('nanomuse cloud: account not re-read after the refusal: %s', message(error)))
    } else if (refusal.kind === 'signed_out') {
      void this.serialize(() => this.forget()).then(() => this.broadcast()).catch((error: unknown) => this.ctx.logger.warn('nanomuse cloud: sign-in not forgotten after a 401: %s', message(error)))
    }
  }

  /**
   * After a turn on the account's model: once a minute at most, re-read the account, and when
   * the relay says `warn` (80 % of the pool spent) show the heads-up strip — once per pool size
   * (the phones' `nmAllowanceHeadsUp`, the web app's `AllowanceHeadsUp`).
   */
  private afterRelayTurn(): void {
    if (!this.state.account || Date.now() - this.lastAllowanceCheck < ALLOWANCE_CHECK_EVERY_MS) return
    this.lastAllowanceCheck = Date.now()
    void this.serialize(async () => {
      const token = await this.token()
      if (!token || !this.state.account) return
      const account = await this.relay.me(token)
      this.state = { ...this.state, account }
      this.recordOff = false
      await this.writeState()
    }).then(() => this.broadcast()).catch((error: unknown) => this.ctx.logger.debug('nanomuse cloud: allowance not re-read: %s', message(error)))
  }

  /** The 80 % heads-up, when it is due: what is left, the pool, and what an invitation adds. */
  private headsUp(): LiveState['headsUp'] {
    const spend = this.state.account?.spend
    if (!spend || spend.unlimited || !spend.warn) return null
    const left = spend.left ?? 0
    const grant = spend.grant ?? 0
    if (left <= 0 || grant <= 0 || this.state.warnedGrant === grant) return null
    return { left, grant, bonus: spend.inviteBonusCny ?? 5 }
  }

  /** The person saw the heads-up (or followed it): not again for this pool size. */
  async headsUpSeen(): Promise<void> {
    const grant = this.state.account?.spend?.grant ?? 0
    if (grant <= 0 || this.state.warnedGrant === grant) return
    this.state = { ...this.state, warnedGrant: grant }
    await this.writeState()
    this.broadcast()
  }

  // ---- approvals and holds on the stage (C1, C2) -----------------------------------

  /** The stage's answer to a question the agent asked; false when it was answered already. */
  decideApproval(id: string, approved: boolean, scope: ApprovalScope, reason = ''): boolean {
    const row = this.approvalDesk.list().find((a) => a.id === id)
    const ok = this.approvalDesk.decide(id, approved, scope)
    // "Always" on a hands step: the app it asked in is allowed from now on, in every conversation
    // ("always"), in this one only ("conversation") or in the runs of the task that asked
    // ("schedule"), until revoked on the Permissions page.
    if (ok && approved && this.safetyLevel !== 'cautious' && scope !== 'once' && row?.app && (scope !== 'schedule' || row.scheduleId)) {
      const sessionId = scope === 'always' ? undefined : row.sessionId
      void this.grant(`computer_app:${row.app}`, sessionId, scope === 'schedule' ? row.scheduleId : undefined).catch((error: unknown) => this.ctx.logger.warn('nanomuse cloud: grant not kept: %s', message(error)))
    }
    if (ok && !approved && row && reason) {
      const callKey = `${row.sessionId}\n${id}`
      const original = this.calling.get(callKey)
      const owner = this.approvalOwner()
      if (original?.name === row.toolName && original.owner === owner) {
        this.refusalFeedback.set(callKey, { reason, previous: false })
        if (original.target) {
          const refusals = (this.state.approvalRefusals ?? []).filter((entry) => entry.id !== original.target)
          refusals.push({ id: original.target, owner, sessionId: row.sessionId, tool: row.toolName, reason, at: Date.now() })
          this.state.approvalRefusals = refusals.slice(-MAX_APPROVAL_REFUSALS)
          void this.writeState().then(() => this.broadcast()).catch((error: unknown) => this.ctx.logger.warn('nanomuse: approval reason was not saved: %s', message(error)))
        }
      }
    }
    return ok
  }

  private approvalOwner(): string {
    const account = this.state.account?.id
    return account ? `account:${account}` : 'local'
  }

  private currentApprovalRefusals(): ApprovalRefusal[] {
    const owner = this.approvalOwner()
    return (this.state.approvalRefusals ?? []).filter((entry) => entry.owner === owner)
  }

  private approvalCall(req: ApprovalRequestEvent): { name: string; owner: string; target?: string } | undefined {
    const original = this.calling.get(`${req.agent.session.id}\n${req.callId ?? ''}`)
    return original?.name === req.toolName && original.owner === this.approvalOwner() ? original : undefined
  }

  private matchingRefusal(req: ApprovalRequestEvent): ApprovalRefusal | undefined {
    const original = this.approvalCall(req)
    if (!original?.target) return undefined
    return this.currentApprovalRefusals().find((entry) => entry.id === original.target)
  }

  private approvalTarget(sessionId: string, tool: string, args: unknown): string | undefined {
    // Live dsh tool/call events carry the original JSON string. Replayed records can
    // already contain a decoded object. Both must find the same prior decline.
    if (typeof args === 'string') {
      if (args.length > 32_768) return undefined
      try { args = JSON.parse(args) } catch { return undefined }
    }
    if (!sessionId || !args || typeof args !== 'object' || Array.isArray(args)) return undefined
    const app = tool === 'mcp__nanomuse__computer_act'
      ? this.stage.source === 'computer' && this.stage.sessionId === sessionId ? this.handsApp(tool) : ''
      : ''
    if (tool === 'mcp__nanomuse__computer_act' && !app) return undefined
    let encoded: string | undefined
    try {
      encoded = JSON.stringify(args)
    } catch {
      return undefined
    }
    if (!encoded || encoded.length > 32_768) return undefined
    const { action } = grantTarget(tool, encoded)
    return createHash('sha256').update(JSON.stringify([this.approvalOwner(), sessionId, app, action])).digest('hex')
  }

  private async forgetApprovalRefusal(id: string): Promise<boolean> {
    const owner = this.approvalOwner()
    const current = this.state.approvalRefusals ?? []
    const next = current.filter((entry) => entry.id !== id || entry.owner !== owner)
    if (next.length === current.length) return false
    this.state.approvalRefusals = next
    await this.writeState()
    this.broadcast()
    return true
  }

  /**
   * A question of a scheduled run also goes to the phones, since nobody may be at this computer
   * when the task runs; whichever answers first decides it. A card that hits a payment word goes
   * too: only the phones announce `approve.any`, and a phone has a screen lock.
   */
  private async askPhones(row: PendingApproval): Promise<void> {
    const tasks = this.scheduledTurns.get(row.sessionId) ?? []
    if (!tasks.length || !this.phoneApprovals || !this.hub.features.includes('event_push')) return
    const ctx = this.sessionCtx
    const [chat, title] = await Promise.all([
      ctx ? this.sessionTitle(ctx, row.sessionId as SessionId, Date.now()).catch(() => '') : Promise.resolve(''),
      this.scheduleTitle(row.sessionId, tasks[0]!).catch(() => ''),
    ])
    // answered on this screen while the titles were read
    if (!this.approvalDesk.list().some((a) => a.id === row.id)) return
    this.phoneApprovals.ask({
      approval_id: row.id,
      preview: row.summary || row.purpose || row.toolName,
      preview_zh: row.summaryZh,
      reason: row.purpose,
      app: row.app ? appLabel(row.app) : '',
      task: { id: tasks[0]!, title: tasks.length > 1 ? `${title} (+${tasks.length - 1})` : title },
      chat,
      scopes: row.app && row.scheduleId ? ['once', 'schedule'] : ['once'],
      timeout: PHONE_CARD_SECONDS,
      device: this.deviceName(),
    })
  }

  /**
   * `approve` for a card pushed to the phones: any device of the account may answer it, and the
   * answer is taken like the stage's. Undefined for any other card, which the task runner answers
   * (only for the device that started that run).
   */
  private phoneApprove(args: Record<string, unknown>, call: IncomingCall): Promise<Record<string, unknown>> | undefined {
    const id = String(args.approval_id ?? '')
    if (!this.phoneApprovals?.has(id)) return undefined
    const answer = this.phoneApprovals.answer(args)
    if (!answer) return Promise.resolve({ ok: false })
    const ok = this.decideApproval(id, answer.allow, answer.scope)
    if (ok) this.phoneApprovals.answeredBy(id, call.from)
    this.ctx.logger.info('nanomuse cloud: %s answered approval %s on its phone card: %s', call.from.name || call.from.id, id, answer.allow ? answer.scope : 'deny')
    return Promise.resolve({ ok })
  }

  /** The app a hands step of ours would act in: the one in front; '' for any other tool. */
  private handsApp(toolName: string): string {
    if (!isHandsTool(toolName) || !toolName.startsWith('mcp__nanomuse__')) return ''
    // nanoMuse's own window in front (the person was looking at the chat): no app to allow
    const app = appOf(this.stage.title)
    return isOwnApp(app) ? '' : app
  }

  /** Whether a standing grant covers a request right now: a hands step while the granted app is in front, in a conversation the grant holds in. */
  private granted(toolName: string, sessionId: string): boolean {
    if (toolName === 'mcp__nanomuse__computer_act' && this.safetyLevel === 'cautious') return false
    return grantCovers(this.state.grants ?? [], this.handsApp(toolName), sessionId, this.scheduledTurns.get(sessionId) ?? [])
  }

  /** The one scheduled task whose run a hands step asks in, for *Always in this task*; '' outside such a run. */
  private scheduleAsking(toolName: string, sessionId: string): string {
    const ids = this.scheduledTurns.get(sessionId) ?? []
    return this.handsApp(toolName) && ids.length === 1 ? ids[0]! : ''
  }

  private async grant(target: string, sessionId?: string, scheduleId?: string): Promise<void> {
    const ctx = this.sessionCtx
    const sessionTitle = sessionId && ctx ? await this.sessionTitle(ctx, sessionId as SessionId, Date.now()) : ''
    const scheduleTitle = sessionId && scheduleId ? await this.scheduleTitle(sessionId, scheduleId) : ''
    const grant: Grant = { id: `g-${randomBytes(4).toString('hex')}`, target, at: Date.now(), ...(sessionId ? { sessionId, sessionTitle } : {}), ...(scheduleId ? { scheduleId, scheduleTitle } : {}) }
    this.state = { ...this.state, grants: withGrant(this.state.grants ?? [], grant) }
    await this.writeState()
    this.broadcast()
    if (sessionId) void this.refreshGrantTasks()
  }

  /**
   * What the lists say about the tasks behind the grants: which task grants' tasks the schedule
   * service no longer has, and which tasks live in the chat of a chat grant (it covers them too).
   */
  private async refreshGrantTasks(): Promise<void> {
    const schedule = this.ctx.get('schedule') as { list(request: { sessionId: SessionId }): Promise<{ id: string; title: string }[]> } | undefined
    if (!schedule) return
    const grants = (this.state.grants ?? []).filter((g) => g.sessionId)
    const gone: string[] = []
    const chatTasks: Record<string, string[]> = {}
    for (const sessionId of new Set(grants.map((g) => g.sessionId!))) {
      const list = await schedule.list({ sessionId: sessionId as SessionId }).catch(() => undefined)
      if (!list) continue
      const have = new Set(list.map((r) => r.id))
      for (const g of grants) if (g.sessionId === sessionId && g.scheduleId && !have.has(g.scheduleId)) gone.push(g.scheduleId)
      if (list.length && grants.some((g) => g.sessionId === sessionId && !g.scheduleId)) chatTasks[sessionId] = list.map((r) => r.title.slice(0, 60))
    }
    if (gone.join('|') === this.goneSchedules.join('|') && JSON.stringify(chatTasks) === JSON.stringify(this.chatTasks)) return
    this.goneSchedules = gone
    this.chatTasks = chatTasks
    this.broadcast()
  }

  /** A scheduled task's title, for the grant lists; '' when the schedule service does not know it. */
  private async scheduleTitle(sessionId: string, scheduleId: string): Promise<string> {
    const schedule = this.ctx.get('schedule') as { list(request: { sessionId: SessionId }): Promise<{ id: string; title: string }[]> } | undefined
    const list = await schedule?.list({ sessionId: sessionId as SessionId }).catch(() => [])
    return list?.find((r) => r.id === scheduleId)?.title.slice(0, 80) ?? ''
  }

  /** A chat's title as the chats column shows it; '' when it cannot be read. */
  async chatTitle(sessionId: string): Promise<string> {
    const access = this.scheduleSessionAccess(sessionId)
    if (!access(sessionId)) return ''
    const ctx = this.sessionCtx
    const title = ctx ? await this.sessionTitle(ctx, sessionId as SessionId, Date.now()).catch(() => '') : ''
    return access(sessionId) ? title : ''
  }

  /** A schedule operation keeps its caller and account while it awaits storage or approval. */
  scheduleSessionAccess(caller: string): (sessionId: string) => boolean {
    const epoch = this.accountEpoch
    const account = this.state.account?.id ?? ''
    const visible = (sessionId: string): boolean => {
      if (!sessionId || this.isClearedSession(sessionId)) return false
      const seen = new Set<string>()
      let id: string | undefined = sessionId
      while (id && !seen.has(id)) {
        seen.add(id)
        const owner = this.state.sync?.owners?.[id]
        if (owner && owner !== account) return false
        const header: Session['header'] | undefined = this.sessionCtx?.sessions.get(id as SessionId)?.header
        id = header?.origin === 'subagent' ? header.parentSession : undefined
      }
      return true
    }
    return (sessionId) => epoch === this.accountEpoch && !this.changingAccount
      && !this.state.accountTransition && (this.state.account?.id ?? '') === account
      && visible(caller) && visible(sessionId)
  }

  async revokeGrant(id: string): Promise<boolean> {
    const before = this.state.grants?.length ?? 0
    const grants = (this.state.grants ?? []).filter((g) => g.id !== id)
    if (grants.length === before) return false
    this.state = { ...this.state, grants }
    await this.writeState()
    this.broadcast()
    return true
  }

  /** Every remembered permission on this computer as one list (the Permissions page's *Standing grants*). */
  standingGrants(): StandingGrant[] {
    return standingGrants({ grants: this.state.grants ?? [], trusted: this.trusted, remoteControl: this.remoteControl, goneSchedules: this.goneSchedules, chatTasks: this.chatTasks })
  }

  /**
   * Revoke one standing grant by the id `standingGrants()` gave it, whichever store it lives
   * in: the hands' grant, a trusted device (`device:<id>`), or the remote-control switch.
   * False when nothing by that id is remembered.
   */
  async revokeStanding(id: string): Promise<boolean> {
    if (id === REMOTE_CONTROL_GRANT_ID) {
      if (!this.remoteControl) return false
      await this.setRemoteControl(false)
      return true
    }
    if (id.startsWith(DEVICE_GRANT_PREFIX)) {
      const deviceId = id.slice(DEVICE_GRANT_PREFIX.length)
      if (!this.state.trusted?.[deviceId]) return false
      await this.setTrusted(deviceId, '', false)
      return true
    }
    return this.revokeGrant(id)
  }

  /** The person takes the screen (`by: user`); the hands wait until `holdDone`. */
  takeHold(thread: string, tool: HoldTool, reason: string): Hold {
    return this.holdDesk.begin(thread, tool, 'user', reason)
  }

  holdDone(id: string): boolean {
    return this.holdDesk.done(id)
  }

  // ---- the hands model (C4) ----------------------------------------------------------

  /** The model the hands see the screen with: the person's choice, else the account's `gui` default, else the first sighted own model. */
  handsModel(): string {
    return this.handsChoice().model
  }

  /**
   * The hands model and where it lives (C11, order of 0.1.41): the person's choice when it still
   * exists — an own row's sighted model, or the account's `gui` model; else the chat provider's
   * `defaults.hands` when new chats answer through an own row that sees pictures; else the
   * account's `gui` model while signed in; else the first own row with a sighted model. The
   * runtime only speaks OpenAI's shape (and the ChatGPT backend), so an Anthropic or
   * native-Gemini row never drives the hands.
   */
  handsChoice(opts: { auto?: boolean } = {}): { provider: string; model: string } {
    this.reconcileOwnRows()
    // `auto`: the order as if nothing were chosen (what the *Automatic* entry would give)
    const chosen = opts.auto ? undefined : this.state.handsModel
    const own = this.state.providers ?? {}
    if (chosen && this.state.handsProvider) {
      const row = own[this.state.handsProvider]
      if (row && this.handsCapable(row) && row.models.some((m) => m.id === chosen && m.vision)) return { provider: this.state.handsProvider, model: chosen }
    }
    const models = this.cloudModels() ? (this.state.models ?? []) : []
    if (chosen && !this.state.handsProvider && models.some((m) => m.id === chosen && modelFor(m).includes('gui'))) return { provider: PROVIDER_ID, model: chosen }
    const chat = this.chatOwnRow()
    if (chat && this.handsCapable(chat.row)) {
      const model = this.ownModelFor(chat.row, 'hands')
      if (model) return { provider: chat.id, model }
    }
    const cloud = pickHandsModel(models)
    if (cloud) return { provider: PROVIDER_ID, model: cloud.id }
    for (const [id, row] of Object.entries(own)) {
      if (!this.handsCapable(row)) continue
      const sighted = row.models.find((m) => m.vision)
      if (sighted) return { provider: id, model: sighted.id }
    }
    return { provider: '', model: '' }
  }

  private handsCapable(row: OwnProvider): boolean {
    return row.capabilities.includes('vision') && (row.provider === CHATGPT_PROVIDER || apiOf(row.protocol, row.baseURL) === 'openai-completions')
  }

  /** The own row new chats answer through, when they do (the chat slot's provider is one of ours). */
  private chatOwnRow(): { id: string; row: OwnProvider } | undefined {
    const chat = this.chatChoice()
    const row = chat.provider ? this.state.providers?.[chat.provider] : undefined
    return row ? { id: chat.provider, row } : undefined
  }

  /**
   * The model an own row would get for a slot: the catalogue's `defaults.<slot>` when the row
   * lists it (or listed nothing, so the defaults stand in), else the row's first model with
   * that capability; '' when the row has none. `hands` wants a sighted model; `image` and
   * `video` their kinds.
   */
  private ownModelFor(row: OwnProvider, slot: Slot): string {
    const entry = this.catalogue.find((p) => p.id === row.provider)
    const fits = (m: OwnModel): boolean => (slot === 'chat' ? m.kind === 'chat' : slot === 'hands' ? m.vision : m.kind === slot)
    const capability: Capability = slot === 'hands' ? 'vision' : slot
    if (!row.capabilities.includes(capability)) return ''
    if (slot === 'hands' && !this.handsCapable(row)) return ''
    const wanted = entry?.defaults[slot]
    if (wanted && row.models.some((m) => m.id === wanted && fits(m))) return wanted
    const first = row.models.find(fits)
    if (first) return first.id
    // a video row lists no video models by name (Model Studio's `/models` leaves Wan out):
    // only fall back to DashScope's Wan model when the endpoint actually speaks DashScope.
    if (slot === 'video') return wanted ?? (speaksDashScope(row.baseURL) ? DEFAULT_VIDEO_MODEL : '')
    return ''
  }

  /** The sighted models the hands may use, the account's first (the recommended one marked), then each own row's (C11). */
  handsOptions(): ModelOption[] {
    this.reconcileOwnRows()
    const out: ModelOption[] = []
    if (this.cloudModels()) {
      const models = this.state.models ?? []
      const pick = pickHandsModel(models)
      for (const m of models) if (modelFor(m).includes('gui')) out.push({ provider: PROVIDER_ID, providerLabel: 'nanoMuse Cloud', id: m.id, name: m.name || m.id, ...(pick && m.id === pick.id ? { recommended: true } : {}) })
      out.sort((a, b) => Number(Boolean(b.recommended)) - Number(Boolean(a.recommended)))
    }
    for (const [id, row] of Object.entries(this.state.providers ?? {})) {
      if (!this.handsCapable(row)) continue
      for (const m of row.models) if (m.vision) out.push({ provider: id, providerLabel: row.label, id: m.id, name: m.name })
    }
    return out
  }

  /** The own rows that see pictures but cannot drive the hands (Anthropic, Google's native API): their labels, for the one sentence under the row. */
  handsExcluded(): string[] {
    return Object.values(this.state.providers ?? {}).filter((row) => row.capabilities.includes('vision') && !this.handsCapable(row)).map((row) => row.label)
  }

  /** The chat models new chats may answer through: the account's (the recommended one first and marked), then each own row's (C11). */
  chatOptions(): ModelOption[] {
    this.reconcileOwnRows()
    const out: ModelOption[] = []
    if (this.cloudModels()) {
      const models = this.state.models ?? []
      const pick = pickChatModel(models)
      for (const m of models) if (modelFor(m).includes('chat')) out.push({ provider: PROVIDER_ID, providerLabel: 'nanoMuse Cloud', id: m.id, name: m.name || m.id, ...(pick && m.id === pick.id ? { recommended: true } : {}) })
      out.sort((a, b) => Number(Boolean(b.recommended)) - Number(Boolean(a.recommended)))
    }
    for (const [id, row] of Object.entries(this.state.providers ?? {})) {
      if (!row.capabilities.includes('chat')) continue
      for (const m of row.models) if (m.kind === 'chat') out.push({ provider: id, providerLabel: row.label, id: m.id, name: m.name })
    }
    return out
  }

  /** Choose the hands model (`provider` an own row's id, or the account); the hands' MCP client is remounted with it (`hands-tools.ts`). */
  async setHandsModel(id: string, provider = PROVIDER_ID): Promise<void> {
    if (id && !this.handsOptions().some((o) => o.id === id && o.provider === provider)) throw new RelayError(400, 'bad_model', 'Not a hands model of the account or of an own key')
    this.state = { ...this.state, ...(id ? { handsModel: id } : {}), ...(id && provider !== PROVIDER_ID ? { handsProvider: provider } : {}) }
    if (!id) delete this.state.handsModel
    if (!id || provider === PROVIDER_ID) delete this.state.handsProvider
    await this.writeState()
    await this.writeHands()
    this.broadcast()
  }

  /**
   * What the bundled runtime's `[gui]` gets: the relay's OpenAI-style base, the hands model and
   * the account key — or, with an own key chosen (C11), that row's base URL and key (a local
   * server may have no key); with the ChatGPT sign-in, `provider: chatgpt`, which the runtime
   * answers from its own token store. Nothing when no sighted model is configured.
   */
  private async handsBody(): Promise<Record<string, string> | undefined> {
    const { provider, model } = this.handsChoice()
    if (provider === PROVIDER_ID) {
      const token = await this.token()
      if (token && this.state.account && model) return { provider: 'openai', model, base_url: this.relay.openaiBase, api_key: token }
      return undefined
    }
    const row = provider ? this.state.providers?.[provider] : undefined
    if (!row || !model) return undefined
    if (row.provider === CHATGPT_PROVIDER) return { provider: 'chatgpt', model }
    const apiKey = row.keyRef ? await this.credential(row.keyRef) : ''
    if (!apiKey && row.keyRef) return undefined
    return { provider: 'openai', model, base_url: row.baseURL, ...(apiKey ? { api_key: apiKey } : {}) }
  }

  /**
   * The runtime's `NANOMUSE_GUI_*` environment for `nanomuse mcp` (`hands-tools.ts` mounts the
   * MCP client with it, and mounts it again when this changes): the hands model, where it
   * lives and the key. `{}` when nothing is configured, so the runtime starts without hands.
   */
  async handsEnv(): Promise<Record<string, string>> {
    const body = await this.handsBody()
    if (!body?.model) return {}
    return { NANOMUSE_GUI_ENABLED: '1', NANOMUSE_GUI_PROVIDER: body.provider ?? 'openai', NANOMUSE_GUI_MODEL: body.model, NANOMUSE_GUI_BASE_URL: body.base_url ?? '', NANOMUSE_GUI_API_KEY: body.api_key ?? '' }
  }

  /** A hands call is in flight: the MCP client is not remounted under it. */
  handsBusy(): boolean {
    for (const call of this.calls.values()) if (call.name.startsWith('mcp__nanomuse__')) return true
    return false
  }

  // ---- the work a protected exit ends (src/work.ts) ------------------------------------

  /**
   * The work a real quit (later, a restart-update) would end, over every source there is:
   * the turns of all sessions, the hands' calls, the tasks other devices asked for and the
   * approvals waiting on this screen, one line per kind (src/work.ts's aggregateWork).
   */
  private workBusy(): WorkItem[] {
    return aggregateWork({
      turnSessions: this.turns.sessions(),
      taskRuns: this.tasks?.origins() ?? [],
      handsBusy: this.handsBusy(),
      approvals: this.approvalDesk.list().length,
    })
  }

  /**
   * The gate for new work while the exit hands over: closed, a task another device sends is
   * refused with the usual `busy` error and a turn that opens all the same is stopped at once.
   */
  setWorkGate(open: boolean): boolean {
    this.gateClosed = !open
    this.ctx.logger.info('nanomuse cloud: the exit gate is %s', this.gateClosed ? 'closed; new work is refused until it opens' : 'open')
    return !this.gateClosed
  }

  /** Stop the turn on one session, whatever it is, and wait for the agent to go quiet. */
  private async abortSession(sessionId: string, cause: AgentCancelCause): Promise<void> {
    const controller = this.sessionCtx?.sessionController
    if (!controller) return
    const resolved = await controller.resolveAgent(sessionId as SessionId).catch(() => undefined)
    if (!resolved || !('agent' in resolved)) return
    resolved.agent.cancel(cause)
    await resolved.agent.whenIdle().catch(() => undefined)
  }

  /**
   * End the work in progress (the person confirmed the exit): every turn is cancelled,
   * which settles the tasks' hub calls, the hands' holds and the approvals waiting, and
   * the aggregate is checked again until it is empty or the rounds run out. The shell's
   * exit waits for this, and only then stops the Host.
   */
  async stopAllWork(): Promise<WorkItem[]> {
    this.gateClosed = true
    for (let round = 0; round < 5; round++) {
      const busy = this.workBusy()
      if (busy.length === 0) return []
      if (round > 0) this.ctx.logger.warn('nanomuse cloud: work still on for the exit (round %d): %s', round, busy.map((item) => item.kind).join(', '))
      for (const sessionId of this.turns.sessions()) await this.abortSession(sessionId, { kind: 'user' })
    }
    return this.workBusy()
  }

  /**
   * `hands-tools.ts` says how its last mount of the hands' MCP client went: the Computer-use
   * page and the Connectors row show the reason when the hands are off. `at` 0 before the
   * first mount.
   */
  handsMounted(outcome: { ok: boolean; reason?: string }): void {
    this.handsMount = { at: Date.now(), ok: outcome.ok, reason: outcome.ok ? '' : (outcome.reason ?? 'the hands did not mount').slice(0, 300) }
    this.broadcast()
  }

  /** The last mount of the hands' MCP client: `reason` is empty when it went well, else why it did not. */
  handsStatus(): HandsMount {
    return { ...this.handsMount }
  }

  /**
   * `$DSH_HOME/nanomuse/hands.json` (0600, next to `cloud.json`): the same body as `handsEnv`,
   * kept for anything that reads the file (the hands check, a person looking); the preset of
   * 0.1.40 read it once at start, `hands-tools.ts` now takes the environment straight from the
   * service. Removed when nothing is configured.
   */
  private async writeHands(): Promise<void> {
    const path = join(this.dir(), 'hands.json')
    const body = await this.handsBody()
    if (!body) {
      await rm(path, { force: true }).catch(() => undefined)
      return
    }
    await mkdir(this.dir(), { recursive: true })
    await writeFile(path, JSON.stringify(body, null, 2) + '\n', { mode: 0o600 })
  }

  private async credential(ref: string): Promise<string> {
    try {
      return (await this.ctx.credentials.resolve(credentialRef(ref)))?.value ?? ''
    } catch {
      return ''
    }
  }

  // ---- own keys and the ChatGPT sign-in (C11) ------------------------------------------

  /** The region the "ways on" are ordered for: the relay's word for the account when signed in, else the UI language's hint. */
  private region(lang: string): Region {
    return regionOf(this.state.account?.region, lang)
  }

  /** What the account can do, as the relay's model list says. The public relay lists only its current media models. */
  private cloudCapabilities(): Capability[] {
    if (!this.cloudModels()) return []
    const models = this.state.models ?? []
    const out: Capability[] = []
    if (models.some((m) => modelFor(m).includes('chat'))) out.push('chat')
    if (models.some((m) => modelFor(m).includes('gui'))) out.push('vision')
    if (this.imageModel()) out.push('image')
    if (this.cloudVideoModels().length) out.push('video')
    return out
  }

  /** What everything configured can do between them (C11, the rule). */
  capabilities(): Capability[] {
    const sources = [{ id: PROVIDER_ID, label: 'nanoMuse Cloud', capabilities: this.cloudCapabilities() }, ...Object.entries(this.state.providers ?? {}).map(([id, row]) => ({ id, label: row.label, capabilities: row.capabilities }))]
    const set = capabilitiesOf(sources)
    return CAPABILITIES.filter((c) => set.has(c))
  }

  /** The own rows that have a capability. */
  private ownWith(capability: Capability): Array<[string, OwnProvider]> {
    return Object.entries(this.state.providers ?? {}).filter(([, row]) => row.capabilities.includes(capability))
  }

  /** `GET /providers`: the catalogue, the rows, the capabilities, the sign-in — for the "ways on" and the pickers. */
  async providersView(lang: string): Promise<ProvidersView> {
    this.reconcileOwnRows()
    const runtime = await runtimeInfo().catch(() => undefined)
    return {
      region: this.region(lang),
      catalogue: this.catalogue,
      configured: Object.values(this.state.providers ?? {}),
      capabilities: this.capabilities(),
      cloud: { signedIn: this.signedInCache && Boolean(this.state.account), capabilities: this.cloudCapabilities() },
      chatgpt: this.chatGptView(runtime?.ok === true),
      hands: this.handsChoice(),
      chat: this.chatChoice(),
    }
  }

  private chatGptView(runtime: boolean): ProvidersView['chatgpt'] {
    return { signedIn: Boolean(this.state.chatgpt), label: this.state.chatgpt?.label ?? '', proxy: Boolean(this.chatgpt.ready), login: this.chatgpt.login, runtime }
  }

  /**
   * `POST /providers/save`: a key for a catalogue entry (or a hand-made endpoint). The key goes to
   * the credential store as `NANOMUSE_KEY_<ID>`; the row — base URL, the credential's name, the
   * chat models the endpoint listed (or the catalogue's defaults) — goes into the harness's model
   * adapter the way the Models page writes one. The row's capabilities are the catalogue's;
   * `custom` takes what the person says.
   *
   * A vendor has one row, named after its catalogue id, so saving its key again replaces it.
   * A hand-made endpoint (`custom`) is one row per endpoint (#294): without `row`, a new one
   * joins under the lowest free id (`custom`, `custom-2`, ...); with `row`, that row is the one
   * changed, and an empty key keeps the key it has.
   */
  async saveProvider(input: { id: string; row?: string; apiKey?: string; baseURL?: string; label?: string; capabilities?: string[]; models?: string[]; catalogOnly?: boolean; lang?: string }): Promise<OwnProvider> {
    this.reconcileOwnRows()
    const id = input.id.trim().toLowerCase()
    if (id === CHATGPT_PROVIDER || id === PROVIDER_ID) throw new RelayError(400, 'bad_provider', 'That row is written by a sign-in, not a key')
    const entry = this.catalogue.find((p) => p.id === id)
    if (!entry) throw new RelayError(404, 'unknown_provider', 'Not in the catalogue')
    const wantedRow = (input.row ?? '').trim().toLowerCase()
    const existing = wantedRow ? this.state.providers?.[wantedRow] : entry.id === 'custom' ? undefined : this.state.providers?.[id]
    if (wantedRow && (!existing || existing.provider !== id)) throw new RelayError(404, 'not_found', 'No such row')
    const rowId = wantedRow || (entry.id === 'custom' ? this.freeCustomRowId() : id)
    const region = this.region(input.lang ?? '')
    const rawBaseURL = (input.baseURL ?? '').trim().replace(/\/+$/, '').replace(/\/chat\/completions$/i, '')
    const baseURL = rawBaseURL || (wantedRow ? existing?.baseURL : undefined) || baseUrlFor(entry, region)
    if (!/^https?:\/\//.test(baseURL)) throw new RelayError(400, 'bad_url', 'The address must start with http:// or https://')
    // `user:pass@` would be kept in cloud.json and the model adapter's row and shown back as typed
    if (hasUserinfo(baseURL)) throw new RelayError(400, 'url_userinfo', USERINFO_TEXT)
    let apiKey = (input.apiKey ?? '').trim()
    // a row changed without a new key keeps the one it has, read back to ask the endpoint for its models
    const keptKeyRef = !apiKey && wantedRow && existing?.keyRef ? existing.keyRef : ''
    if (keptKeyRef) apiKey = await this.credential(keptKeyRef)
    if (!apiKey && !entry.auth.includes('none')) throw new RelayError(400, 'no_key', 'This provider needs a key')
    // not `bad_key`: the client reads that code as a retired sign-in
    if (apiKey && /\s/.test(apiKey)) throw new RelayError(400, 'key_shape', 'A key has no spaces in it')
    let capabilities: Capability[] = entry.capabilities
    if (entry.user_capabilities) {
      const said = (input.capabilities ?? (wantedRow ? existing?.capabilities : undefined) ?? []).filter((c): c is Capability => (CAPABILITIES as readonly string[]).includes(c))
      capabilities = CAPABILITIES.filter((c) => c === 'chat' || said.includes(c))
    }
    // A vendor that wants a session id per conversation (OpenCode Go) is reached through the
    // model adapter's catalog route of the same id, which sends it: the models are the ones that
    // route serves, and a typed id it does not know is left out (the adapter would refuse the row).
    const catalogRoute = Boolean(entry.session_header)
    const served = catalogRoute ? await this.catalogRouteModels(id) : []
    const listed = catalogRoute ? served.map((m) => ({ id: m })) : await listModelRows(entry.protocol, baseURL, apiKey)
    // The ids the person typed (a gateway that does not answer `GET /models`, or one model
    // wanted out of hundreds): first in the list, the endpoint's own after them; a typed id the
    // list also has keeps what the list said about it (OpenRouter's thinking levels). A row
    // changed without new ids keeps the ones it had; when the person trimmed the row's model
    // catalog (or asked for `catalogOnly`), only the kept chat models stay (#525).
    const keepCatalogOnly = input.catalogOnly === true || (input.models === undefined && existing?.customModels === true)
    const existingChatIds = existing?.models.filter((m) => m.kind === 'chat').map((m) => m.id)
    const typedInput = input.models ?? (wantedRow || existing?.customModels ? existingChatIds : undefined)
    const typed = typedModelIds(typedInput).filter((m) => !catalogRoute || served.includes(m))
    const typedRows = typed.map((mId) => listed.find((m) => m.id === mId) ?? existing?.models.find((m) => m.id === mId) ?? { id: mId })
    const restRows = keepCatalogOnly
      ? listed.filter((m) => !typed.includes(m.id) && kindOf(m.id) !== 'chat' && m.id !== entry.defaults.chat)
      : listed.filter((m) => !typed.includes(m.id))
    const chosenRows = [...typedRows, ...restRows]
    let models = keepCatalogOnly && !chosenRows.length ? [] : modelsOf({ ...entry, capabilities }, chosenRows)
    if (entry.user_capabilities) models = models.map((m) => ({ ...m, vision: capabilities.includes('vision') }))
    // A row with no chat model cannot be served (the model adapter refuses a route that resolves
    // no models) and nothing could pick from it: a plain sentence, before anything is written.
    const keptEmptyCatalog = input.models === undefined && existing?.customModels === true && existingChatIds?.length === 0
    if (!models.some((m) => m.kind === 'chat') && !keptEmptyCatalog) throw new RelayError(400, 'no_models', 'The endpoint did not list its models (GET /models). Type the ids of the models it serves, separated by commas.')
    const keyRef = keptKeyRef || (apiKey ? keyRefFor(rowId) : '')
    if (keyRef && !keptKeyRef) await this.ctx.credentials.set(credentialRef(keyRef), apiKey)
    // a hand-made endpoint reads as its host unless named, so several are told apart
    const fallbackLabel = entry.id === 'custom' ? hostNameOf(baseURL) : input.lang?.toLowerCase().startsWith('zh') ? entry.name_zh : entry.name
    const label = (input.label ?? '').trim() || (wantedRow ? existing?.label : undefined) || fallbackLabel
    const row: OwnProvider = {
      id: rowId,
      provider: id,
      label,
      protocol: entry.protocol,
      baseURL,
      keyRef,
      capabilities,
      models,
      at: Date.now(),
      ...(catalogRoute ? { catalogRoute } : {}),
      ...(keepCatalogOnly ? { customModels: true } : {}),
      ...(existing?.syncId ? { syncId: existing.syncId } : !isLoopbackUrl(baseURL) ? { syncId: canonicalSyncId(id, entry.protocol, baseURL, this.officialUrlsFor(id)) } : {}),
    }
    await this.writeOwnAdapterRow(row, ownProviderRow(row, entry.reasoning))
    this.state = { ...this.state, providers: { ...this.state.providers, [rowId]: row } }
    this.reconcileOwnRows()
    await this.writeState()
    await this.adoptOwnDefault(rowId, row)
    await this.alignTrimmedChatSelection(this.state.providers ?? {})
    await this.writeHands()
    this.broadcast()
    if (!this.providerSync.isApplying) this.providerSync.schedulePush(rowId)
    return row
  }

  /** The lowest free id for a hand-made endpoint's row: `custom`, then `custom-2`, `custom-3`, ... (#294). */
  private freeCustomRowId(): string {
    const taken = this.state.providers ?? {}
    if (!taken.custom) return 'custom'
    for (let n = 2; ; n++) if (!taken[`custom-${n}`]) return `custom-${n}`
  }

  /**
   * `POST /providers/rename`: a new name for an own row, in the pickers and the model adapter
   * alike; empty goes back to the row's host (a hand-made endpoint) or the catalogue's name.
   */
  async renameProvider(id: string, label: string, lang = ''): Promise<OwnProvider> {
    this.reconcileOwnRows()
    const row = this.state.providers?.[id]
    if (!row || id === CHATGPT_PROVIDER) throw new RelayError(404, 'not_found', 'No such row')
    const entry = this.catalogue.find((p) => p.id === row.provider)
    const name = label.trim().slice(0, 80) || (row.provider === 'custom' ? hostNameOf(row.baseURL) : lang.toLowerCase().startsWith('zh') ? entry?.name_zh : entry?.name) || id
    const renamed: OwnProvider = { ...row, label: name, at: Date.now() }
    await this.writeOwnAdapterRow(renamed, ownProviderRow(renamed, entry?.reasoning))
    this.state = { ...this.state, providers: { ...this.state.providers, [id]: renamed } }
    this.reconcileOwnRows()
    await this.writeState()
    this.broadcast()
    if (!this.providerSync.isApplying) this.providerSync.schedulePush(id)
    return renamed
  }

  /**
   * Keep each own-key row's chat models in `state.providers` aligned with what the model
   * adapter's settings row (`llm-pi-ai` `providers.<id>.models`) currently lists, when the
   * person trimmed or edited the catalog there (#525). Non-chat (`image`, `video`) models
   * stay on the row; a model's learned `reasoning` levels and `vision` capability are kept.
   */
  private reconcileOwnRows(pruneMissing = false): boolean {
    const providers = this.state.providers
    if (!providers) return false
    let written: Record<string, unknown> | undefined
    try {
      const current = this.ctx.settings.describe().find((d) => d.ns === LLM_ROW)
      written = (current?.value as { providers?: Record<string, unknown> } | undefined)?.providers
    } catch {
      written = undefined
    }
    if (!written) return false
    let nextProviders: Record<string, OwnProvider> | undefined
    const removed: string[] = []
    for (const [id, row] of Object.entries(providers)) {
      if (id === CHATGPT_PROVIDER || id === PROVIDER_ID) continue
      const raw = written[id]
      if (!Object.hasOwn(written, id)) {
        // Only an explicit document change after observing this live row is removal.
        // An adapter absent during startup is restored from the saved source instead.
        if (pruneMissing && !this.ownAdapterDormant(row) && this.seenOwnRows.get(id) === row) {
          nextProviders ??= { ...providers }
          delete nextProviders[id]
          this.seenOwnRows.delete(id)
          removed.push(id)
        }
        continue
      }
      if (!raw || typeof raw !== 'object') continue
      this.seenOwnRows.set(id, row)
      const rawModels = (raw as { models?: unknown }).models
      if (!Array.isArray(rawModels)) continue
      const entry = this.catalogue.find((p) => p.id === row.provider)
      const chatNow = row.models.filter((m) => m.kind === 'chat')
      const seen = new Set<string>()
      const nextChat: OwnModel[] = []
      for (const item of rawModels) {
        const m = typeof item === 'string' ? { id: item } : item && typeof item === 'object' ? (item as { id?: unknown; displayName?: unknown; input?: unknown }) : undefined
        const modelId = typeof m?.id === 'string' ? m.id.trim() : ''
        if (!modelId || seen.has(modelId)) continue
        seen.add(modelId)
        const prev = chatNow.find((x) => x.id === modelId)
        const displayName = typeof m?.displayName === 'string' ? m.displayName.trim() : ''
        const input = Array.isArray(m?.input) ? m.input : undefined
        const vision = row.capabilities.includes('vision') && (
          (input ? input.includes('image') : false) ||
          (prev ? prev.vision : entry?.user_capabilities ? true : entry ? sighted({ ...entry, capabilities: row.capabilities }, modelId) : false)
        )
        nextChat.push({
          id: modelId,
          name: displayName || prev?.name || modelId,
          vision,
          kind: 'chat',
          ...(prev?.reasoning ? { reasoning: prev.reasoning } : {}),
        })
      }
      const sameChat = nextChat.length === chatNow.length && nextChat.every((m, i) => m.id === chatNow[i]?.id && m.name === chatNow[i]?.name && m.vision === chatNow[i]?.vision)
      if (sameChat && (nextChat.length > 0 || row.customModels === true)) continue
      nextProviders ??= { ...providers }
      nextProviders[id] = {
        ...row,
        models: [...nextChat, ...row.models.filter((m) => m.kind !== 'chat')],
        customModels: true,
        at: Date.now(),
      }
      this.seenOwnRows.set(id, nextProviders[id])
    }
    if (!nextProviders) return false
    const editedIds = Object.keys(nextProviders).filter((id) => nextProviders![id] !== providers[id])
    const removedSyncIds = removed
      .map((id) => providers[id])
      .filter((row): row is OwnProvider => row !== undefined && !isLoopbackUrl(row.baseURL))
      .map((row) => this.syncIdForRow(row))
    this.state = { ...this.state, providers: nextProviders }
    for (const id of removed) {
      if (this.state.handsProvider === id) {
        delete this.state.handsProvider
        delete this.state.handsModel
      }
      const media = this.state.media
      if (media?.imageProvider === id || media?.videoProvider === id) {
        const next = { ...media }
        if (next.imageProvider === id) { delete next.imageProvider; delete next.imageModel }
        if (next.videoProvider === id) { delete next.videoProvider; delete next.videoModel }
        this.state = { ...this.state, media: next }
      }
    }
    // Serialize selection changes after the synchronous source edit. Saved credentials stay
    // in the vault; editing a model list is not a request to destroy a key.
    void this.serialize(async () => {
      for (const row of Object.values(this.state.providers ?? {})) {
        if (this.ownAdapterDormant(row)) await this.writeOwnAdapterRow(row, {})
      }
      for (const id of removed) {
        if (!this.state.providers?.[id]) await this.releaseChatRoute(id)
      }
      await this.alignTrimmedChatSelection(this.state.providers ?? {})
      await this.writeState()
      await this.writeHands()
    }).catch((error: unknown) => this.ctx.logger.warn('nanomuse: model choices not aligned: %s', message(error)))
    void this.writeState().catch((error: unknown) => this.ctx.logger.warn('nanomuse: state write failed: %s', message(error)))
    if (!this.providerSync.isApplying) {
      for (const id of editedIds) this.providerSync.schedulePush(id)
      for (const syncId of removedSyncIds) {
        void this.providerSync.pushDeleted(syncId).catch((error: unknown) => this.ctx.logger.warn('nanomuse: provider sync delete failed: %s', message(error)))
      }
    }
    return true
  }

  /** Move the chat slot onto a remaining model of the row when its previous model was trimmed out of the catalog. */
  private async alignTrimmedChatSelection(providers: Record<string, OwnProvider>): Promise<void> {
    const svc = this.defaultModelService()
    if (!svc) return
    try {
      const current = svc.currentSelection()
      const row = providers[current.provider]
      if (!row || row.models.some((m) => m.kind === 'chat' && m.id === current.model)) return
      const nextModel = this.ownModelFor(row, 'chat')
      if (!nextModel) {
        await this.releaseChatRoute(current.provider)
        return
      }
      await svc.saveSelection({ provider: current.provider, model: nextModel })
      await this.mainChatFollows(current.provider, nextModel)
    } catch {
      // best-effort alignment
    }
  }

  /**
   * The saved own-key rows written to the model adapter again, where the row it has differs from
   * what the catalogue now says (a vendor's thinking levels learned after the key was saved).
   * The adapter's settings entry may not be registered yet while the host starts: a few quiet
   * retries, then the next start.
   */
  private refreshOwnRows(attempt = 0): void {
    this.reconcileOwnRows()
    const rows = Object.entries(this.state.providers ?? {}).filter(([id]) => id !== CHATGPT_PROVIDER && id !== PROVIDER_ID)
    if (!rows.length) return
    let current: { value?: unknown } | undefined
    try {
      current = this.ctx.settings.describe().find((d) => d.ns === LLM_ROW)
    } catch {
      current = undefined
    }
    if (!current) {
      if (attempt < 4) {
        if (this.ownRowsTimer) clearTimeout(this.ownRowsTimer)
        this.ownRowsTimer = setTimeout(() => {
          this.ownRowsTimer = undefined
          this.refreshOwnRows(attempt + 1)
        }, 3000 * (attempt + 1))
        this.ownRowsTimer.unref?.()
      }
      return
    }
    const written = (current.value as { providers?: Record<string, unknown> } | undefined)?.providers ?? {}
    const before = new Map(rows.map(([id]) => [id, canonical(written[id] ?? null)]))
    void this.serialize(async () => {
      for (const [id, row] of rows) {
        if (this.state.providers?.[id] !== row) continue
        const entry = this.catalogue.find((p) => p.id === row.provider)
        const wanted = this.ownAdapterDormant(row) ? undefined : ownProviderRow(row, entry?.reasoning)
        const expectedWrite = canonical(wanted ?? null)
        if (canonical(written[id] ?? null) === expectedWrite) continue
        const descriptor = this.ctx.settings.describe().find((d) => d.ns === LLM_ROW)
        const live = (descriptor?.value as { providers?: Record<string, unknown> } | undefined)?.providers?.[id]
        if (this.state.providers?.[id] !== row || canonical(live ?? null) !== before.get(id)) continue
        await this.writeOwnAdapterRow(row, wanted ?? {}, descriptor?.revision).catch((error: unknown) => this.ctx.logger.warn('nanomuse: own-key row %s not refreshed: %s', id, message(error)))
        await this.repairOwnRefresh(id, row, expectedWrite)
      }
    }).catch((error: unknown) => this.ctx.logger.warn('nanomuse: own-key refresh interrupted: %s', message(error)))
  }

  /** An empty list means no chat source, because the host treats [] as its default catalog. */
  private ownAdapterDormant(row: OwnProvider): boolean {
    return row.customModels === true && !row.models.some((model) => model.kind === 'chat')
  }

  private async writeOwnAdapterRow(row: OwnProvider, profile: Record<string, unknown>, revision?: number): Promise<void> {
    if (this.ownAdapterDormant(row)) {
      this.seenOwnRows.delete(row.id)
      await this.ctx.settings.mutate(LLM_ROW, [{ op: 'unset', path: ['providers', row.id] }], revision)
    } else {
      await this.ctx.settings.update(LLM_ROW, { providers: { [row.id]: profile } }, revision)
    }
  }

  /** Remove only our late write, with bounded retries if another settings row moved. */
  private async repairOwnRefresh(id: string, row: OwnProvider, expectedWrite: string): Promise<void> {
    for (let attempt = 0; attempt < 3; attempt++) {
      const latest = this.state.providers?.[id]
      if (latest === row) return
      const current = this.ctx.settings.describe().find((d) => d.ns === LLM_ROW)
      if (!current) return
      // Native descriptors project schema defaults into value. Compare the actual user
      // override when available, so defaults do not disguise the row this refresh wrote.
      const document = current.user ?? current.value
      const actual = (document as { providers?: Record<string, unknown> } | undefined)?.providers?.[id]
      if (canonical(actual ?? null) !== expectedWrite) return
      try {
        if (!latest) {
          await this.ctx.settings.mutate(LLM_ROW, [{ op: 'unset', path: ['providers', id] }], current.revision)
        } else {
          const hint = this.catalogue.find((p) => p.id === latest.provider)?.reasoning
          await this.writeOwnAdapterRow(latest, ownProviderRow(latest, hint), current.revision)
        }
        return
      } catch (error) {
        if ((error as { code?: unknown }).code !== 'SETTINGS_CONFLICT' || attempt === 2) throw error
      }
    }
  }

  /**
   * The "Use it for" card (0.1.41): the slots an own row could take and the model each would
   * get — the catalogue's `defaults.<slot>` when the row lists it, else its first model with
   * the capability. A slot the row has no model for is left out, so the card shows no toggle for it.
   */
  slotOffer(id: string): SlotOffer {
    this.reconcileOwnRows()
    const row = this.state.providers?.[id]
    if (!row) return {}
    const offer: SlotOffer = {}
    for (const slot of SLOTS) {
      const model = this.ownModelFor(row, slot)
      if (model) offer[slot] = model
    }
    return offer
  }

  /**
   * *Use it*: every ticked slot switches to the row, model as `slotOffer` says, through the
   * same setters the Models page uses. Unticked slots change nothing. Returns what was set.
   */
  async adoptProvider(id: string, slots: Slot[]): Promise<SlotOffer> {
    const row = this.state.providers?.[id]
    if (!row) throw new RelayError(404, 'not_found', 'No such row')
    const offer = this.slotOffer(id)
    const done: SlotOffer = {}
    for (const slot of SLOTS) {
      const model = offer[slot]
      if (!slots.includes(slot) || !model) continue
      if (slot === 'chat') await this.setChatModel(model, id)
      else if (slot === 'hands') await this.setHandsModel(model, id)
      else if (slot === 'image') await this.setImageModel(model, id)
      else await this.setVideoModel(model, id)
      done[slot] = model
    }
    return done
  }

  /** New chats answer through the first own key when the default is still dsh's stock DeepSeek without a key (as `adoptDefaultModel` does for the account). */
  private async adoptOwnDefault(id: string, row: OwnProvider): Promise<void> {
    const pick = row.models.find((m) => m.kind === 'chat')
    const svc = this.defaultModelService()
    if (!pick || !svc) return
    try {
      const current = svc.currentSelection()
      if (current.provider !== 'deepseek-official' && current.provider !== 'deepseek-account') return
      if ((await this.ctx.credentials.resolve(credentialRef('DEEPSEEK_API_KEY')))?.value) return
      const entry = this.catalogue.find((p) => p.id === row.provider)
      const model = entry?.defaults.chat && row.models.some((m) => m.id === entry.defaults.chat) ? entry.defaults.chat : pick.id
      await svc.saveSelection({ provider: id, model })
      this.ctx.logger.info('nanomuse: new sessions answer through %s/%s', id, model)
      await this.mainChatFollows(id, model)
    } catch (error: unknown) {
      this.ctx.logger.warn('nanomuse: could not make the own key the default: %s', message(error))
    }
  }

  /**
   * `POST /providers/remove`: the row, the credential and the choices that pointed at it.
   * `cloudModelsOn` is true when the row was the last chat source while the account's models
   * were off, so they are on again (the person reads one sentence under the row).
   */
  async removeProvider(id: string): Promise<{ cloudModelsOn: boolean }> {
    if (id === CHATGPT_PROVIDER) {
      await this.chatGptLogout()
      return { cloudModelsOn: false }
    }
    const row = this.state.providers?.[id]
    if (!row) throw new RelayError(404, 'not_found', 'No such row')
    const syncId = !isLoopbackUrl(row.baseURL) ? this.syncIdForRow(row) : ''
    const cloudModelsOn = await this.dropOwnRow(id, row)
    this.broadcast()
    if (syncId && !this.providerSync.isApplying) {
      void this.providerSync.pushDeleted(syncId).catch((error: unknown) => this.ctx.logger.warn('nanomuse: provider sync delete failed: %s', message(error)))
    }
    return { cloudModelsOn }
  }

  // ---- own-key provider multi-device sync (/v1/me/providers) --------------------------

  private officialUrlsFor(providerSlug: string): string[] {
    const entry = this.catalogue.find((p) => p.id === providerSlug)
    if (!entry) return []
    return [entry.base_url, entry.base_url_global].filter((u): u is string => Boolean(u))
  }

  private syncIdForRow(row: OwnProvider): string {
    return row.syncId || canonicalSyncId(row.provider, row.protocol, row.baseURL, this.officialUrlsFor(row.provider))
  }

  private async toSyncEntry(localId: string, row: OwnProvider): Promise<LocalProviderEntry | undefined> {
    if (localId === CHATGPT_PROVIDER || localId === PROVIDER_ID) return undefined
    if (row.provider === CHATGPT_PROVIDER || row.provider === PROVIDER_ID) return undefined
    if (!row.baseURL || isLoopbackUrl(row.baseURL) || hasUserinfo(row.baseURL)) return undefined
    const apiKey = row.keyRef ? (await this.credential(row.keyRef)).trim() : ''
    const entry = this.catalogue.find((p) => p.id === row.provider)
    if (!apiKey && !entry?.auth.includes('none')) return undefined
    const baseUrl = row.baseURL.trim().replace(/\/+$/, '')
    const chatModels = row.models.filter((m) => m.kind === 'chat').map((m) => m.id).slice(0, 200)
    return {
      localId,
      syncId: this.syncIdForRow(row),
      updatedAt: row.at,
      payload: {
        provider: row.provider,
        label: row.label,
        protocol: row.protocol,
        baseUrl,
        appendV1: baseUrl.toLowerCase().endsWith('/v1'),
        apiKey,
        models: chatModels,
        customModels: Boolean(row.customModels),
        capabilities: row.capabilities,
        enabled: true,
      },
    }
  }

  private async listSyncableProviders(): Promise<LocalProviderEntry[]> {
    this.reconcileOwnRows()
    const out: LocalProviderEntry[] = []
    const seen = new Set<string>()
    for (const [id, row] of Object.entries(this.state.providers ?? {})) {
      const entry = await this.toSyncEntry(id, row)
      if (!entry || seen.has(entry.syncId)) continue
      seen.add(entry.syncId)
      out.push(entry)
    }
    return out
  }

  private async resolveSyncableProvider(localId: string): Promise<LocalProviderEntry | undefined> {
    const row = this.state.providers?.[localId]
    return row ? this.toSyncEntry(localId, row) : undefined
  }

  private applyRemoteProvider(record: RelayProviderRecord): Promise<void> {
    const epoch = this.accountEpoch
    return this.serialize(async () => {
      if (epoch !== this.accountEpoch || !this.providerSync.view().enabled) return
      if (record.deleted || !record.baseUrl || isLoopbackUrl(record.baseUrl) || hasUserinfo(record.baseUrl)) return
      const existingEntry = Object.entries(this.state.providers ?? {}).find(
        ([id, row]) =>
          id !== CHATGPT_PROVIDER &&
          id !== PROVIDER_ID &&
          (row.syncId === record.id || id === record.id || this.syncIdForRow(row) === record.id),
      )
      const existing = existingEntry?.[1]
      if (record.enabled === false && !existing) return
      const providerSlug = (record.provider ?? 'custom').trim().toLowerCase()
      const catEntry = this.catalogue.find((p) => p.id === providerSlug) ?? this.catalogue.find((p) => p.id === 'custom')
      const resolvedProvider = catEntry && catEntry.id === providerSlug ? providerSlug : 'custom'
      const protocol = record.protocol === 'anthropic' || record.protocol === 'gemini' || record.protocol === 'openai-responses' ? record.protocol : 'openai'
      let baseURL = record.baseUrl.trim().replace(/\/+$/, '')
      if ((protocol === 'openai' || protocol === 'openai-responses') && record.appendV1 && !/\/v\d+(?:beta)?$/i.test(baseURL)) {
        baseURL = `${baseURL}/v1`
      }
      const rowId = existing?.id
        ?? (resolvedProvider !== 'custom' && record.id === resolvedProvider && !this.state.providers?.[resolvedProvider]
          ? resolvedProvider
          : this.freeCustomRowId())
      const apiKey = (record.apiKey ?? '').trim()
      if (!apiKey && !catEntry?.auth.includes('none')) return
      const keyRef = apiKey ? (existing?.keyRef || keyRefFor(rowId)) : ''
      if (keyRef && apiKey) await this.ctx.credentials.set(credentialRef(keyRef), apiKey)
      const rawCaps = (record.capabilities ?? []).filter((c): c is Capability => (CAPABILITIES as readonly string[]).includes(c))
      const capabilities: Capability[] = rawCaps.length
        ? CAPABILITIES.filter((c) => c === 'chat' || rawCaps.includes(c))
        : catEntry?.capabilities.length
          ? [...catEntry.capabilities]
          : ['chat']
      const effectiveEntry: ProviderEntry = catEntry
        ? { ...catEntry, protocol, capabilities }
        : {
            id: resolvedProvider,
            name: record.label || hostNameOf(baseURL),
            name_zh: record.label || hostNameOf(baseURL),
            protocol,
            base_url: baseURL,
            key_url: '',
            key_hint: '',
            auth: ['key', 'none'],
            auth_capabilities: {},
            regions: ['cn', 'global'],
            capabilities,
            user_capabilities: true,
            defaults: {},
            note: '',
            note_zh: '',
            verified: '',
          }
      const catalogRoute = Boolean(catEntry?.id === resolvedProvider && catEntry?.session_header)
      const remoteModels = typedModelIds(record.models ?? [])
      let models: OwnModel[]
      if (remoteModels.length > 0) {
        models = modelsOf(effectiveEntry, remoteModels)
      } else if (catalogRoute) {
        const served = await this.catalogRouteModels(resolvedProvider)
        models = modelsOf(effectiveEntry, served)
      } else {
        const listed = await listModelRows(protocol, baseURL, apiKey, fetch, 5000).catch(() => [])
        models = modelsOf(effectiveEntry, listed)
      }
      if (effectiveEntry.user_capabilities) {
        models = models.map((m) => ({ ...m, vision: capabilities.includes('vision') }))
      }
      const customModels = Boolean(record.customModels) || !models.some((m) => m.kind === 'chat')
      const label = (record.label ?? '').trim() || existing?.label || (resolvedProvider === 'custom' ? hostNameOf(baseURL) : catEntry?.name ?? rowId)
      const row: OwnProvider = {
        id: rowId,
        provider: resolvedProvider,
        label,
        protocol,
        baseURL,
        keyRef,
        capabilities,
        models,
        at: Math.max(record.updatedAt * 1000, Date.now()),
        syncId: record.id,
        ...(catalogRoute ? { catalogRoute: true } : {}),
        ...(customModels ? { customModels: true } : {}),
      }
      await this.writeOwnAdapterRow(row, ownProviderRow(row, catEntry?.reasoning))
      this.state = { ...this.state, providers: { ...this.state.providers, [rowId]: row } }
      this.reconcileOwnRows()
      await this.writeState()
      await this.adoptOwnDefault(rowId, row)
      await this.alignTrimmedChatSelection(this.state.providers ?? {})
      await this.writeHands()
      this.broadcast()
    })
  }

  private removeRemoteProvider(syncId: string): Promise<void> {
    const epoch = this.accountEpoch
    return this.serialize(async () => {
      if (epoch !== this.accountEpoch || !this.providerSync.view().enabled) return
      const match = Object.entries(this.state.providers ?? {}).find(
        ([id, row]) =>
          id !== CHATGPT_PROVIDER &&
          id !== PROVIDER_ID &&
          (row.syncId === syncId || id === syncId || this.syncIdForRow(row) === syncId),
      )
      if (!match) return
      const [id, row] = match
      await this.dropOwnRow(id, row)
      this.broadcast()
    })
  }

  /** Removes the row and what pointed at it; true when the account's models had to come back on. */
  private async dropOwnRow(id: string, row: OwnProvider): Promise<boolean> {
    this.seenOwnRows.delete(id)
    try {
      await this.ctx.settings.mutate(LLM_ROW, [{ op: 'unset', path: ['providers', id] }])
    } catch (error: unknown) {
      this.ctx.logger.debug('nanomuse: provider row %s not removed: %s', id, message(error))
    }
    if (row.keyRef) await this.ctx.credentials.unset(credentialRef(row.keyRef)).catch(() => undefined)
    const providers = { ...this.state.providers }
    delete providers[id]
    this.state = { ...this.state, providers }
    if (this.state.handsProvider === id) {
      delete this.state.handsProvider
      delete this.state.handsModel
    }
    if (this.state.media?.imageProvider === id || this.state.media?.videoProvider === id) {
      const media: MediaState = { ...this.state.media }
      if (media.imageProvider === id) {
        delete media.imageProvider
        delete media.imageModel
      }
      if (media.videoProvider === id) {
        delete media.videoProvider
        delete media.videoModel
      }
      this.state = { ...this.state, media }
    }
    const cloudModelsOn = await this.releaseChatRoute(id)
    await this.writeState()
    await this.writeHands()
    return cloudModelsOn
  }

  /**
   * A provider route is going away (an own row removed, the account signed out). A chat slot
   * or the main chat still naming it would send every turn to a route no adapter serves, and
   * the person would read `no adapter registered for provider "custom"` (NO_ADAPTER) with
   * nothing to do about it. The slot moves to the first chat model left (the account's, then
   * the own rows'). When nothing is left because the account's models are switched off, they
   * come back on and the slot takes the account's chat model (the same rule as the switch
   * itself, which refuses to go off while nothing else could answer); only with no account at
   * all does the slot fall back to dsh's stock DeepSeek default, which the next key or sign-in
   * adopts again as it does on a fresh profile. The main chat follows when it sat on that
   * route. Returns true when the account's models came back on.
   */
  private async releaseChatRoute(id: string): Promise<boolean> {
    const svc = this.defaultModelService()
    if (!svc) return false
    let cloudModelsOn = false
    try {
      let to: { provider: string; model: string } | undefined
      if (svc.currentSelection().provider === id) {
        let next = this.chatOptions().find((o) => o.provider !== id)
        if (!next && this.state.cloudModelsOff && this.signedInCache && this.state.account) {
          const { cloudModelsOff: _off, ...rest } = this.state
          this.state = rest
          next = this.chatOptions().find((o) => o.provider !== id)
          cloudModelsOn = true
          this.ctx.logger.info('nanomuse: %s was the last chat source; the account\'s models are on again', id)
        }
        to = next ? { provider: next.provider, model: next.id } : { ...STOCK_DEFAULT_MODEL }
        await svc.saveSelection(to)
        this.ctx.logger.info('nanomuse: %s is gone; new chats answer through %s/%s', id, to.provider, to.model)
      }
      const main = this.syncMainSession()
      if (main) {
        const current = await this.sessionSelection(main).catch(() => undefined)
        const held = this.cloudOnce.get(main)
        if (current?.provider === id || held?.provider === id) {
          to ??= svc.currentSelection()
          await this.mainChatFollows(to.provider, to.model)
        }
      }
    } catch (error: unknown) {
      this.ctx.logger.warn('nanomuse: the chat slot could not leave %s: %s', id, message(error))
    }
    return cloudModelsOn
  }

  /** `POST /chatgpt/login`: starts the runtime's sign-in and returns the page to open; `done` follows in the live state. */
  chatGptLogin(): Promise<string> {
    return this.chatgpt.beginLogin()
  }

  /** The proxy came up: the `chatgpt` row — the loopback URL, the local token as a credential, the models it lists, chat and vision. */
  private async chatGptReady(url: string, token: string, models: string[]): Promise<void> {
    await this.ctx.credentials.set(credentialRef(CHATGPT_KEY_REF), token)
    const entry = this.catalogue.find((p) => p.id === 'openai')
    const capabilities: Capability[] = entry ? capabilitiesForAuth(entry, 'oauth-chatgpt').filter((c) => c !== 'image' && c !== 'video') : ['chat', 'vision']
    const listed = models.length ? models : await listModels('openai', url, token)
    const ids = listed.length ? listed : ['gpt-6.1-sol', 'gpt-6-sol', 'gpt-6-luna', 'gpt-6-astra', 'gpt-5.6-sol', 'gpt-5.4', 'gpt-5.4-mini']
    const label = this.chatgpt.login.label || this.state.chatgpt?.label || 'ChatGPT'
    const own: OwnModel[] = ids.map((id) => ({ id, name: id, vision: capabilities.includes('vision'), kind: 'chat' as const }))
    const row: OwnProvider = { id: CHATGPT_PROVIDER, provider: CHATGPT_PROVIDER, label, protocol: 'openai', baseURL: url, keyRef: CHATGPT_KEY_REF, capabilities, models: own, at: Date.now() }
    await this.ctx.settings.update(LLM_ROW, { providers: { [CHATGPT_PROVIDER]: ownProviderRow(row) } })
    const fresh = !this.state.chatgpt
    this.state = { ...this.state, providers: { ...this.state.providers, [CHATGPT_PROVIDER]: row }, chatgpt: { label, at: this.state.chatgpt?.at ?? Date.now() } }
    await this.writeState()
    if (fresh) await this.adoptOwnDefault(CHATGPT_PROVIDER, row)
    await this.writeHands()
    this.broadcast()
  }

  /** The runtime says the sign-in is gone: the row goes with it. */
  private async chatGptGone(): Promise<void> {
    const row = this.state.providers?.[CHATGPT_PROVIDER]
    if (row) await this.dropOwnRow(CHATGPT_PROVIDER, row)
    delete this.state.chatgpt
    await this.writeState()
    this.broadcast()
  }

  /** `POST /chatgpt/logout`: the runtime forgets the tokens, the proxy stops, the row goes. */
  async chatGptLogout(): Promise<void> {
    await this.chatgpt.logout()
    await this.chatGptGone()
  }

  /** The chat model new chats answer through and where it lives: the account, an own row, or something else of dsh's (`provider` then names it, `model` empty). */
  /**
   * The ids this computer runs its chats under, for `hello` (relay 0.28): `cloud` and the
   * model when the chat slot is the account's models; the catalogue id of the own row and
   * its model when it is a key of the person's own; nothing when the slot is unset or names
   * a provider this plugin does not know. Plain ids only, never the URL or the key.
   */
  private helloLlm(): { provider: string; model: string } | undefined {
    const chat = this.chatChoice()
    if (!chat.provider || !chat.model) return undefined
    if (chat.provider === PROVIDER_ID) return helloLlm('cloud', chat.model)
    const row = this.state.providers?.[chat.provider]
    return row ? helloLlm(row.provider, chat.model) : undefined
  }

  /** Desktop memory written on behalf of an account stays with that account in proactive requests. */
  get feedOwner(): string | undefined {
    if (this.changingAccount || this.state.accountTransition) return undefined
    return this.state.account ? 'account:' + this.state.account.id : 'local'
  }

  /** Pin a local goal to its originating installation even when sharing is off. */
  roomOwner(legacySession?: string): string {
    const account = (legacySession && this.state.sync?.owners?.[legacySession]) || this.state.account?.id ||
      (legacySession && this.state.sync?.accountId)
    return account && this.state.deviceId
      ? createHash('sha256').update(JSON.stringify([this.relay.origin, account, this.state.deviceId])).digest('hex') : ''
  }

  roomAccess(): RoomAccess | undefined {
    const sync = this.sync, generation = sync?.roomGeneration, device = this.state.deviceId
    if (!sync || !generation || !device || !this.state.account || this.changingAccount || this.state.accountTransition ||
        sync.state.accountId !== this.state.account.id) return
    return {
      key: this.roomOwner(), accountId: this.state.account.id, device, generation: `${this.accountEpoch}:${generation}`,
      request: request => sync.roomRequest(generation, request),
      cid: sessionId => sync.owns(sessionId) ? sync.cidOf(sessionId) : undefined,
    }
  }

  private announcementScope(): string {
    if (this.changingAccount || this.state.accountTransition) return ''
    return createHash('sha256').update(JSON.stringify([this.relay.origin, this.state.account?.id ?? 'guest'])).digest('hex')
  }

  async prepareFeed(system: string, input: string, signal: AbortSignal): Promise<string> {
    const llm = this.ctx.get('llm')
    const choice = this.defaultModelService()?.currentSelection()
    if (!llm || !choice?.provider || !choice.model) throw new Error('No chat model is available')
    const sessionId = ('feed-' + randomUUID()) as SessionId
    this.provenance.setRun(sessionId, 'feed')
    let text = '', finished = false
    try {
      for await (const part of llm.stream({ ...choice, system, messages: [{ role: 'user', content: [{ type: 'text', text: input }] }],
        tools: [], maxTokens: 1600, sessionId, signal })) {
        if (part.type === 'text-delta') text += part.text
        if (part.type === 'tool-call-delta' || (part.type === 'block-end' && part.block.type === 'tool-call') || text.length > 16_000) throw new Error('Invalid preparation response')
        if (part.type === 'finish') finished = part.reason.kind === 'stop'
      }
      if (!finished || signal.aborted) throw new Error('Preparation did not finish')
      return text
    } finally {
      this.provenance.forget(sessionId)
    }
  }

  chatChoice(): { provider: string; model: string } {
    try {
      const current = this.defaultModelService()?.currentSelection()
      if (!current) return { provider: '', model: '' }
      if (current.provider === PROVIDER_ID || this.state.providers?.[current.provider]) return current
      return { provider: current.provider, model: '' }
    } catch {
      return { provider: '', model: '' }
    }
  }

  // ---- connectors shared across devices (C3) ---------------------------------------

  /**
   * The `device` of a profile write: this device's stable id, as the hub's hello says it
   * (contract C3) — the relay replaces only the connectors whose `device_id` is the writer's
   * and refuses entries naming another device, so the two must be the same string.
   */
  private writerId(): string {
    return this.state.deviceId || this.deviceName()
  }

  /** Write this device's connections to the account's profile (ids, labels, where; never a credential). */
  private async publishConnectors(): Promise<void> {
    const connectors = (this.ctx as unknown as { get(name: string): unknown }).get('nanomuseConnectors') as { view(): { connections: Parameters<typeof sharedConnectors>[0] } } | undefined
    const token = await this.token()
    if (!connectors || !token || !this.state.account) return
    const rows = sharedConnectors(connectors.view().connections, this.deviceName(), this.state.deviceId ?? '')
    const key = JSON.stringify(rows.map(({ at: _at, ...rest }) => rest))
    if (key === this.lastSharedConnectors) return
    // Only the connectors: the relay keeps the look as it is for a write that carries nothing
    // else. (0.1.36 sent the look this device wore too, so a desktop that had just signed in,
    // still wearing the default, renamed the account's muse back to "nanoMuse" and took a drawn
    // face off every device before its first pull landed.)
    await this.relay.putConnectors(token, rows, this.state.deviceId ?? '', this.writerId())
    this.lastSharedConnectors = key
    await this.profile.pull(token, true).catch(() => undefined)
  }

  /** The relay this service talks to. */
  get baseURL(): string {
    return this.relay.origin
  }

  /** Signed in, as far as the last check went (no credential read). */
  get signedIn(): boolean {
    return this.signedInCache
  }

  async status(): Promise<CloudStatus> {
    const token = await this.token()
    const signedIn = Boolean(token && this.state.account)
    this.signedInCache = signedIn
    return {
      signedIn,
      ready: signedIn || (await this.otherProviderReady()),
      baseURL: this.relay.origin,
      ...(this.state.account ? { account: this.state.account } : {}),
      models: this.state.models ?? [],
      chatModel: this.chatModel(),
      handsModel: this.handsModel(),
      profile: this.profile.current(),
      hub: this.hubState(),
    }
  }

  private defaultModelService(): { currentSelection(): { provider: string; model: string }; saveSelection(next: { provider: string; model: string }): Promise<void> } | undefined {
    return (this.ctx as unknown as { get(name: string): unknown }).get('agentDefaultModel') as ReturnType<NanomuseCloud['defaultModelService']>
  }

  /** The account model new chats answer through, when the default is ours; empty when another provider is chosen. */
  chatModel(): string {
    try {
      const current = this.defaultModelService()?.currentSelection()
      return current?.provider === PROVIDER_ID ? current.model : ''
    } catch {
      return ''
    }
  }

  /**
   * Make an account chat model — or an own row's (C11) — the default for new chats (Settings →
   * Models → Chat). The hands, the pictures and the clips follow the chat provider while the
   * person has not chosen them, so the hands' environment is written again.
   */
  async setChatModel(id: string, provider = PROVIDER_ID): Promise<void> {
    if (!this.chatOptions().some((o) => o.id === id && o.provider === provider)) throw new RelayError(400, 'bad_model', 'Not a chat model of the account or of an own key')
    const svc = this.defaultModelService()
    if (!svc) throw new RelayError(503, 'no_models', 'Not available yet')
    await svc.saveSelection({ provider, model: id })
    await this.mainChatFollows(provider, id).catch((error: unknown) => this.ctx.logger.warn('nanomuse cloud: the main chat did not follow the chat model: %s', message(error)))
    await this.writeHands().catch((error: unknown) => this.ctx.logger.warn('nanomuse cloud: hands model not written: %s', message(error)))
    this.broadcast()
  }

  /**
   * The main chat follows the chat slot. Every session keeps the model it was given, and the
   * slot (`agentDefaultModel`) is the default for new ones; but the main chat is the one
   * conversation the Chat tab always shows and is never new, so on 0.1.41 the Models page could
   * not move it off the provider it started on: a person who saved a key of their own saw their
   * side chats answer through it while the main chat kept nanoMuse Cloud under the face. The
   * main chat's own selection now moves with the slot (the same `selectModel` the chat's own
   * picker makes); side chats are left as they are; nothing is written when the session already
   * says so. A main chat under *Use nanoMuse Cloud this time* finishes that turn on the account
   * and comes back to the pick. True when the session was moved (or will be after the turn).
   */
  async mainChatFollows(provider: string, model: string): Promise<boolean> {
    const main = this.syncMainSession()
    const ctx = this.sessionCtx
    if (!main || !ctx) return false
    const held = this.cloudOnce.get(main)
    if (held) {
      if (held.provider === provider && held.model === model) return false
      this.cloudOnce.set(main, { provider, model, at: held.at })
      return true
    }
    const current = await this.sessionSelection(main).catch(() => undefined)
    if (current && current.provider === provider && current.model === model) return false
    await ctx.sessionController.selectModel({ sessionId: main as SessionId, provider, model })
    this.ctx.logger.info('nanomuse: the main chat follows the chat model, %s/%s', provider, model)
    return true
  }

  /** A session's model as dsh resolves it: a pending choice, else the last request's, else the slot. */
  private async sessionSelection(sessionId: string): Promise<{ provider: string; model: string; reasoningEffort?: string } | undefined> {
    const ctx = this.sessionCtx
    if (!ctx) return undefined
    const resolved = await ctx.sessionController.resolveAgent(sessionId as SessionId)
    if ('error' in resolved) throw new RelayError(404, 'not_found', String(resolved.error))
    type Selection = { provider: string; model: string; reasoningEffort?: string }
    const session = resolved.agent.session as unknown as { requestHeader?(): { config?: Selection } | undefined }
    const projections = (ctx as unknown as { get(name: string): unknown }).get('sessionProjections') as { stateOf(session: unknown, key: string): { pending?: Selection | null } | undefined } | undefined
    const pending = projections?.stateOf(resolved.agent.session, 'modelSelection')?.pending ?? undefined
    const logged = session.requestHeader?.()?.config
    return pending ?? (logged?.provider && logged.model ? logged : this.defaultModelService()?.currentSelection())
  }

  /** The chat slot as the Models page shows it: the provider's label next to the id. */
  private labelOf(provider: string): string {
    if (provider === PROVIDER_ID) return 'nanoMuse Cloud'
    return this.state.providers?.[provider]?.label ?? provider
  }

  /** `GET /models`: the four slots, what each uses and lists (0.1.41). */
  async modelsView(): Promise<ModelsView> {
    const signedIn = this.signedInCache && Boolean(this.state.account)
    const chat = this.chatChoice()
    const hands = this.handsChoice()
    const image = await this.imageEndpoint()
    const video = await this.videoEndpoint()
    const media = this.state.media ?? {}
    const slot = (provider: string, model: string, options: ModelOption[], chosen: boolean): SlotView => ({ provider, providerLabel: provider ? this.labelOf(provider) : '', model, options, chosen })
    // what *Automatic* gives right now: the order with the stored choice set aside
    const auto = (provider: string, model: string): NonNullable<SlotView['auto']> => ({ provider, providerLabel: provider ? this.labelOf(provider) : '', model })
    const handsAuto = this.handsChoice({ auto: true })
    const imageAuto = await this.imageEndpoint({ auto: true })
    const videoAuto = await this.videoEndpoint({ auto: true })
    // `chosen`: a stored choice that is the one in use (a stale one, say of a row that went, counts as automatic)
    const handsChosen = Boolean(this.state.handsModel) && hands.model === this.state.handsModel && hands.provider === (this.state.handsProvider ?? PROVIDER_ID)
    const imageChosen = Boolean(media.imageModel) && image?.model === media.imageModel && image?.instanceId === (media.imageProvider ?? PROVIDER_ID)
    const videoChosen = Boolean(media.videoModel) && media.videoModel !== VIDEO_OFF && video?.model === media.videoModel && (!media.videoProvider || video?.instanceId === media.videoProvider)
    return {
      signedIn,
      cloudModels: this.cloudModels(),
      slots: {
        chat: slot(chat.provider, chat.model, this.chatOptions(), Boolean(chat.provider)),
        hands: { ...slot(hands.provider, hands.model, this.handsOptions(), handsChosen), auto: auto(handsAuto.provider, handsAuto.model) },
        image: { ...slot(image?.instanceId ?? '', image?.model ?? '', this.imageOptions(), imageChosen), auto: auto(imageAuto?.instanceId ?? '', imageAuto?.model ?? '') },
        video: { ...slot(video?.instanceId ?? '', video?.model ?? '', await this.videoOptions(), videoChosen), ...(media.videoModel === VIDEO_OFF ? { off: true } : {}), auto: auto(videoAuto?.instanceId ?? '', videoAuto?.model ?? '') },
      },
      handsExcluded: this.handsExcluded(),
    }
  }

  /**
   * *Use nanoMuse Cloud this time* under a failed turn (contract section 4): the session's
   * next request goes through the account's recommended chat model, and the selection it had
   * is put back when that turn ends; the chat slot (the default for new chats) is left as it
   * was, whatever dsh saved along the way. The browser half then sends the words again.
   */
  async retryOnCloud(sessionId: string): Promise<{ provider: string; model: string }> {
    const token = await this.token()
    if (!token || !this.state.account) throw new RelayError(401, 'signed_out', 'Sign in to use nanoMuse Cloud')
    const pick = pickChatModel(this.state.models ?? [])
    if (!pick) throw new RelayError(409, 'no_chat_model', 'The account lists no chat model')
    const ctx = this.sessionCtx
    if (!ctx) throw new RelayError(503, 'not_ready', 'The session API is not up yet')
    const slot = this.defaultModelService()?.currentSelection()
    const was = await this.sessionSelection(sessionId)
    const before: CloudOnce | undefined = was ? { provider: was.provider, model: was.model, ...(was.reasoningEffort ? { reasoningEffort: was.reasoningEffort } : {}), at: Date.now() } : undefined
    await ctx.sessionController.selectModel({ sessionId: sessionId as SessionId, provider: PROVIDER_ID, model: pick.id })
    // dsh saves a session's selection as the default in the background; the slot stays what it was
    if (slot) await this.defaultModelService()?.saveSelection(slot).catch(() => undefined)
    // With Cloud models off the session is held too (the `llm/stream` hook lets a held session through), whatever it was on
    if (before && (before.provider !== PROVIDER_ID || this.state.cloudModelsOff)) this.cloudOnce.set(sessionId, before)
    else if (this.state.cloudModelsOff) this.cloudOnce.set(sessionId, { provider: PROVIDER_ID, model: pick.id, at: Date.now() })
    else this.cloudOnce.delete(sessionId)
    return { provider: PROVIDER_ID, model: pick.id }
  }

  /** The turn after *Use nanoMuse Cloud this time* ended: the session goes back to its own model, the slot stays. */
  private async cloudOnceDone(sessionId: string): Promise<void> {
    const before = this.cloudOnce.get(sessionId)
    if (!before) return
    this.cloudOnce.delete(sessionId)
    const ctx = this.sessionCtx
    if (!ctx) return
    const slot = this.defaultModelService()?.currentSelection()
    try {
      await ctx.sessionController.selectModel({ sessionId: sessionId as SessionId, provider: before.provider, model: before.model, ...(before.reasoningEffort ? { reasoningEffort: before.reasoningEffort } : {}) })
    } catch (error: unknown) {
      this.ctx.logger.warn('nanomuse cloud: the session did not go back to %s/%s: %s', before.provider, before.model, message(error))
    }
    if (slot) await this.defaultModelService()?.saveSelection(slot).catch(() => undefined)
  }

  /** The live state, as `/events` streams it. */
  live(): LiveState {
    const account = this.state.account
    return {
      cloud: { signedIn: this.signedInCache && Boolean(account), hint: account?.hint ?? '', announcementScope: this.announcementScope() },
      profile: this.profile.current(),
      hub: this.hubState(),
      hands: { calls: [...this.calls.values()], steps: this.steps, run: this.screenRuns.current() },
      stage: this.stage,
      notices: this.notices,
      approvals: this.approvalDesk.list(),
      safetyLevel: this.safetyLevel,
      safetyUnattendedNeedsOptIn: this.isUnattended() && !this.unattendedFirstUse,
      approvalRefusals: this.currentApprovalRefusals().map(({ id, tool, reason, at }) => ({ id, tool, reason, at })),
      holds: this.holdDesk.list(),
      grants: this.state.grants ?? [],
      goneSchedules: this.goneSchedules,
      chatTasks: this.chatTasks,
      handsModel: this.handsModel(),
      update: this.state.update ?? null,
      motion: this.motion.view(),
      ownClip: this.ownClip.view(),
      ownClips: this.ownClip.moods(),
      blackScreenAt: this.blackScreenAt,
      sync: this.sync ? { rev: this.sync.view().rev, mainSession: this.sync.state.mainSession, enabled: this.sync.state.enabled } : { rev: 0, mainSession: '', enabled: true },
      ownKeys: {
        count: Object.keys(this.state.providers ?? {}).length,
        capabilities: this.capabilities(),
        chatgpt: { signedIn: Boolean(this.state.chatgpt), label: this.state.chatgpt?.label ?? '', proxy: Boolean(this.chatgpt.ready), login: this.chatgpt.login },
      },
      trajectory: { rev: this.trajectory.view().rev, sessions: [...new Set(this.trajectoryView().runs.map((r) => r.sessionId))] },
      headsUp: this.headsUp(),
      waiting: [...this.waits.values()].sort((a, b) => a.since - b.since),
      stopped: [...this.stops.entries()].map(([session, s]) => ({ session, ...s })),
    }
  }

  /** The hands' runs of a session (or all), without pictures: `GET /trajectory?session=`. */
  trajectoryView(sessionId?: string): TrajectoryView {
    const view = this.trajectory.view(sessionId)
    return { ...view, runs: view.runs.filter((run) => !this.isClearedSession(run.sessionId)) }
  }

  /** Host policy used by the pinned Harness access guard, including before sync starts. */
  isClearedSession(sessionId: string): boolean {
    if (!this.sessionStateLoaded) return true
    const seen = new Set<string>()
    let id: string | undefined = sessionId
    while (id && !seen.has(id)) {
      seen.add(id)
      if (this.sync?.isCleared(id) ?? (Object.hasOwn(this.state.sync?.cleared ?? {}, id) || this.state.sync?.toArchive?.includes(id) === true)) return true
      const header: Session['header'] | undefined = this.sessionCtx?.sessions.get(id as SessionId)?.header
      id = header?.origin === 'subagent' ? header.parentSession : undefined
    }
    return false
  }

  private async clearSyncedSessions(ids: string[]): Promise<void> {
    if (ids.length === 0) return
    // Include cold automatic descendants so a later restart or a stale child ID cannot
    // recover inherited history. User-created forks have no subagent origin and stay.
    const records = await this.sessionCtx?.sessionQuery.listSessions() ?? []
    const blocked = new Set(clearedDescendants(ids, records.map((record) => record.header)))
    let failure: unknown
    try { await this.sync?.clearDerivedSessions([...blocked]) } catch (error) { failure = error }
    for (const id of blocked) {
      // Cancel only the existing Agent. Resolving would resume a cleared session.
      this.sessionCtx?.agents.get(id as SessionId)?.cancel({ kind: 'user' })
      this.screenRuns.turnEnded(id)
      for (const [callId, call] of this.calls) if (call.sessionId === id) this.calls.delete(callId)
      this.kept?.clearSession(id)
      this.trajectory.clearSession(id)
      if (this.stage.sessionId === id) this.clearStage()
      this.sessionCtx?.emit('api-session/removed', id as SessionId)
      this.logCache.delete(id)
    }
    if (this.state.taskSessions) {
      let pruned = false
      const nextTasks: Record<string, string> = {}
      for (const [key, sid] of Object.entries(this.state.taskSessions)) {
        if (blocked.has(sid)) pruned = true
        else nextTasks[key] = sid
      }
      if (pruned) {
        this.state.taskSessions = nextTasks
        await this.writeState().catch(() => undefined)
      }
    }
    const rooms = this.ctx.get('nanomuseRooms') as { clearActivity?(ids: string[]): Promise<void> } | undefined
    await rooms?.clearActivity?.([...blocked])
    if (failure) throw failure
  }

  /** The session that holds the account's main conversation (C8), '' before one is known. */
  syncMainSession(): string {
    const id = this.sync?.state.mainSession ?? ''
    return this.isClearedSession(id) ? '' : id
  }

  publicWatchSyncAvailable(sessionId: string): boolean {
    const sync = this.sync, view = sync?.view()
    return Boolean(sessionId && sync && this.state.account && !this.changingAccount && !this.state.accountTransition &&
      sync.state.accountId === this.state.account.id && view?.enabled && view.available && !view.paused &&
      view.mainSession === sessionId && sync.owns(sessionId))
  }

  async publicWatchSyncActive(sessionId: string): Promise<boolean> {
    const sync = this.sync
    return Boolean(sync && this.publicWatchSyncAvailable(sessionId) && await sync.active().catch(() => false) &&
      this.sync === sync && this.publicWatchSyncAvailable(sessionId))
  }

  publicWatchReady(sessionId: string): void {
    if (this.publicWatchSyncAvailable(sessionId)) this.sync?.publicLineReady(sessionId)
  }

  /** How many turns from the account's other devices a session here shows (C8). */
  syncRemoteLines(sessionId: string): number {
    return this.kept?.linesOf(sessionId).length ?? 0
  }

  /** A later message from another device may have cancelled or moved a local commitment. */
  hasRemoteReplySince(sessionId: string, at: number): boolean {
    return this.kept?.linesOf(sessionId).some(line => line.role === 'user' && (line.keptAt ?? line.at) >= at) ?? false
  }

  /** The main chat named by the host (the first conversation): the session it ends up in. */
  async setSyncMain(sessionId: string): Promise<string> {
    return this.sync ? this.sync.setMain(sessionId) : sessionId
  }

  /** Step one: a code to the phone or the mailbox. */
  async requestCode(identifier: string): Promise<void> {
    await this.serialize(() => this.relay.requestCode(identifier.trim()))
  }

  /** Step two: the code for the key; wires the provider and remembers the account. A friend's invite code counts for a new account. */
  verify(identifier: string, code: string, invite = ''): Promise<CloudStatus> {
    return this.serialize(async () => this.adopt(await this.relay.verify(identifier.trim(), code, this.deviceName(), undefined, invite, this.state.deviceId)))
  }

  /** The account page's calls that only pass through: nothing of them is kept here. */
  private async withToken<T>(work: (token: string) => Promise<T>): Promise<T> {
    const token = await this.token()
    if (!token || !this.state.account) throw new RelayError(401, 'signed_out', 'Sign in first')
    return work(token)
  }

  /** Every key of the account retired (this one too), or the account deleted: the local side forgets as on a sign-out. */
  private endAll(how: 'sign-out-all' | 'delete'): Promise<CloudStatus> {
    return this.serialize(async () => {
      const token = await this.token()
      if (token) {
        if (how === 'delete') await this.relay.deleteAccount(token)
        else await this.relay.signOutAll(token)
      }
      await this.forget()
      return this.status()
    })
  }

  /** The other way in: the account's password instead of a code. */
  login(identifier: string, password: string): Promise<CloudStatus> {
    return this.serialize(async () => this.adopt(await this.relay.login(identifier.trim(), password, this.deviceName(), undefined, this.state.deviceId)))
  }

  /** Invalidate work before changing credentials, including a sync service injected mid-transition. */
  private async beginAccountChange(): Promise<void> {
    this.accountEpoch += 1
    this.docsSync.invalidate()
    this.providerSync.invalidate()
    this.changingAccount = true
    this.state.accountTransition = true
    this.sync?.signedOut()
    this.sync?.stop()
    this.signedInCache = false
    this.hub.stop('account credentials changing')
    // If this write fails, credentials are untouched. If a later step fails, a restart stays paused.
    await this.writeState()
  }

  private async finishAccountChange(): Promise<void> {
    delete this.state.accountTransition
    try {
      await this.writeState()
    } catch (error) {
      this.state.accountTransition = true
      // A concurrent state save may have succeeded while this one failed. Preserve the pause too.
      await this.writeState().catch(() => undefined)
      throw error
    }
    this.changingAccount = false
  }

  private async startAccountSync(sync: SyncEngine): Promise<void> {
    const accountId = this.state.account?.id
    if (!accountId || this.changingAccount || this.state.accountTransition) {
      sync.signedOut()
      sync.stop()
      return
    }
    const epoch = this.accountEpoch
    await sync.accountChanged(accountId, false)
    if (epoch !== this.accountEpoch || this.sync !== sync || this.changingAccount || this.state.accountTransition) return
    sync.start()
    this.broadcast()
  }

  private async createSyncedSession(ctx: Context, title: string, sessionId: string): Promise<string> {
    // The engine reserved this ID and persisted its owner before the host can publish the session.
    const created = await ctx.sessionController.create({ ...await homeWorkspace(ctx), sessionId: sessionId as SessionId })
    await ctx.sessionController.rename({ sessionId: created.sessionId, title }).catch(() => undefined)
    return String(created.sessionId)
  }

  private async injectSyncedContext(ctx: Context, sessionId: string, text: string, isCurrent: () => boolean): Promise<void> {
    if (!isCurrent()) return
    const resolved = await ctx.sessionController.resolveAgent(sessionId as SessionId)
    if (!isCurrent()) return
    if ('error' in resolved) throw new Error(String(resolved.error))
    // Model-facing context only; sessionLines sends only user sources back to the relay.
    resolved.agent.inject(createUserMessage({ content: [{ type: 'text', text }], source: { kind: 'nanomuse-sync', role: 'user', mid: '', device: '', deviceName: '', at: Date.now() } }))
  }

  /** A fresh key from either way in: wire the provider, remember the account, wear its look. */
  private async adopt(signIn: SignIn): Promise<CloudStatus> {
    const last = this.sync?.state.accountId || this.state.sync?.accountId || ''
    const switched = Boolean(last) && last !== signIn.account.id
    await this.beginAccountChange()
    await this.ctx.credentials.set(credentialRef(TOKEN_REF), signIn.apiKey)
    const models = await this.relay.models(signIn.apiKey)
    await this.writeProvider(models)
    await this.adoptDefaultModel(models)
    this.state = { ...this.state, account: signIn.account, models }
    await this.writeState()
    await this.profile.pull(signIn.apiKey, true).catch((error: unknown) => this.ctx.logger.warn('nanomuse: profile pull failed: %s', message(error)))
    if (switched) {
      this.docsSync.reset()
      this.providerSync.reset()
    }
    void this.docsSync.syncAll(signIn.apiKey).catch((error: unknown) => this.ctx.logger.warn('nanomuse: docs sync failed: %s', message(error)))
    void this.providerSync.syncAll(signIn.apiKey).catch((error: unknown) => this.ctx.logger.warn('nanomuse: provider sync failed: %s', message(error)))
    if (this.sync) {
      await this.sync.accountChanged(signIn.account.id, false)
    } else {
      // Sign-in can finish before the session service exists. Bind its persisted state too.
      const previous = migrate(this.state.sync)
      this.state.sync = switched ? forAccount(previous, signIn.account.id) : { ...previous, accountId: signIn.account.id }
      if (switched) {
        const kept = this.kept ?? new RemoteStore(join(dshHome(), 'nanomuse', 'sync-remote.json'), (error) => this.ctx.logger.warn('nanomuse cloud: remote turns not saved: %s', message(error)))
        kept.clear()
        await kept.flush()
        this.logCache.clear()
      }
    }
    await this.finishAccountChange()
    await this.writeHands().catch((error: unknown) => this.ctx.logger.warn('nanomuse cloud: hands model not written: %s', message(error)))
    this.lastSharedConnectors = ''
    void this.publishConnectors().catch(() => undefined)
    this.signedInCache = true
    this.ctx.logger.info('nanomuse cloud: signed in as %s (%s)', signIn.account.hint, signIn.account.channel)
    if (switched) this.notices = []
    this.hub.start()
    if (this.sync) await this.startAccountSync(this.sync)
    this.broadcast()
    return this.status()
  }

  /** The account's invite code and link; nothing without an account. */
  async invite(): Promise<Invite | undefined> {
    const token = await this.token()
    if (!token || !this.state.account) return undefined
    return this.relay.invite(token)
  }

  /**
   * Rename the agent, or give it an emoji face, for every device of the account:
   * written to the relay, worn here at once (the other devices hear the hub's
   * `profile` frame and pull). A drawn face keeps its pictures when only the
   * name moves.
   */
  writeProfile(patch: { name?: string; avatar?: 'dragon' | 'emoji'; emoji?: string; color?: string }): Promise<Profile> {
    return this.serialize(async () => {
      const token = await this.token()
      const current = this.profile.current()
      const name = (patch.name ?? current.name).trim().slice(0, 60) || current.name || 'nanoMuse'
      const avatar = patch.avatar ?? current.avatar
      const write: ProfileWrite = {
        name,
        avatar,
        emoji: avatar === 'emoji' ? (patch.emoji ?? current.emoji ?? '').slice(0, 16) || '✨' : '',
        color: avatar === 'emoji' ? (patch.color ?? current.color) || '#0064d4' : '',
        style: current.style,
        description: current.description,
      }
      if (token && this.state.account) {
        const rev = await this.relay.putProfile(token, write, this.writerId())
        await this.profile.pull(token, true).catch(() => this.profile.wearLocal({ ...current, ...write, rev }))
      } else {
        await this.profile.wearLocal({ ...current, ...write, rev: current.rev })
      }
      this.broadcast()
      return this.profile.current()
    })
  }

  // ---- the avatar studio: the pictures through the relay, the face onto the account ------

  /** The relay's image model when a relay explicitly lists one. */
  private imageModel(): string {
    const models = (this.state.models ?? []).filter((m) => m.kind === 'image' && relayMediaEnabled(this.relay.origin, m))
    const pick = models.find((m) => m.recommended) ?? models[0]
    return pick ? pick.id : ''
  }

  /** The relay's eligible image models, for the picker (recommended first). */
  private cloudImageOptions(): ModelOption[] {
    if (!this.cloudModels()) return []
    const models = (this.state.models ?? []).filter((m) => m.kind === 'image' && relayMediaEnabled(this.relay.origin, m))
    const pick = this.imageModel()
    return models.map((m) => ({ provider: PROVIDER_ID, providerLabel: 'nanoMuse Cloud', id: m.id, name: m.name || m.id, ...(m.id === pick ? { recommended: true } : {}) })).sort((a, b) => Number(Boolean(b.recommended)) - Number(Boolean(a.recommended)))
  }

  /** The image models the pictures may be drawn with: the account's, then each own row's (0.1.41). */
  imageOptions(): ModelOption[] {
    const out = this.cloudImageOptions()
    for (const [id, row] of this.ownWith('image')) {
      const entry = this.catalogue.find((p) => p.id === row.provider)
      const listed = row.models.filter((m) => m.kind === 'image')
      if (listed.length) for (const m of listed) out.push({ provider: id, providerLabel: row.label, id: m.id, name: m.name })
      else if (entry?.defaults.image) out.push({ provider: id, providerLabel: row.label, id: entry.defaults.image, name: entry.defaults.image })
    }
    return out
  }

  /**
   * Where a picture would be drawn (contract section 3): the person's choice when it still
   * exists; else the chat provider's `defaults.image` when new chats answer through an own row
   * with pictures; else a relay that lists an eligible image model; else the first own row
   * with image models. `cloud: true` asks that relay whatever the order says. The public Cloud
   * uses the current IDs from its menu. Nothing when no source has one.
   */
  async imageEndpoint(opts: { cloud?: boolean; auto?: boolean } = {}): Promise<ImageEndpoint | undefined> {
    const cloud = async (model = this.imageModel()): Promise<ImageEndpoint | undefined> => {
      const token = (opts.cloud ? this.signedInCache && this.state.account : this.cloudModels()) ? await this.token() : undefined
      if (!token || !model) return undefined
      return { shape: 'cloud', baseURL: this.relay.openaiBase, apiKey: token, model, label: 'nanoMuse Cloud', instanceId: PROVIDER_ID }
    }
    if (opts.cloud) return cloud()
    const media = this.state.media ?? {}
    const own = async (id: string, model: string): Promise<ImageEndpoint | undefined> => {
      const row = this.state.providers?.[id]
      if (!row || !model || !row.capabilities.includes('image')) return undefined
      const apiKey = row.keyRef ? await this.credential(row.keyRef) : ''
      if (!apiKey && row.keyRef) return undefined
      return { shape: imageShapeOf(row.provider, row.baseURL), baseURL: row.baseURL, apiKey, model, label: row.label, instanceId: id }
    }
    if (media.imageModel && !opts.auto) {
      if (!media.imageProvider || media.imageProvider === PROVIDER_ID) {
        if ((this.state.models ?? []).some((m) => m.kind === 'image' && m.id === media.imageModel && relayMediaEnabled(this.relay.origin, m))) {
          const ep = await cloud(media.imageModel)
          if (ep) return ep
        }
      } else if (this.imageOptions().some((o) => o.provider === media.imageProvider && o.id === media.imageModel)) {
        const ep = await own(media.imageProvider, media.imageModel)
        if (ep) return ep
      }
    }
    const chat = this.chatOwnRow()
    if (chat) {
      const ep = await own(chat.id, this.ownModelFor(chat.row, 'image'))
      if (ep) return ep
    }
    const account = await cloud()
    if (account) return account
    for (const [id, row] of this.ownWith('image')) {
      const ep = await own(id, this.ownModelFor(row, 'image'))
      if (ep) return ep
    }
    return undefined
  }

  /** Settings → Models → Making pictures: the image model and where it lives (`nanomuse` or an own row). */
  async setImageModel(id: string, provider = PROVIDER_ID): Promise<void> {
    if (id && !this.imageOptions().some((o) => o.id === id && o.provider === provider)) throw new RelayError(400, 'bad_model', 'Not an image model of the account or of an own key')
    const next: MediaState = { ...this.state.media }
    if (id) {
      next.imageModel = id
      next.imageProvider = provider
    } else {
      delete next.imageModel
      delete next.imageProvider
    }
    this.state = { ...this.state, media: next }
    await this.writeState()
    this.broadcast()
  }

  /** Settings → Models → Making clips: the video model and where it lives; '' puts the order back, `off` keeps the face still. */
  async setVideoModel(id: string, provider = PROVIDER_ID): Promise<void> {
    const next: MediaState = { ...this.state.media }
    if (id === VIDEO_OFF) {
      next.videoModel = VIDEO_OFF
      delete next.videoProvider
    } else if (id) {
      const options = await this.videoOptions()
      if (!options.some((o) => o.id === id && o.provider === provider) && !(provider !== PROVIDER_ID && this.state.providers?.[provider] && (looksLikeVideoModel(id) || KNOWN_DASHSCOPE_MODELS.includes(id)))) {
        throw new RelayError(400, 'bad_model', 'Not a video model of the account or of an own key')
      }
      next.videoModel = id
      next.videoProvider = provider
    } else {
      delete next.videoModel
      delete next.videoProvider
    }
    this.state = { ...this.state, media: next }
    await this.writeState()
    this.broadcast()
  }

  /** The video models the clips may be drawn with: the account's (recommended first), then each own Model Studio row's known ones. */
  async videoOptions(): Promise<ModelOption[]> {
    const out: ModelOption[] = []
    if (this.cloudModels()) {
      const cloud = this.cloudVideoModels()
      const pick = (cloud.find((m) => m.recommended) ?? cloud[0])?.id
      for (const m of cloud) out.push({ provider: PROVIDER_ID, providerLabel: 'nanoMuse Cloud', id: m.id, name: m.name || m.id, ...(m.id === pick ? { recommended: true } : {}) })
      out.sort((a, b) => Number(Boolean(b.recommended)) - Number(Boolean(a.recommended)))
    }
    for (const own of await this.dashScopeProviders()) {
      const known = this.state.media?.checked?.[own.host]
      const ids = known && Date.now() - known.at < VIDEO_CHECK_TTL_MS && known.models.length ? known.models : KNOWN_DASHSCOPE_MODELS
      for (const id of ids) out.push({ provider: own.id, providerLabel: own.label, id, name: id })
    }
    return out
  }

  /**
   * The source the studio would draw with, and whether the account would bill it. Throws
   * `signed_out` only when nothing at all can draw and the person is signed out, so an own
   * image provider draws without an account.
   */
  private async studioEndpoint(viaCloud = false): Promise<ImageEndpoint> {
    const ep = await this.imageEndpoint({ cloud: viaCloud })
    if (ep) return ep
    if (relayMediaEnabled(this.relay.origin) && (!this.signedInCache || !this.state.account)) {
      throw new RelayError(401, 'signed_out', 'Sign in to use this relay')
    }
    throw new RelayError(409, 'no_image_model', 'Nothing configured has an image model to draw with')
  }

  /**
   * What four candidates and four poses would cost today — and the four clips, when the account
   * would draw them (C3). With an own image provider nothing is billed by the account: the
   * estimate says so (`source: provider`) and names the provider and model.
   */
  async studioEstimate(): Promise<Estimate> {
    const ep = await this.studioEndpoint()
    const video = await this.videoEndpoint()
    const clips = video && !wizshotStudio(video) && video.instanceId === PROVIDER_ID && this.state.media?.animate !== false ? ANIMATED.length : 0
    if (ep.instanceId !== PROVIDER_ID) {
      return { cny: 0, leftCny: 0, unlimited: true, affordable: true, imageModel: ep.model, clips, videoModel: clips ? (video?.model ?? '') : '', source: 'provider', label: ep.label }
    }
    const token = await this.token()
    if (!token) throw new RelayError(401, 'signed_out', 'Sign in to draw a face')
    const estimate = await this.relay.estimate(token, STUDIO_PICTURES, clips)
    return { ...estimate, source: 'cloud', label: 'nanoMuse Cloud' }
  }

  // ---- Settings → Media: the video model and the face's clips (desk-b) -------------------

  /**
   * A face arrived (drawn here or on another device): the clips another device made of it are
   * taken from the account first (relay 0.29); what is still missing is drawn when the setting
   * and a video model allow; one line in the log when not.
   */
  private async animateNewFace(): Promise<void> {
    const face = this.faceId()
    const before = this.motion.view().faceId
    const adopted = await this.adoptAccountClips()
    if (adopted) this.ctx.logger.info('nanomuse: avatar motion: %d clip(s) of the face taken from the account', adopted)
    const started = await this.motion.faceChanged()
    if (started) this.ctx.logger.info('nanomuse: avatar motion: drawing the clips of the new face')
    else if (face && face !== before && !adopted && this.state.media?.animate !== false && !(await this.videoEndpoint())) {
      this.ctx.logger.info('nanomuse: avatar motion: no video model (the account lists none and no Model Studio key is set; OpenRouter and the like have no video) — the face keeps still')
    }
  }

  /** The clips the account lists for the worn face, downloaded for the moods this computer has none of; how many came. */
  private async adoptAccountClips(): Promise<number> {
    const face = this.faceId()
    const listed = this.profile.accountClips()
    const token = face && listed ? await this.token() : undefined
    if (!face || !listed || !token) return 0
    const fetchers: Partial<Record<MotionMood, () => Promise<Uint8Array | undefined>>> = {}
    for (const mood of ANIMATED) {
      const clip = listed[mood]
      if (!clip) continue
      fetchers[mood] = async () => {
        const { data, mime } = await this.relay.getBlob(token, clip.sha256)
        if (!mime.startsWith('video/') && !clip.mime.startsWith('video/')) return undefined
        if (createHash('sha256').update(data).digest('hex') !== clip.sha256) return undefined
        return data
      }
    }
    return this.motion.adopt(face, fetchers)
  }

  /**
   * A clip drawn here goes to the account for its other devices (relay 0.29): the file by its
   * hash, then the profile's `clips` with this mood added to what the account already lists.
   * Signed out, or on a relay that keeps no files, nothing is sent; the clip stays here.
   */
  private async shareClip(mood: MotionMood, bytes: Uint8Array): Promise<void> {
    const token = await this.token()
    const face = this.faceId()
    if (!token || !this.state.account || !face || !this.state.account.contribute?.record?.on) return
    const sha256 = createHash('sha256').update(bytes).digest('hex')
    if (!(await this.relay.hasBlob(token, sha256))) await this.relay.putBlob(token, sha256, 'video/mp4', bytes)
    // the face may have moved on while the clip was drawn: then it is not this face's clip any more
    if (this.faceId() !== face) return
    const clips = { ...(this.profile.accountClips() ?? {}), [mood]: { sha256, mime: 'video/mp4', bytes: bytes.length } }
    await this.relay.putProfileClips(token, clips, this.writerId())
    this.profile.rememberClips(face, clips)
  }

  /** The id of the face worn now; empty for the dragon or an emoji. */
  private faceId(): string {
    const p = this.profile.current()
    return p.avatar === 'face' ? p.faceId : ''
  }

  /** A mood's still of the worn face, as the video model's first frame (the account's 512 px WebP). */
  private async faceStill(mood: MotionMood): Promise<{ bytes: Uint8Array; mime: string; name: string } | undefined> {
    const id = this.faceId()
    const path = id ? this.profile.stillPath(id, mood, 'webp') : undefined
    if (!path) return undefined
    try {
      const bytes = await readFile(path)
      return bytes.length ? { bytes: new Uint8Array(bytes), mime: 'image/webp', name: `${mood}.webp` } : undefined
    } catch {
      return undefined
    }
  }

  /** The relay’s video models from its menu, excluding previously retired hosted models. */
  private cloudVideoModels(): RelayModel[] {
    return (this.state.models ?? []).filter((m) => m.kind === 'video' && relayMediaEnabled(this.relay.origin, m))
  }

  /**
   * Where a clip would be drawn (contract section 3): the person's choice when it still exists
   * (an account model, or an own Model Studio row's); else the chat provider's `defaults.video`
   * when new chats answer through an own row with clips; else the account when signed in and it
   * lists a video model (the relay mirrors Model Studio's `/api/v1` paths); else the first own
   * Model Studio key among the providers the person added. Nothing when the setting says off,
   * or no key speaks DashScope (OpenRouter and the like have no video API). `cloud: true` asks
   * for the account whatever the order says.
   */
  async videoEndpoint(opts: { cloud?: boolean; auto?: boolean } = {}): Promise<VideoEndpoint | undefined> {
    const media = this.state.media ?? {}
    if (media.videoModel === VIDEO_OFF && !opts.cloud && !opts.auto) return undefined
    const token = (opts.cloud ? this.signedInCache && this.state.account : this.cloudModels()) ? await this.token() : undefined
    const cloudModels = this.cloudVideoModels()
    const cloud = (wanted?: string): VideoEndpoint | undefined => {
      if (!token || !cloudModels.length) return undefined
      const model = wanted && cloudModels.some((m) => m.id === wanted) ? wanted : (cloudModels.find((m) => m.recommended) ?? cloudModels[0])?.id
      return model ? { host: this.relay.origin, apiKey: token, model, label: 'nanoMuse Cloud', instanceId: PROVIDER_ID } : undefined
    }
    if (opts.cloud) return cloud(media.videoProvider === PROVIDER_ID ? media.videoModel : undefined)
    const rows = await this.dashScopeProviders()
    const own = (row: (typeof rows)[number], wanted?: string): VideoEndpoint => {
      const known = media.checked?.[row.host]
      const models = known && Date.now() - known.at < VIDEO_CHECK_TTL_MS ? known.models : []
      let model = wanted && (!models.length || models.includes(wanted)) ? wanted : ''
      if (!model) {
        const ours = this.state.providers?.[row.id]
        model = models[0] || (ours ? this.ownModelFor(ours, 'video') : '') || (speaksDashScope(row.host) ? DEFAULT_VIDEO_MODEL : '')
      }
      return { host: row.host, apiKey: row.apiKey, model, label: row.label, instanceId: row.id }
    }
    if (media.videoModel && media.videoModel !== VIDEO_OFF && !opts.auto) {
      if (media.videoProvider === PROVIDER_ID) {
        const ep = cloud(media.videoModel)
        if (ep) return ep
      } else if (media.videoProvider) {
        const row = rows.find((r) => r.id === media.videoProvider)
        if (row) return own(row, media.videoModel)
      } else {
        // 0.1.40 and before: a model without a source, whichever lists it
        const ep = cloud(media.videoModel)
        if (ep && ep.model === media.videoModel) return ep
        if (rows[0] && !cloudModels.some((m) => m.id === media.videoModel)) return own(rows[0], media.videoModel)
        if (ep) return ep
      }
    }
    const chat = this.chatOwnRow()
    if (chat) {
      const row = rows.find((r) => r.id === chat.id)
      if (row) return own(row, this.ownModelFor(chat.row, 'video'))
    }
    const account = cloud()
    if (account) return account
    return rows[0] ? own(rows[0]) : undefined
  }

  /** The provider rows the person added that point at Model Studio, with their keys (the order the settings list them). */
  private async dashScopeProviders(): Promise<Array<{ id: string; host: string; apiKey: string; label: string }>> {
    let rows: Record<string, unknown> = {}
    try {
      const row = this.ctx.settings.describe().find((d) => d.ns === LLM_ROW)
      const value = row?.value as { providers?: Record<string, unknown> } | undefined
      rows = value?.providers ?? {}
    } catch {
      return []
    }
    const out: Array<{ id: string; host: string; apiKey: string; label: string }> = []
    for (const [id, raw] of Object.entries(rows)) {
      if (id === PROVIDER_ID || !raw || typeof raw !== 'object') continue
      const p = raw as { displayName?: unknown; baseURL?: unknown; apiKeyEnv?: unknown; apiKey?: unknown }
      const baseURL = typeof p.baseURL === 'string' ? p.baseURL : ''
      // a Model Studio host, or one of our rows the catalogue gives clips to (the same API behind another address)
      if (!baseURL || !(speaksDashScope(baseURL) || this.state.providers?.[id]?.capabilities.includes('video'))) continue
      let apiKey = ''
      if (typeof p.apiKeyEnv === 'string' && p.apiKeyEnv) {
        try {
          apiKey = (await this.ctx.credentials.resolve(credentialRef(p.apiKeyEnv)))?.value ?? ''
        } catch {
          apiKey = ''
        }
      }
      if (!apiKey && typeof p.apiKey === 'string') apiKey = p.apiKey
      if (!apiKey) continue
      out.push({ id, host: hostOf(baseURL), apiKey, label: typeof p.displayName === 'string' && p.displayName ? p.displayName : id })
    }
    return out
  }

  /** The first provider row the person added that points at Model Studio, with its key. */
  private async dashScopeProvider(): Promise<{ id: string; host: string; apiKey: string; label: string } | undefined> {
    return (await this.dashScopeProviders())[0]
  }

  /** The Media page: models, the switch, the clips. */
  async media(): Promise<MediaView> {
    const media = this.state.media ?? {}
    const off = media.videoModel === VIDEO_OFF
    const signedIn = this.cloudModels()
    const view: MediaView = {
      imageModel: signedIn ? this.imageModel() : '',
      image: { source: 'none', label: '', model: '', reason: 'no_image' },
      video: { source: 'none', label: '', model: '', models: [], off, reason: '' },
      animate: media.animate !== false,
      motion: this.motion.view(),
    }
    // Pictures: the image slot's resolution (Settings → Models); nothing configured has one → `no_image`,
    // and the page says so rather than asking the cloud.
    const image = await this.imageEndpoint()
    if (image) view.image = { source: image.instanceId === PROVIDER_ID ? 'cloud' : 'provider', label: image.label, model: image.model, reason: '' }
    const video = off ? undefined : await this.videoEndpoint()
    const source = video ?? (signedIn ? await this.videoEndpoint({ cloud: true }) : undefined) ?? (await this.dashScopeProvider().then((own) => (own ? { instanceId: own.id, label: own.label, host: own.host } : undefined)))
    if (source) {
      const cloud = source.instanceId === PROVIDER_ID
      const known = cloud ? undefined : media.checked?.[source.host]
      const ids = cloud ? this.cloudVideoModels().map((m) => ({ id: m.id, name: m.name || m.id })) : (known && Date.now() - known.at < VIDEO_CHECK_TTL_MS ? known.models : KNOWN_DASHSCOPE_MODELS).map((id) => ({ id, name: id }))
      view.video = { source: cloud ? 'cloud' : 'provider', label: source.label, model: video?.model ?? '', models: ids, off, reason: cloud || known ? '' : 'unchecked' }
      const studio = video && wizshotStudio(video)
      if (studio) view.video.studioUrl = studio
      return view
    }
    // nothing configured has video models (C11): one sentence, not a call to the cloud
    view.video.reason = this.capabilities().includes('video') ? (signedIn ? 'no_cloud_video' : 'no_provider') : 'no_video'
    return view
  }

  /** Settings → Media: the video model (`off` for none) and the animate switch. */
  async setMedia(patch: { videoModel?: string; videoProvider?: string; animate?: boolean }): Promise<MediaView> {
    if (patch.videoModel !== undefined) {
      const id = patch.videoModel.trim()
      let provider = patch.videoProvider
      if (!provider && id && id !== VIDEO_OFF) {
        // the Media page of 0.1.40 sends the id alone: the source that lists it
        provider = this.cloudVideoModels().some((m) => m.id === id) ? PROVIDER_ID : ((await this.dashScopeProvider())?.id ?? PROVIDER_ID)
      }
      await this.setVideoModel(id, provider)
    }
    if (patch.animate !== undefined) {
      const next: MediaState = { ...this.state.media }
      if (patch.animate) delete next.animate
      else next.animate = false
      this.state = { ...this.state, media: next }
      await this.writeState()
      this.broadcast()
    }
    return this.media()
  }

  /** Which of the known Model Studio video models the own key reaches (one empty task each; nothing is billed). */
  async checkVideoModels(): Promise<string[]> {
    const own = await this.dashScopeProvider()
    if (!own) throw new RelayError(409, 'no_provider', 'No Model Studio key among the providers')
    const found: string[] = []
    for (const id of KNOWN_DASHSCOPE_MODELS) {
      if ((await probeVideoModel(own.host, own.apiKey, id)) === true) found.push(id)
    }
    const checked = { ...this.state.media?.checked, [own.host]: { models: found, at: Date.now() } }
    this.state = { ...this.state, media: { ...this.state.media, checked } }
    await this.writeState()
    this.broadcast()
    return found
  }

  /** Settings → Computer use: a test screenshot or a small mouse move through a fresh `nanomuse mcp`. */
  async handsCheck(kind: 'screenshot' | 'move'): Promise<ScreenshotCheck | MoveCheck> {
    const runtime = await runtimeInfo()
    if (!runtime.ok) {
      const error = runtime.problem === 'not-found' ? 'No nanomuse runtime: NANOMUSE_PY is not set and `nanomuse` is not on PATH' : `NANOMUSE_PY points at ${runtime.path}, which ${runtime.problem === 'missing' ? 'does not exist' : 'is not executable'}`
      return kind === 'screenshot' ? { ok: false, black: false, error } : { ok: false, accessibility: false, error }
    }
    const options = { command: runtime.path, args: ['mcp'], env: { NANOMUSE_MCP_CONFIRM: process.env.NANOMUSE_MCP_CONFIRM ?? '' }, timeoutMs: 45_000 }
    const result = kind === 'screenshot' ? await checkScreenshot(options) : await checkMove(options)
    if (kind === 'screenshot') {
      const shot = result as ScreenshotCheck
      if (shot.black) this.sawBlackScreen()
      else if (shot.ok && this.blackScreenAt) {
        this.blackScreenAt = 0
        this.broadcast()
      }
    }
    return result
  }

  /** Which binary the hands run, how its last mount went, and on Linux the display session they would work on (Settings → Computer use). */
  async runtime(): Promise<RuntimeInfo & { mount: HandsMount }> {
    const info = await runtimeInfo()
    const display = displayInfo()
    return { ...info, ...(display ? { display } : {}), mount: this.handsStatus() }
  }

  private sawBlackScreen(): void {
    this.blackScreenAt = Date.now()
    this.broadcast()
  }

  /**
   * One candidate, drawn from the words; PNG bytes as the model gave them. The image slot's
   * source draws it: the account through the relay, an own row through its own API
   * (`images.ts`). `viaCloud` is *Use nanoMuse Cloud this time*: the account for this one
   * picture, the slot untouched.
   */
  async studioDraw(prompt: string, viaCloud = false): Promise<Buffer> {
    const ep = await this.studioEndpoint(viaCloud)
    if (ep.instanceId === PROVIDER_ID) return this.relay.generateImage(ep.apiKey, ep.model, prompt)
    return ownGenerateImage(ep, prompt)
  }

  /** One pose of the chosen candidate, by the same source as the candidate. */
  async studioPose(image: Buffer, prompt: string, viaCloud = false): Promise<Buffer> {
    const ep = await this.studioEndpoint(viaCloud)
    if (ep.instanceId === PROVIDER_ID) return this.relay.editImage(ep.apiKey, ep.model, image, prompt)
    return ownEditImage(ep, image, prompt)
  }

  /**
   * Wear a face drawn here: the stills go to the account (`PUT /v1/me/profile` with the
   * `face` map), then the profile is pulled so the pictures land under `faces/<id>/`
   * and every device of the account hears the hub's `profile` frame. Signed out, the face
   * is worn on this computer alone (`ProfileStore.wearDrawn`): the pictures were drawn by
   * your own provider and are already here, so a sign-in gates only the other devices.
   */
  wearFace(description: string, style: string, face: Record<string, string>): Promise<Profile> {
    return this.serialize(async () => {
      const token = await this.token()
      if (!token || !this.state.account) {
        const faceId = await this.profile.wearDrawn(face, description.slice(0, 200), style.slice(0, 20))
        if (!faceId) throw new RelayError(400, 'bad_face', 'The drawn face has no idle still')
        this.broadcast()
        return this.profile.current()
      }
      const current = this.profile.current()
      const write: ProfileWrite = {
        name: current.name || 'nanoMuse',
        avatar: 'face',
        emoji: '',
        color: current.color,
        style: style.slice(0, 20),
        description: description.slice(0, 200),
        face,
        // the clips on the account were of the old face
        clips: null,
      }
      await this.relay.putProfile(token, write, this.writerId())
      await this.profile.pull(token, true)
      this.broadcast()
      return this.profile.current()
    })
  }

  /** Pull the account and the model list again; a retired key signs out. */
  refresh(): Promise<CloudStatus> {
    return this.serialize(async () => {
      const token = await this.token()
      if (!token) return this.status()
      try {
        const [account, models] = await Promise.all([this.relay.me(token), this.relay.models(token)])
        // The row is rewritten when the menu changed — and when it is simply not there: a profile
        // made again around an account that is still signed in has the credential but no row.
        if (!sameModels(models, this.state.models ?? []) || !this.providerPresent() || !this.providerBudgetCurrent() || !this.providerDoorCurrent()) await this.writeProvider(models)
        await this.adoptDefaultModel(models)
        this.state = { ...this.state, account, models }
        this.recordOff = false
        await this.writeState()
        await this.writeHands().catch((error: unknown) => this.ctx.logger.warn('nanomuse cloud: hands model not written: %s', message(error)))
        await this.profile.pull(token).catch((error: unknown) => this.ctx.logger.warn('nanomuse: profile pull failed: %s', message(error)))
        void this.docsSync.syncAll(token).catch((error: unknown) => this.ctx.logger.warn('nanomuse: docs sync failed: %s', message(error)))
        void this.providerSync.syncAll(token).catch((error: unknown) => this.ctx.logger.warn('nanomuse: provider sync failed: %s', message(error)))
        if (!this.hub.connected) this.hub.start()
      } catch (error: unknown) {
        if (error instanceof RelayError && error.status === 401) {
          await this.forget()
          return { ...(await this.status()), error: { code: error.code, message: error.message } }
        }
        throw error
      }
      this.broadcast()
      return this.status()
    })
  }

  /** Data controls: flip the switch on the relay and keep the account row current. */
  setContribute(on: boolean): Promise<CloudStatus> {
    return this.serialize(async () => {
      const token = await this.token()
      if (!token || !this.state.account) return this.status()
      const contribute = await this.relay.setContribute(token, on)
      // a relay before 0.30 answers the flip without the record's figures: the ones read with the account stay
      const record = contribute.record ?? this.state.account.contribute?.record
      this.state = { ...this.state, account: { ...this.state.account, contribute: { ...contribute, ...(record ? { record } : {}) } } }
      await this.writeState()
      return this.status()
    })
  }

  /** Data controls: delete what the relay kept; the count goes to zero. */
  deleteSamples(): Promise<CloudStatus & { deleted: number }> {
    return this.serialize(async () => {
      const token = await this.token()
      if (!token || !this.state.account) return { ...(await this.status()), deleted: 0 }
      const deleted = await this.relay.deleteSamples(token)
      const previous = this.state.account.contribute
      if (previous) {
        // the record went with the training turns: its figures read zero until the account is read again
        const record = previous.record ? { ...previous.record, turns: 0, own: 0, files: 0, mediaBytes: 0 } : undefined
        this.state = { ...this.state, account: { ...this.state.account, contribute: { ...previous, samples: 0, ...(record ? { record } : {}) } } }
        await this.writeState()
      }
      return { ...(await this.status()), deleted }
    })
  }

  /** Retire this device's key and take the provider out of the picker. */
  signOut(): Promise<CloudStatus> {
    return this.serialize(async () => {
      const token = await this.token()
      if (token) {
        try {
          await this.relay.signOut(token)
        } catch (error: unknown) {
          this.ctx.logger.warn('nanomuse cloud: the relay did not take the sign-out: %s', message(error))
        }
      }
      await this.forget()
      return this.status()
    })
  }

  /** Hub frames missed while asleep are not replayed. Only read on welcome,
   *  so a stale desktop snapshot cannot replace a change made on the phone. */
  private async catchUpAccount(): Promise<void> {
    if (!this.hub.connected || !this.state.account) return
    const epoch = this.accountEpoch
    const token = await this.token()
    if (!token || epoch !== this.accountEpoch || !this.hub.connected) return
    await Promise.all([
      this.pullProfile().catch((error: unknown) => this.ctx.logger.warn('nanomuse: profile pull failed: %s', message(error))),
      this.docsSync.pull(false, token).catch((error: unknown) => this.ctx.logger.warn('nanomuse: docs sync pull failed: %s', message(error))),
      // Disabling providers deletes all rows. A re-enabled account can reuse the same revision.
      this.providerSync.pull(true, token).catch((error: unknown) => this.ctx.logger.warn('nanomuse: provider sync pull failed: %s', message(error))),
    ])
  }

  /** Serialize the profile write with sign-out, account replacement and local edits. */
  pullProfile(force = false): Promise<Profile> {
    const epoch = this.accountEpoch
    return this.serialize(async () => {
      if (epoch !== this.accountEpoch || !this.state.account) return this.profile.current()
      const token = await this.token()
      if (token && epoch === this.accountEpoch) await this.profile.pull(token, force)
      return this.profile.current()
    })
  }

  /** Rename this computer on the account's list (kept locally too, for the next hello). */
  async renameDevice(name: string): Promise<void> {
    const clean = name.trim().slice(0, 60)
    if (!clean) return
    this.state = { ...this.state, deviceName: clean }
    await this.writeState()
    this.hub.rename(clean)
    this.broadcast()
  }

  /** Whether every device of the account may run things here without asking; off (the default) means each one asks. */
  get remoteControl(): boolean {
    return this.state.remoteControl === true
  }

  get safetyLevel(): SafetyLevel {
    return this.state.safetyLevel ?? 'balanced'
  }

  private isUnattended(): boolean {
    return this.safetyLevel === 'unattended'
  }

  private get unattendedFirstUse(): boolean {
    return this.state.unattendedPolicyRevision === UNATTENDED_POLICY_REVISION
  }

  private async questionForLevel<T>(next: () => Promise<T>): Promise<T> {
    if (this.isUnattended()) throw new Error(UNATTENDED_QUESTION)
    return next()
  }

  private canInterrupt(exec: ToolDispatchExecution): boolean {
    return !!exec.agent && !exec.signal.aborted && exec.parent === undefined && this.localUserTurn(String(exec.agent.session.id))
  }

  private allowsUnattendedFirstUse(sessionId: string): boolean {
    return this.isUnattended() && this.unattendedFirstUse && this.localUserTurn(sessionId)
  }

  private localUserTurn(sessionId: string): boolean {
    return this.provenance.directUserTurn(sessionId)
      && !this.changingAccount && !this.state.accountTransition && !this.gateClosed && !this.isClearedSession(sessionId)
      && this.sessionCtx?.sessions.get(sessionId as SessionId)?.header.origin !== 'subagent'
  }

  async setSafetyLevel(level: SafetyLevel): Promise<void> {
    await this.serialize(async () => {
      if (this.safetyLevel === level && (level !== 'unattended' || this.unattendedFirstUse)) return
      const previous = this.state.safetyLevel
      const previousRevision = this.state.unattendedPolicyRevision
      this.state.safetyLevel = level
      if (level === 'unattended') this.state.unattendedPolicyRevision = UNATTENDED_POLICY_REVISION
      try {
        await this.writeState()
      } catch (error) {
        if (previous === undefined) delete this.state.safetyLevel
        else this.state.safetyLevel = previous
        if (previousRevision === undefined) delete this.state.unattendedPolicyRevision
        else this.state.unattendedPolicyRevision = previousRevision
        throw error
      }
      if (level === 'unattended' || previous === 'unattended') {
        for (const row of this.approvalDesk.list()) this.approvalDesk.decide(row.id, false)
      }
      if (level === 'unattended') {
        this.stops.clear()
        for (const ask of this.asks.list) this.asks.answer(ask.id, 'deny')
        this.tasks?.rejectPendingApprovals()
      }
      this.broadcast()
    })
  }

  /** Flip remote control. */
  async setRemoteControl(on: boolean): Promise<void> {
    if (this.remoteControl === on) return
    this.state = { ...this.state, remoteControl: on }
    await this.writeState()
    this.ctx.logger.info('nanomuse: remote control %s', on ? 'on (no questions)' : 'off (each device asks)')
    this.broadcast()
  }

  /** The devices allowed without asking. */
  get trusted(): TrustedDevice[] {
    return Object.entries(this.state.trusted ?? {}).map(([id, v]) => ({ id, name: v.name, at: v.at })).sort((a, b) => a.at - b.at)
  }

  /** Allow, or stop allowing, one device without asking. */
  async setTrusted(id: string, name: string, on: boolean): Promise<void> {
    const trusted = { ...this.state.trusted }
    if (on) trusted[id] = { name: name || trusted[id]?.name || id, at: Date.now() }
    else if (id in trusted) delete trusted[id]
    else return
    this.state = { ...this.state, trusted }
    await this.writeState()
    this.ctx.logger.info('nanomuse: %s %s without asking', name || id, on ? 'allowed' : 'no longer allowed')
    this.broadcast()
  }

  /**
   * Whether `from` may do `action` here now. Remote control on, or a device allowed without asking: yes.
   * Otherwise a card on this screen asks the person; *always* remembers the device. No answer in time, or
   * a no, and the asker hears `not_allowed`.
   */
  private async permit(from: Caller, action: string, text: string): Promise<void> {
    if (this.remoteControl || this.state.trusted?.[from.id]) return
    if (this.isUnattended()) throw new HubError('not_allowed', UNATTENDED_APPROVAL)
    this.ctx.logger.info('nanomuse: %s asks to %s here%s', from.name || 'a device', action, text ? `: ${text}` : '')
    const answer = await this.asks.ask(from, action, text)
    if (answer === 'always') await this.setTrusted(from.id, from.name, true)
    if (answer === 'once' || answer === 'always') return
    throw new HubError(
      'not_allowed',
      answer === 'timeout' ? `nobody at ${this.deviceName()} answered in time` : `the person at ${this.deviceName()} did not allow it`,
    )
  }

  /** The current account key, for a plugin that speaks to the relay itself. */
  token(): Promise<string | undefined> {
    const epoch = this.accountEpoch
    if (this.changingAccount || this.state.accountTransition) return Promise.resolve(undefined)
    return this.ctx.credentials.resolve(credentialRef(TOKEN_REF)).then((r) =>
      epoch === this.accountEpoch && !this.changingAccount && !this.state.accountTransition ? r?.value : undefined)
  }

  /** The persisted relay catalogue, reused by the adapter's default-capacity layer. */
  capacityModels(): readonly RelayModel[] { return this.state.models ?? EMPTY_RELAY_MODELS }

  /** Runtime defaults only: the editable settings remain the person's original values. */
  providerDefaults<T extends CapacityProviders>(providers: T): T {
    const models = this.capacityModels()
    const cached = this.capacityCache
    if (cached?.providers === providers && cached.models === models) return cached.result as T
    const result = inheritCloudCapacity(providers, models)
    this.capacityCache = { providers, models, result }
    return result
  }

  // -- the provider row -----------------------------------------------------------

  /**
   * The `nanomuse` provider as the Models page would have written it — with the image budget
   * of a request that goes through the relay: the relay refuses a body past its cap (413
   * `too_large`), and a computer-use turn accumulates screenshots, so the base64 images of one
   * request are held to `IMAGE_BUDGET` (the oldest offloaded, as `dsh-llm-pi-ai` does past the
   * budget) and each is scaled to the pixel budget before it is encoded.
   */
  providerRow(models: RelayModel[]): Record<string, unknown> {
    const section = this.ctx.settings.describe().find((row) => row.ns === LLM_ROW)
    const providers = (section?.value as { providers?: Record<string, Record<string, unknown>> } | undefined)?.providers
    const previous = providers?.[PROVIDER_ID] ?? {}
    const base = providerRowFor(this.relayDoor.openaiBase || this.relay.openaiBase, models, this.state.deviceId ?? '')
    const oldModels = Array.isArray(previous.models) ? previous.models as Record<string, unknown>[] : []
    return { ...previous, ...base, models: (base.models as Record<string, unknown>[]).map((model) => ({
      ...oldModels.find((old) => old.id === model.id), ...model,
    })) }
  }

  /**
   * The row written at an earlier start points at that start's door; usually today's door is
   * on the same port, and nothing is written. When it is not — the port was taken, or the row
   * is 1.0.7's and names the relay itself — the row is pointed at today's door (or at the relay
   * when no door opened), and the models and the rest of the row stay as they were. Nothing to
   * do when there is no row yet. Not to be awaited from `Service.init`: the write waits for the
   * loader, and the loader waits for init (#701).
   */
  private async repointProvider(): Promise<void> {
    const base = this.relayDoor.openaiBase || this.relay.openaiBase
    const row = this.ctx.settings.describe().find((d) => d.ns === LLM_ROW)
    const providers = (row?.value as { providers?: Record<string, unknown> } | undefined)?.providers ?? {}
    const ours = providers[PROVIDER_ID]
    if (!ours || typeof ours !== 'object') return
    const cur = ours as { baseURL?: unknown; retryPolicy?: unknown }
    const hasCloudRetry =
      Boolean(cur.retryPolicy) &&
      typeof cur.retryPolicy === 'object' &&
      Array.isArray((cur.retryPolicy as { retryableCodes?: unknown }).retryableCodes) &&
      ((cur.retryPolicy as { retryableCodes: unknown[] }).retryableCodes).includes('nanomuse/busy')
    if (cur.baseURL === base && hasCloudRetry) return
    await this.ctx.settings.update(LLM_ROW, {
      providers: {
        [PROVIDER_ID]: {
          ...(ours as Record<string, unknown>),
          baseURL: base,
          retryPolicy: {
            ...CLOUD_RETRY_POLICY,
            retryableCodes: [...CLOUD_RETRY_POLICY.retryableCodes],
            backoff: { ...CLOUD_RETRY_POLICY.backoff },
          },
        },
      },
    })
  }

  /** Whether the row written earlier reaches the relay through today's door (or, without one, directly). */
  private providerDoorCurrent(): boolean {
    const base = this.relayDoor.openaiBase || this.relay.openaiBase
    try {
      const row = this.ctx.settings.describe().find((d) => d.ns === LLM_ROW)
      const providers = (row?.value as { providers?: Record<string, unknown> } | undefined)?.providers ?? {}
      const ours = providers[PROVIDER_ID] as { baseURL?: unknown } | undefined
      return ours?.baseURL === base
    } catch {
      return true
    }
  }

  private async writeProvider(models: RelayModel[]): Promise<void> {
    await this.ctx.settings.update(LLM_ROW, { providers: { [PROVIDER_ID]: this.providerRow(models) } })
  }

  /**
   * New sessions answer through the account when nothing else would: dsh's stock default is
   * DeepSeek's own provider, which has no key on a computer that signed in here instead. A
   * choice the person made (any other provider, or a DeepSeek key) is left alone.
   */
  private async adoptDefaultModel(models: RelayModel[]): Promise<void> {
    const pick = pickChatModel(models)
    if (!pick) return
    const svc = (this.ctx as unknown as { get(name: string): unknown }).get('agentDefaultModel') as
      | { currentSelection(): { provider: string; model: string }; saveSelection(next: { provider: string; model: string }): Promise<void> }
      | undefined
    if (!svc) return
    try {
      const current = svc.currentSelection()
      if (current.provider === PROVIDER_ID) return
      if (this.state.cloudModelsOff) return // switched off under Settings › Models: a sign-in changes no slot
      if (current.provider !== 'deepseek-official' && current.provider !== 'deepseek-account') return
      if (await this.otherProviderReady()) return
      await svc.saveSelection({ provider: PROVIDER_ID, model: pick.id })
      this.ctx.logger.info('nanomuse cloud: new sessions answer through %s/%s', PROVIDER_ID, pick.id)
    } catch (error: unknown) {
      this.ctx.logger.warn('nanomuse cloud: could not make the account model the default: %s', message(error))
    }
  }

  private async forget(): Promise<void> {
    await this.beginAccountChange()
    await this.ctx.credentials.unset(credentialRef(TOKEN_REF))
    try {
      await this.ctx.settings.mutate(LLM_ROW, [{ op: 'unset', path: ['providers', PROVIDER_ID] }])
    } catch (error: unknown) {
      // The row may never have had the provider (a sign-in that failed half-way).
      this.ctx.logger.debug('nanomuse cloud: provider row not removed: %s', message(error))
    }
    // the sync state stays (C10): it remembers which account the mapped sessions belong to, so a
    // different account signing in next is known and the last account's chats are hidden, not pushed
    // the own keys and the ChatGPT sign-in are this computer's, not the account's (C11): they stay too
    const { deviceId, deviceName, remoteControl, safetyLevel, unattendedPolicyRevision, approvalRefusals, sync, providers, chatgpt, media, handsProvider, handsModel } = this.state
    this.refusalFeedback.clear()
    this.state = {
      accountTransition: true,
      ...(deviceId ? { deviceId } : {}),
      ...(deviceName ? { deviceName } : {}),
      ...(remoteControl === true ? { remoteControl } : {}),
      ...(safetyLevel ? { safetyLevel } : {}),
      ...(unattendedPolicyRevision ? { unattendedPolicyRevision } : {}),
      ...(approvalRefusals ? { approvalRefusals } : {}),
      ...(sync ? { sync } : {}),
      ...(providers ? { providers } : {}),
      ...(chatgpt ? { chatgpt } : {}),
      ...(media ? { media } : {}),
      ...(handsProvider && handsModel ? { handsProvider, handsModel } : {}),
    }
    this.events.forget()
    this.lastSharedConnectors = ''
    // the account's route is gone from the model layer: a chat slot left on it would fail every turn with NO_ADAPTER
    await this.releaseChatRoute(PROVIDER_ID)
    await this.writeState()
    await this.writeHands().catch(() => rm(join(this.dir(), 'hands.json'), { force: true }).catch(() => undefined))
    await this.profile.reset()
    this.docsSync.reset()
    this.providerSync.reset()
    await this.finishAccountChange()
    this.broadcast()
  }

  /**
   * The model ids the model adapter's catalog route `id` serves, as its catalog lists them (no
   * network call: the adapter answers a route it describes from its own registry). Empty when
   * the harness cannot say; the catalogue's default model is then the row's one model.
   */
  private async catalogRouteModels(id: string): Promise<string[]> {
    const llm = (this.ctx as unknown as { get(name: string): unknown }).get('llm') as { discoverModels?: (ns: string, request: { provider: string }) => Promise<{ id: string }[]> } | undefined
    try {
      const found = (await llm?.discoverModels?.(LLM_ROW, { provider: id })) ?? []
      return found.map((m) => m.id).filter((m) => typeof m === 'string' && m.length > 0)
    } catch (error) {
      this.ctx.logger.warn('nanomuse: the models of the %s route are not known: %s', id, message(error))
      return []
    }
  }

  /** The providers the model layer knows right now. */
  private providers(): { id: string }[] {
    const llm = (this.ctx as unknown as { get(name: string): unknown }).get('llm') as { listProviders?: () => { id: string }[] } | undefined
    return llm?.listProviders?.() ?? []
  }

  /** Whether the `nanomuse` provider row is in the model layer (it lives in the profile's patch file). */
  private providerPresent(): boolean {
    return this.providers().some((p) => p.id === PROVIDER_ID)
  }

  /** Whether the row written earlier carries today's image budget: a budget change counts as a changed menu. */
  private providerBudgetCurrent(): boolean {
    try {
      const row = this.ctx.settings.describe().find((d) => d.ns === LLM_ROW)
      const providers = (row?.value as { providers?: Record<string, unknown> } | undefined)?.providers ?? {}
      const ours = providers[PROVIDER_ID]
      if (!ours || typeof ours !== 'object') return false
      return Object.entries(IMAGE_BUDGET).every(([key, value]) => (ours as Record<string, unknown>)[key] === value)
    } catch {
      return true
    }
  }

  /** Another model can answer without the account: a DeepSeek key, or a provider the person added. */
  private async otherProviderReady(): Promise<boolean> {
    try {
      if ((await this.ctx.credentials.resolve(credentialRef('DEEPSEEK_API_KEY')))?.value) return true
    } catch {
      // no credential store answer: assume nothing
    }
    return this.providers().some((p) => p.id !== 'deepseek-official' && p.id !== 'deepseek-account' && p.id !== PROVIDER_ID)
  }

  // -- hands and notices ----------------------------------------------------------------

  private began(callId: string, name: string, args: unknown, sessionId: string): void {
    if (this.isClearedSession(sessionId)) return
    const now = Date.now()
    if (now - this.lastCallAt > 60_000 && this.calls.size === 0) this.steps = 0
    this.lastCallAt = now
    this.steps += 1
    this.calls.set(callId, { id: callId, name, args: pickArgs(args), sessionId, since: now })
    this.trajectory.began(sessionId, callId)
    this.screenRuns.began(sessionId, name, now)
    this.armRunSweep()
    this.broadcast()
  }

  private ended(callId: string): void {
    const call = this.calls.get(callId)
    if (call && this.calls.delete(callId)) {
      this.lastCallAt = Date.now()
      this.screenRuns.ended(call.sessionId, this.lastCallAt)
      this.armRunSweep()
      this.broadcast()
    }
    // the stage empties itself a while after the hands rest
    if (this.stageTimer) clearTimeout(this.stageTimer)
    this.stageTimer = setTimeout(() => {
      this.stageTimer = undefined
      if (this.calls.size === 0 && Date.now() - this.lastCallAt >= STAGE_REST_MS - 1000) this.clearStage()
    }, STAGE_REST_MS)
    this.stageTimer.unref?.()
  }

  /**
   * The screen runs close with their turn (`turn/end`, below); this is the safety net for a
   * turn whose end never came: a run quiet for `SCREEN_RUN_IDLE_MS` with nothing in flight
   * lets go of the screen, and the glow goes down.
   */
  private armRunSweep(): void {
    if (this.runTimer) clearTimeout(this.runTimer)
    this.runTimer = undefined
    if (this.screenRuns.size === 0) return
    this.runTimer = setTimeout(() => {
      this.runTimer = undefined
      const inFlight = (sessionId: string) => [...this.calls.values()].some((c) => c.sessionId === sessionId)
      if (this.screenRuns.sweep(Date.now(), inFlight)) this.broadcast()
      this.armRunSweep()
    }, SCREEN_RUN_IDLE_MS + 50)
    this.runTimer.unref?.()
  }

  // -- the Live stage -------------------------------------------------------------------

  /** A frame of a screen the agent is working on; `meta.device` names another device, else it is this computer's. */
  stageFrame(bytes: Buffer, mime: string, meta: { device?: string; width?: number; height?: number; title?: string; mode?: 'screen' | 'window'; sessionId: string; callId?: string }): void {
    if (this.isClearedSession(meta.sessionId) || bytes.length === 0 || bytes.length > 12 * 1024 * 1024) return
    const seq = this.trajectory.frame(bytes, mime, meta)
    const sameScreen = this.stage.source === (meta.device ? 'device' : 'computer') && this.stage.device === (meta.device ?? '')
    this.stage = {
      seq,
      at: Date.now(),
      source: meta.device ? 'device' : 'computer',
      device: meta.device ?? '',
      width: meta.width ?? 0,
      height: meta.height ?? 0,
      title: (meta.title ?? '').slice(0, 120),
      mode: meta.mode ?? 'screen',
      // an action aimed at another screen does not belong on this frame
      action: sameScreen ? this.stage.action : null,
      sessionId: meta.sessionId,
    }
    this.broadcast()
  }

  /** What the hands are about to do on this computer's screen: the stage's marker, and a step of the trajectory. */
  private acted(action: StageAction, sessionId: string, callId: string): void {
    if (this.isClearedSession(sessionId)) return
    this.stage = { ...this.stage, action, sessionId: sessionId || this.stage.sessionId }
    this.trajectory.acted(sessionId, callId, action)
    this.broadcast()
  }

  /** Unattended mode reserves hand-over for a missing login or verification code in a direct local chat. */
  private async handleScreenHandOver(sessionId: string, exec: ToolDispatchExecution, reason: string): Promise<ToolExecutionResult> {
    if (this.isUnattended() && !this.canInterrupt(exec)) {
      return unattendedRefusal('This background or remote run cannot hand over the screen while unattended. Report what the user needs to sign in to or complete on the screen.')
    }
    if (this.isUnattended()) {
      const args = exec.arguments as { reason?: unknown } | undefined
      if (!isLoginHandOver(args?.reason)) return unattendedRefusal(UNATTENDED_QUESTION)
      // Do not display arbitrary model-written instructions, credentials or codes on the card.
      reason = /[\u3400-\u9fff]/u.test(args.reason)
        ? '请在目标窗口登录或输入验证码，完成后交回操作。'
        : 'Please sign in or enter the verification code in the target window, then hand it back.'
    }
    this.began(exec.callId, exec.name, exec.arguments, sessionId)
    this.acted({ kind: 'hold', label: reason, text: reason, x: -1, y: -1, x2: -1, y2: -1, dy: 0, at: Date.now() }, sessionId, exec.callId)
    const startedAt = Date.now()
    try {
      const hold = this.holdDesk.begin(sessionId, 'computer', 'agent', reason)
      const how = await this.holdDesk.wait(sessionId, exec.signal)
      if (how !== 'done') this.holdDesk.done(hold.id)
      this.noteHandsStep(sessionId, 'hand_over', how === 'done' ? 'handed_over' : 'stopped', Date.now() - startedAt)
      if (how !== 'done' || exec.signal.aborted) return declined('screen hand-over', how === 'timeout' ? 'timed out' : 'cancelled')
      // The MCP adapter validates the native value and renders from its content.
      // A bare string fails validation after the person presses Done.
      const content = [{ type: 'text' as const, text: 'The person finished and handed the screen back. Inspect the screen again before acting.' }]
      return { isError: false, value: { content }, content }
    } finally {
      this.ended(exec.callId)
    }
  }

  /** Pass the local no-prompt mode to a runtime that can check the input's destination. */
  private async dispatchScreenStep(ctx: Context, exec: ToolDispatchExecution, next: () => Promise<ToolExecutionResult>): Promise<ToolExecutionResult> {
    if (!this.isUnattended() || !unattendedScreenInput(exec.arguments)) return next()
    const sessionId = String(exec.agent?.session.id ?? '')
    const callId = String(exec.callId)
    const block = (reason: string) => {
      this.approvalSettled(sessionId, exec.name, callId, 'rejected', 'policy', 0)
      return unattendedRefusal(reason)
    }
    if (!exec.agent || !this.allowsUnattendedFirstUse(sessionId) || exec.parent !== undefined || exec.signal.aborted) {
      return block(UNATTENDED_APPROVAL)
    }
    const remembered = this.matchingRefusal({ agent: exec.agent, toolName: exec.name, callId: exec.callId })
    if (remembered) {
      this.refusalFeedback.set(`${sessionId}\n${callId}`, { reason: remembered.reason, previous: true })
      return block(UNATTENDED_APPROVAL)
    }
    const secret = process.env.NANOMUSE_MCP_CONFIRM?.trim()
    const schema = ctx.get('tools')?.get(exec.name, exec.agent)?.parameters as Record<string, unknown> | undefined
    const args = exec.arguments
    if (!secret || schema?.[UNATTENDED_HANDS_CAPABILITY] !== 1 || !args || typeof args !== 'object' || Array.isArray(args)) {
      return block('Unattended screen input needs a nanoMuse runtime that can verify the target. Screen inspection is still available.')
    }
    const result = await this.dispatchWithTicket(exec, confirmTicket(secret, args as Record<string, unknown>, UNATTENDED_HANDS_PREFIX), next)
    // Older bridges may invite the model to obtain confirmation. Do not turn that
    // into a card, a second dispatch or a suggestion to change the safety level.
    return result.isError && refusalOf(result) ? block(UNATTENDED_APPROVAL) : result
  }

  /**
   * A step the runtime's hands refused without the person's word (Enter, a submit, a click
   * on "pay", …): ask them on the permission card, and if they agree, run the same call
   * again carrying the confirmation ticket the `nanomuse mcp` server checks — an HMAC of
   * the arguments under the secret the desktop shell gave both of us (NANOMUSE_MCP_CONFIRM).
   * Without the secret (a hand-made dsh profile) the server takes `confirmed: true`, so
   * that is what the re-dispatch carries; either way the model never confirms on its own.
   *
   * The second run goes through the *same* execution (`exec` with the ticket added to its
   * arguments, then `next()` once more) rather than a nested `tools.execute`: the registry
   * re-renders a wrapper-authored result from its value through the tool's text projection,
   * and the MCP bridge keeps the admitted screenshot of a result keyed by the execution it
   * ran for — a nested call's picture never reached the model (0.1.37: "Image didn't come
   * through" after every approved step). The arguments the model wrote are put back after.
   */
  private async confirmStep(ctx: Context, exec: ToolDispatchExecution, refused: string, next: () => Promise<ToolExecutionResult>): Promise<ToolExecutionResult> {
    if (this.isUnattended()) return unattendedRefusal(UNATTENDED_APPROVAL)
    const approval = ctx.get('approval')
    if (!approval || !exec.agent) return declined(refused, 'approval is not available here')
    const step = refused.replace(/\.\s+(The person has to agree|Ask the person)[\s\S]*$/, '').trim()
    const outcome = await approval.request({
      agent: exec.agent,
      toolName: exec.name,
      callId: exec.callId,
      reason: step,
      displayReason: { en: `On this computer's screen: ${step}`, zh: `在这台电脑的屏幕上：${step}` },
      signal: exec.signal,
    })
    if (this.isUnattended()) return unattendedRefusal(UNATTENDED_APPROVAL)
    if (outcome !== 'allowed-once') return declined(step, outcome)
    const args = exec.arguments && typeof exec.arguments === 'object' && !Array.isArray(exec.arguments) ? (exec.arguments as Record<string, unknown>) : {}
    const secret = process.env.NANOMUSE_MCP_CONFIRM?.trim()
    return this.dispatchWithTicket(exec, secret ? confirmTicket(secret, args) : true, next)
  }

  private async dispatchWithTicket(exec: ToolDispatchExecution, confirmed: string | true, next: () => Promise<ToolExecutionResult>): Promise<ToolExecutionResult> {
    const args = exec.arguments && typeof exec.arguments === 'object' && !Array.isArray(exec.arguments) ? exec.arguments as Record<string, unknown> : {}
    const mutable = exec as { arguments: unknown }
    const written = mutable.arguments
    mutable.arguments = Object.freeze({ ...args, confirmed })
    try {
      return await next()
    } finally {
      mutable.arguments = written
    }
  }

  /** The screenshot and the words that came back from `computer_screen` / `computer_act` (an MCP result). */
  private frameFromMcp(value: unknown, sessionId: string, callId: string): void {
    const content = (value as { content?: unknown[] } | undefined)?.content
    if (!Array.isArray(content)) return
    let image: { data: string; mime: string } | undefined
    let text = ''
    for (const block of content) {
      if (!block || typeof block !== 'object') continue
      const b = block as { type?: unknown; data?: unknown; mimeType?: unknown; text?: unknown }
      if (b.type === 'image' && typeof b.data === 'string' && !image) image = { data: b.data, mime: typeof b.mimeType === 'string' ? b.mimeType : 'image/png' }
      else if (b.type === 'text' && typeof b.text === 'string') text += (text ? '\n' : '') + b.text
    }
    if (!image?.data) return
    this.blackScreenAt = 0
    const head = screenHead(text)
    this.stageFrame(Buffer.from(image.data, 'base64'), image.mime, { ...head, sessionId, callId })
  }

  /** The agent has stopped using that screen for a while: the stage can go (the trajectory stays, for looking back). */
  private clearStage(): void {
    if (this.stage.seq === 0) return
    this.stage = NO_STAGE
    this.broadcast()
  }

  private notice(kind: Notice['kind'], from: string, title: string, text: string, action?: string): void {
    this.noticeSeq += 1
    this.notices = [
      ...this.notices.slice(-7),
      { id: this.noticeSeq, kind, from, title: title.slice(0, 80), text: text.slice(0, 500), ...(action ? { action } : {}), at: Date.now() },
    ]
    if (kind === 'notify') this.ctx.logger.info('nanomuse: notice from %s: %s', from, text.slice(0, 80))
    this.broadcast()
  }

  /**
   * The actions this computer announces: `info` and `notify`, the remote ones (the person here
   * agrees to each unless remote control is on), a task once sessions are up, and the coding
   * agents — always, as the runtime does: a computer without any of the CLIs answers with empty
   * lists, and installing one later needs no new hello.
   */
  private actions(): string[] {
    const out = [...ACTIONS, ...REMOTE_ACTIONS]
    if (this.tasks) out.push('approve', 'task', 'stop', 'task.status')
    out.push(...CODING_ACTIONS)
    return out
  }

  /** Another device running something here (`docs/hub.md`: the asker judged it; here the person — or the switch — decides). */
  private async remote(action: RemoteAction, args: Record<string, unknown>, from: Caller): Promise<Record<string, unknown>> {
    const summary = brief(action, args)
    await this.permit(from, action, summary)
    const who = from.name || 'a device'
    this.ctx.logger.info('nanomuse: %s asked %s here%s', who, action, summary ? `: ${summary}` : '')
    const body = await runAction(action, args)
    // Only what actually happened is worth a toast; a refused path is the asker's error to see.
    if (TOAST_ACTIONS.has(action)) this.notice('call', who, '', summary, action)
    return body
  }

  // -- state ----------------------------------------------------------------------------

  private hubState(): HubState {
    return {
      connected: this.hub.connected,
      deviceId: this.state.deviceId ?? '',
      deviceName: this.deviceName(),
      remoteControl: this.remoteControl,
      trusted: this.trusted,
      asks: this.asks.list,
      ...(this.hub.lastError ? { lastError: this.hub.lastError } : {}),
      devices: this.hub.devices,
    }
  }

  private deviceName(): string {
    return this.state.deviceName || this.config.deviceName || hostname() || 'desktop'
  }

  private dir(): string {
    return this.config.statePath ? dirname(this.config.statePath) : join(dshHome(), 'nanomuse')
  }

  private statePath(): string {
    return this.config.statePath || join(this.dir(), 'cloud.json')
  }

  private async readState(): Promise<State> {
    const path = this.statePath()
    const current = await stateCandidate(path)
    if (current.kind === 'valid') {
      await chmod(path, 0o600).catch(() => undefined)
      return current.state
    }
    const backupPath = `${path}.bak`
    const backup = await stateCandidate(backupPath)
    if (backup.kind === 'valid') {
      await chmod(backupPath, 0o600).catch(() => undefined)
      await restoreStateFile(path, backup.state).catch((error: unknown) => {
        this.ctx.logger.warn('nanomuse: account state recovered but the primary file was not restored: %s', message(error))
      })
      return backup.state
    }
    if (current.kind === 'missing' && backup.kind === 'missing') return {}
    const cause = current.kind === 'invalid' ? current.error
      : backup.kind === 'invalid' ? backup.error
        : new Error('No complete account state backup')
    throw new Error('Could not read desktop account state; refusing to discard saved conversation access rules', { cause })
  }

  /** A session's cached log facts, dropped: its log changed. */
  private logChanged(sessionId: string): void {
    this.logCache.delete(sessionId)
  }

  private cached(sessionId: string): { title?: { at: number; title: string }; lines?: SessionLine[]; prompts?: Array<{ key: string; time: number }> } {
    let entry = this.logCache.get(sessionId)
    if (!entry) {
      entry = {}
      this.logCache.set(sessionId, entry)
      // Entries are refreshed on reads below; the head is the least recently used.
      while (this.logCache.size > LOG_CACHE_SESSIONS) {
        const oldest = this.logCache.keys().next().value
        if (oldest === undefined) break
        this.logCache.delete(oldest)
      }
    }
    // Reading an existing entry refreshes its place in the eviction order too.
    this.logCache.delete(sessionId)
    this.logCache.set(sessionId, entry)
    return entry
  }

  /** The session's title as the chats column shows it: the latest `session/title` event, else its first prompt. */
  private async sessionTitle(ctx: Context, sessionId: SessionId, updatedAt: number): Promise<string> {
    const entry = this.cached(String(sessionId))
    if (entry.title && entry.title.at === updatedAt) return entry.title.title
    try {
      const inspection = await ctx.sessionController.inspect(sessionId)
      let title = ''
      let first = ''
      for (const event of inspection.events as ReadonlyArray<{ type: string; data: unknown }>) {
        if (event.type === 'session/title') title = String((event.data as { title?: string }).title ?? '')
        else if (!first && event.type === 'user/message' && (event.data as { source?: { kind?: string } }).source?.kind === 'user') first = parseAskedFrom(textOf((event.data as { content?: readonly ContentBlock[] }).content)).text
      }
      const out = (title || first).replace(/\s+/g, ' ').trim().slice(0, 120)
      entry.title = { at: updatedAt, title: out }
      return out
    } catch {
      return ''
    }
  }

  /** The person's prompts and the model's final texts (with media/screenshots) of one session, for the sync engine. */
  private async sessionLines(ctx: Context, sessionId: string): Promise<SessionLine[]> {
    const entry = this.cached(sessionId)
    if (entry.lines) return entry.lines
    try {
      const inspection = await ctx.sessionController.inspect(sessionId as SessionId)
      const lines: SessionLine[] = []
      const extractImages = (content: readonly ContentBlock[] | undefined): LocalMediaAttachment[] => {
        if (!content) return []
        const out: LocalMediaAttachment[] = []
        for (const block of content) {
          if (block.type === 'image' && block.attachment) {
            const att = block.attachment
            const mime = String(att.mediaType || 'image/png')
            const ext = mime.includes('jpeg') || mime.includes('jpg') ? 'jpg' : mime.includes('webp') ? 'webp' : mime.includes('gif') ? 'gif' : 'png'
            out.push({
              name: String((att as { name?: string }).name || `image.${ext}`),
              mime,
              // The attachment store is optional in this session scope. Resolve
              // it only after sync checks the account, chat and media switches.
              read: async () => (await ctx.get('attachments')?.readImage(att))?.data,
            })
          }
        }
        return out
      }
      const extractMarkdownLocalImages = (text: string): LocalMediaAttachment[] => {
        if (!text) return []
        const out: LocalMediaAttachment[] = []
        const seen = new Set<string>()
        const re = /!\[([^\]]*)\]\(([^)\s]+)\)/g
        for (const match of text.matchAll(re)) {
          const rawUrl = (match[2] ?? '').trim()
          const pathOnly = rawUrl.split('?')[0] ?? rawUrl
          let localPath = ''
          if (pathOnly.startsWith('file://')) {
            try { localPath = decodeURIComponent(pathOnly.slice('file://'.length)) } catch { localPath = pathOnly.slice('file://'.length) }
          } else if (pathOnly.startsWith('/')) {
            localPath = pathOnly
          }
          if (!localPath || seen.has(localPath)) continue
          const ext = localPath.split('.').pop()?.toLowerCase() ?? ''
          const mime = ext === 'jpg' || ext === 'jpeg' ? 'image/jpeg'
            : ext === 'png' ? 'image/png'
            : ext === 'webp' ? 'image/webp'
            : ext === 'gif' ? 'image/gif'
            : ''
          if (!mime) continue
          seen.add(localPath)
          const filePath = localPath
          out.push({
            name: basename(filePath) || `image.${ext}`,
            mime,
            read: async () => {
              const info = await stat(filePath).catch(() => null)
              if (!info?.isFile() || info.size <= 0 || info.size > 16 * 1024 * 1024) return undefined
              return new Uint8Array(await readFile(filePath))
            },
          })
        }
        return out
      }
      // the final assistant text of a turn is the last `assistant/message` before its `turn/end`
      let lastAssistant: SessionLine | undefined
      let turnScreenshots: LocalMediaAttachment[] = []
      for (const event of inspection.events) {
        if (event.type === 'user/message') {
          const data = event.data as unknown as { id?: string; content?: readonly ContentBlock[]; source?: { kind?: string } }
          if (data.source?.kind !== 'user') continue
          const text = textOf(data.content)
          const attachments = extractImages(data.content)
          turnScreenshots = []
          if ((text || attachments.length > 0) && !text.startsWith('[Asked from ')) {
            lines.push({
              id: String(data.id ?? `u${event.seq}`),
              role: 'user',
              text,
              ...(attachments.length > 0 ? { attachments } : {}),
              at: event.time,
            })
          }
        } else if (event.type === 'tool/result') {
          const data = event.data as unknown as { message?: { content?: readonly ContentBlock[] } }
          const imgs = extractImages(data.message?.content)
          if (imgs.length > 0) turnScreenshots.push(...imgs)
        } else if (event.type === 'assistant/message') {
          const data = event.data as unknown as { message?: { id?: string; content?: readonly ContentBlock[] }; interrupted?: true }
          const text = textOf(data.message?.content)
          const imgs = [...extractImages(data.message?.content), ...extractMarkdownLocalImages(text)]
          if (imgs.length > 0) turnScreenshots.push(...imgs)
          if ((text || turnScreenshots.length > 0) && data.interrupted !== true) {
            lastAssistant = { id: String(data.message?.id ?? `a${event.seq}`), role: 'assistant', text, at: event.time }
          }
        } else if (event.type === 'turn/end') {
          if (lastAssistant) {
            if (turnScreenshots.length > 0) lastAssistant.attachments = turnScreenshots.slice(-4)
            lines.push(lastAssistant)
          }
          lastAssistant = undefined
          turnScreenshots = []
        }
      }
      entry.lines = lines
      return lines
    } catch {
      return []
    }
  }

  /**
   * The turns from the account's other devices kept for one session (C8), for the browser
   * half's bubbles: in time order, each with the key of the first prompt typed here that is
   * younger than it (`before`, the row's `data-chat-node-key`), so the bubble is shown
   * before that prompt; none when the turn is the newest thing in the chat.
   */
  private async remoteLines(
    ctx: Context,
    sessionId: string,
    includeRemote = true,
  ): Promise<{ lines: Array<RemoteLine & { id: string; before: string | null }>; prompts: string[] }> {
    const notes = ctx.get('nanomuseRooms')?.checkInMessages(sessionId) ?? []
    const lines = [...(includeRemote ? this.kept?.linesOf(sessionId) ?? [] : []), ...notes.map(n => ({
      mid: n.id, text: n.text, at: n.at, keptAt: n.at, role: 'assistant' as const, device: '', deviceName: '', localCheckIn: true,
    }))].sort((a, b) => a.at - b.at)
    if (lines.length === 0) return { lines: [], prompts: [] }
    const entry = this.cached(sessionId)
    let prompts = entry.prompts
    if (!prompts) {
      prompts = []
      const sc = ctx.get('sessionController')
      if (sc) {
        try {
          const inspection = await sc.inspect(sessionId as SessionId)
          for (const event of inspection.events) {
            if (event.type !== 'user/message') continue
            const data = event.data as unknown as { id?: string; source?: { kind?: string } }
            const rawTime = Number((event as { time?: number; timestamp?: number }).time ?? (event as { timestamp?: number }).timestamp ?? 0)
            const time = rawTime > 0 && rawTime < 1e11 ? rawTime * 1000 : rawTime
            if (data.source?.kind === 'user') prompts.push({ key: `13:input-message${String(data.id ?? '')}`, time })
          }
          entry.prompts = prompts
        } catch {
          // a session that cannot be read: the bubbles go after whatever is shown
        }
      }
    }
    return {
      lines: lines.map((line) => {
        const seenAt = line.keptAt !== undefined && line.keptAt > 0 ? Math.min(line.at, line.keptAt) : line.at
        const anchor = prompts.find((p) => p.time > seenAt || (line.keptAt !== undefined && line.keptAt > 0 && p.time >= line.keptAt))
        return { ...line, id: line.mid, before: anchor?.key ?? null }
      }),
      prompts: prompts.map((p) => p.key),
    }
  }

  private deviceConversations(): DeviceConversations {
    const account = this.state.account?.id
    if (!account || this.changingAccount) throw new HubError('not_allowed', 'Sign in to use device conversations')
    const existing = this.deviceChats.get(account)
    if (existing) return existing
    const checkAccount = () => {
      if (this.state.account?.id !== account || this.changingAccount) throw new HubError('not_allowed', 'The account changed')
    }
    const chats = new DeviceConversations(
      () => this.state.deviceConversations?.[account] ?? [],
      async (rows) => {
        checkAccount()
        this.state.deviceConversations = { ...this.state.deviceConversations, [account]: rows }
        await this.writeState()
      },
      () => this.hub.devices.filter((device) => device.id !== this.hub.deviceId && device.kind !== 'web'),
      (device, action, args, onEvent) => {
        checkAccount()
        return this.hub.call(device, action, args, { onEvent, timeoutMs: action === 'task' ? 15 * 60_000 : 10_000 })
      },
    )
    this.deviceChats.set(account, chats)
    return chats
  }

  private async writeState(): Promise<void> {
    const path = this.statePath()
    // Capture each requested snapshot before yielding, and commit writes in that order.
    const contents = `${JSON.stringify(this.state, null, 2)}\n`
    const write = async (): Promise<void> => {
      const dir = dirname(path)
      const backupPath = `${path}.bak`
      await mkdir(dir, { recursive: true })
      const tmp = await privateTemp(path, contents)
      try {
        const current = await stateCandidate(path)
        if (current.kind === 'valid') {
          const backupTmp = await privateTemp(backupPath, current.contents)
          try {
            await replaceFile(backupTmp, backupPath)
            await chmod(backupPath, 0o600)
            await syncDirectory(dir)
          } finally {
            await rm(backupTmp, { force: true }).catch(() => undefined)
          }
        } else {
          const backup = await stateCandidate(backupPath)
          if (current.kind === 'invalid' && backup.kind !== 'valid') {
            throw new Error('Could not preserve a complete desktop account state backup', { cause: current.error })
          }
          if (current.kind === 'missing' && backup.kind === 'invalid') {
            throw new Error('Could not preserve a complete desktop account state backup', { cause: backup.error })
          }
        }
        await replaceFile(tmp, path)
        await chmod(path, 0o600)
        await syncDirectory(dir)
      } finally {
        await rm(tmp, { force: true }).catch(() => undefined)
      }
    }
    const next = this.stateWrites.then(write, write)
    this.stateWrites = next.catch(() => undefined)
    await next
  }

  private serialize<T>(work: () => Promise<T>): Promise<T> {
    const next = this.busy.then(work, work)
    this.busy = next.catch(() => undefined)
    return next
  }

  // -- the loopback API -------------------------------------------------------------

  /** Called whenever the live state changes (sign-in, profile, hub, devices); for other services. */
  onChange(listener: () => void): () => void {
    this.changeListeners.add(listener)
    return () => {
      this.changeListeners.delete(listener)
    }
  }

  /**
   * A card went up or came down (an approval the stage may answer, a hold of the hands):
   * the stage re-reads, and the account's other devices hear that the run is waiting for
   * the person, or working again (0.31).
   */
  // -- what happened around a turn, as codes (relay 0.31) ---------------------------------------

  /** Identify the app's own review request, separately from harness policy on the same tool. */
  async requestScheduleDeletionApproval(req: ApprovalRequestEvent, ask: () => Promise<ApprovalOutcome>): Promise<ApprovalOutcome> {
    this.scheduleDeletionApprovals.add(req)
    try {
      return await ask()
    } finally {
      this.scheduleDeletionApprovals.delete(req)
    }
  }

  private async approvalForLevel(req: ApprovalRequestEvent, next: () => Promise<ApprovalOutcome>): Promise<ApprovalOutcome> {
    if (req.signal?.aborted) return 'cancelled'
    if (!this.isUnattended()) return next()
    const sessionId = String(req.agent.session.id)
    const callId = String(req.callId ?? '')
    const remembered = this.matchingRefusal(req)
    if (remembered) this.refusalFeedback.set(`${sessionId}\n${callId}`, { reason: remembered.reason, previous: true })
    // The deletion tool already enforces account and chat access and revalidates the exact task.
    // Other harness asks may carry sandbox, egress or remote-device boundaries.
    if (!remembered && this.scheduleDeletionApprovals.has(req) && this.approvalCall(req) && this.allowsUnattendedFirstUse(sessionId)) {
      this.approvalSettled(sessionId, req.toolName, callId, 'allowed-once', 'unattended', 0)
      return 'allowed-once'
    }
    this.approvalSettled(sessionId, req.toolName, callId, 'rejected', 'policy', 0)
    return 'rejected'
  }

  /** An approval settled on this computer: the card, the stage, a standing grant, or nobody. */
  private approvalSettled(sessionId: string, toolName: string, callId: string, outcome: ApprovalOutcome, by: 'grant' | 'person' | 'policy' | 'unattended' | 'cancelled', waitedMs: number): void {
    if (by === 'cancelled') return
    const allow = outcome === 'allowed-once'
    this.decided.set(`${sessionId}\n${callId || toolName}`, { decision: allow ? 'allow' : 'deny', by, waitedMs })
    if (by !== 'person') return
    this.events.add(
      'approval.result',
      { tool: toolName, allow, by: 'person', waited_s: Math.round(waitedMs / 100) / 10 },
      { turn: this.provenance.lastTurn(sessionId), conversation: sessionId },
    )
  }

  /** A tool call's result closes its decision; a turn the person stopped is noted as such. */
  private noteSessionEvent(sessionId: string, event: SessionEvent): void {
    if (event.type === 'tool/call') {
      const target = this.approvalTarget(sessionId, event.data.name, event.data.arguments)
      this.calling.set(`${sessionId}\n${String(event.data.callId)}`, { name: event.data.name, owner: this.approvalOwner(), ...(target ? { target } : {}) })
      if (this.calling.size > 500) this.calling.delete(this.calling.keys().next().value as string)
    } else if (event.type === 'tool/result') {
      const callId = String(event.data.message.toolCallId)
      const name = this.calling.get(`${sessionId}\n${callId}`)?.name ?? ''
      this.calling.delete(`${sessionId}\n${callId}`)
      const asked = this.decided.get(`${sessionId}\n${callId}`) ?? this.decided.get(`${sessionId}\n${name}`)
      this.decided.delete(`${sessionId}\n${callId}`)
      this.decided.delete(`${sessionId}\n${name}`)
      if (!name) return
      this.events.add(
        'sentinel.decision',
        {
          tool: name,
          policy: asked?.by === 'policy' ? 'deny' : asked?.by === 'unattended' ? 'allow' : asked ? 'ask' : 'allow',
          decision: asked?.decision ?? 'allow',
          by: asked?.by === 'unattended' ? 'policy' : asked?.by ?? 'policy',
          ok: !event.data.message.isError,
        },
        { turn: this.provenance.lastTurn(sessionId), conversation: sessionId },
      )
    } else if (event.type === 'turn/start') {
      if (this.stops.delete(sessionId)) this.broadcast()
    } else if (event.type === 'turn/end') {
      const where = { turn: this.provenance.lastTurn(sessionId), conversation: sessionId }
      const reason = event.data.reason
      const stopped = reason.kind === 'aborted' && reason.reason.kind === 'user'
      if (stopped) {
        this.events.add('turn.ended', { ended: 'aborted', turn_no: event.data.turn }, where)
        // the question above the composer, while an account is signed in to take the answer
        if (!this.isUnattended() && this.signedInCache && this.state.account) {
          this.stops.set(sessionId, { turn: event.data.turn, at: Date.now() })
          this.broadcast()
        }
      } else if (reason.kind === 'error') this.events.add('turn.ended', { ended: 'error', turn_no: event.data.turn }, where)
      // the hands' run of the turn closes with it (the trajectory is told right after this)
      const hands = this.handsOf(sessionId)
      if (hands) this.events.add('hands.step', { trajectory: hands.id, step: hands.step, action: 'end', outcome: stopped ? 'stopped' : reason.kind === 'error' ? 'failed' : 'done' }, where)
    }
  }

  /** The hands' run of a session that is on right now (its id and the number of the step shown), for the provenance headers and the step notes. */
  private handsOf(sessionId: string): { id: string; step: number } | undefined {
    const run = this.trajectory.view(sessionId).runs.findLast((r) => !r.endedAt)
    return run ? { id: `${run.id}.${run.startedAt.toString(36)}`, step: run.dropped + run.steps.length } : undefined
  }

  /** One step of the hands on this computer's screen, as a code: the action's kind, how it went, how long it took. */
  private noteHandsStep(sessionId: string, action: string, outcome: 'ok' | 'failed' | 'refused' | 'stopped' | 'handed_over', latencyMs: number): void {
    const hands = this.handsOf(sessionId)
    if (!hands) return
    this.events.add(
      'hands.step',
      { trajectory: hands.id, step: hands.step, action: action.slice(0, 32), outcome, latency_ms: Math.max(0, Math.round(latencyMs)) },
      { turn: this.provenance.lastTurn(sessionId), conversation: sessionId },
    )
  }

  /**
   * The browser half's thumb on a reply, or the reason for a stop (docs/desktop.md). `turn_no`
   * names the turn the reply closed when the page could count it; the note then carries the
   * record's id of that turn's last call, else the session's latest.
   */
  feedback(body: Record<string, unknown>): boolean {
    const sessionId = String(body.session ?? '').slice(0, 80)
    if (!sessionId) return false
    const current = this.provenance.turnOf(sessionId)
    const given = typeof body.turn_no === 'number' && Number.isInteger(body.turn_no) && body.turn_no > 0 ? body.turn_no : 0
    const turnNo = given || current
    const turn = given && given !== current ? this.provenance.turnAt(sessionId, given) : this.provenance.lastTurn(sessionId)
    const where = { ...(turn ? { turn } : {}), conversation: sessionId }
    const stop = String(body.stop_reason ?? '')
    if (stop) {
      if (!['wrong', 'slow', 'changed_mind', 'done', 'other', 'skipped'].includes(stop)) return false
      this.events.add('turn.stopped', { reason: stop, turn_no: turnNo }, where)
      if (this.stops.delete(sessionId)) this.broadcast()
      return true
    }
    const vote = String(body.vote ?? '')
    if (!['up', 'down', ''].includes(vote)) return false
    const reason = String(body.reason ?? '')
    if (reason && !['wrong', 'unhelpful', 'unsafe', 'slow', 'other'].includes(reason)) return false
    this.events.add('turn.feedback', { vote: vote || 'none', ...(reason ? { reason } : {}), turn_no: turnNo }, where)
    return true
  }

  private deskMoved(): void {
    this.broadcast()
    const sync = this.sync
    if (!sync) return
    const now = new Map<string, string>()
    for (const row of this.approvalDesk.list()) if (!now.has(row.sessionId)) now.set(row.sessionId, row.summary)
    for (const hold of this.holdDesk.list()) if (!now.has(hold.thread)) now.set(hold.thread, hold.reason)
    for (const [sid, words] of now) sync.step(sid, 'waiting', words)
    for (const sid of this.waitingSessions) if (!now.has(sid)) sync.step(sid, 'working', '')
    this.waitingSessions = new Set(now.keys())
  }

  private broadcast(): void {
    for (const listener of this.changeListeners) {
      try {
        listener()
      } catch {
        // a listener's problem is not ours
      }
    }
    if (this.streams.size === 0) return
    const data = `data: ${JSON.stringify(this.live())}\n\n`
    for (const res of this.streams) {
      try {
        res.write(data)
      } catch {
        this.streams.delete(res)
      }
    }
  }

  private stream(req: IncomingMessage, res: ServerResponse): void {
    res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-store', connection: 'keep-alive', 'x-accel-buffering': 'no' })
    res.write(`retry: 2000\ndata: ${JSON.stringify(this.live())}\n\n`)
    this.streams.add(res)
    const beat = setInterval(() => {
      try {
        res.write(': beat\n\n')
      } catch {
        // closed below
      }
    }, 20_000)
    const done = () => {
      clearInterval(beat)
      this.streams.delete(res)
    }
    req.on('close', done)
    res.on('close', done)
  }

  private readonly handle = async (req: IncomingMessage, res: ServerResponse): Promise<void> => {
    const url = new URL(req.url ?? '/', 'http://127.0.0.1')
    const route = url.pathname.slice(API_PREFIX.length) || '/'
    if (!sameOrigin(req)) return send(res, 403, { error: { code: 'forbidden', message: 'Same-origin requests only' } })
    try {
      if (req.method === 'GET' && route === '/status') return send(res, 200, await this.status())
      if (req.method === 'GET' && route === '/announcements') {
        const scope = this.announcementScope()
        if (!scope) return send(res, 200, { scope, announcements: [], server_time: Math.floor(Date.now() / 1000) })
        try {
          const feed = await fetchAnnouncements(this.relay.origin)
          return send(res, 200, { ...feed, scope })
        } catch {
          return send(res, 502, { error: { code: 'announcements_unavailable', message: 'Announcements unavailable' } })
        }
      }
      if (req.method === 'GET' && route === '/events') return this.stream(req, res)
      if (req.method === 'GET' && route === '/live') return send(res, 200, this.live())
      // the desktop shell's protected exit (src/work.ts): the aggregate a real quit would end,
      // the gate new work respects while it hands over, and the confirmed stop of the work
      if (req.method === 'GET' && route === '/work') return send(res, 200, { busy: this.workBusy() })
      if (req.method === 'POST' && route === '/work/gate') {
        const body = await json(req)
        return send(res, 200, { open: this.setWorkGate(body.open !== false) })
      }
      if (req.method === 'POST' && route === '/work/stop') return send(res, 200, { busy: await this.stopAllWork() })
      if (req.method === 'GET' && route === '/stage/frame') {
        // `seq` names a step's picture (0.1.40); without it, the newest
        const frame = this.trajectory.frameOf(Number(url.searchParams.get('seq') ?? 0) || 0)
        if (!frame) return send(res, 404, { error: { code: 'no_frame', message: 'Nothing on the stage' } })
        res.writeHead(200, { 'content-type': frame.mime, 'content-length': frame.bytes.length, 'cache-control': 'private, max-age=3600, immutable' })
        res.end(frame.bytes)
        return
      }
      if (req.method === 'GET' && route === '/trajectory') return send(res, 200, this.trajectoryView(url.searchParams.get('session') ?? undefined))
      if (req.method === 'POST' && route === '/stage/clear') {
        this.clearStage()
        this.trajectory.clear()
        this.broadcast()
        return send(res, 204)
      }
      if (req.method === 'POST' && route === '/code') {
        const body = await json(req)
        await this.requestCode(String(body.identifier ?? ''))
        return send(res, 204)
      }
      if (req.method === 'POST' && route === '/verify') {
        const body = await json(req)
        return send(res, 200, await this.verify(String(body.identifier ?? ''), String(body.code ?? ''), String(body.invite ?? '')))
      }
      // the account page, passed through: the sheet, the devices holding keys, the timeline, the password
      if (req.method === 'GET' && route === '/config') return send(res, 200, await this.relay.config())
      if (req.method === 'GET' && route === '/me') return send(res, 200, await this.withToken((token) => this.relay.meSheet(token)))
      if (req.method === 'GET' && route === '/sessions') return send(res, 200, await this.withToken((token) => this.relay.sessions(token)))
      if (req.method === 'POST' && route === '/sessions/revoke') {
        const body = await json(req)
        await this.withToken((token) => this.relay.revokeSession(token, String(body.prefix ?? '')))
        return send(res, 204)
      }
      if (req.method === 'GET' && route === '/account-events') {
        const limit = Number(url.searchParams.get('limit') ?? '40')
        return send(res, 200, await this.withToken((token) => this.relay.events(token, Number.isFinite(limit) ? limit : 40)))
      }
      if (req.method === 'POST' && route === '/password') {
        const body = await json(req)
        await this.withToken((token) => this.relay.setPassword(token, String(body.password ?? ''), typeof body.current === 'string' ? body.current : undefined))
        return send(res, 204)
      }
      if (req.method === 'POST' && route === '/sign-out-all') return send(res, 200, await this.endAll('sign-out-all'))
      if (req.method === 'POST' && route === '/delete-account') return send(res, 200, await this.endAll('delete'))
      if (req.method === 'POST' && route === '/login') {
        const body = await json(req)
        return send(res, 200, await this.login(String(body.identifier ?? ''), String(body.password ?? '')))
      }
      if (req.method === 'GET' && route === '/invite') {
        const invite = await this.invite()
        return invite ? send(res, 200, invite) : send(res, 404, { error: { code: 'signed_out', message: 'Sign in first' } })
      }
      if (req.method === 'POST' && route === '/profile') {
        const body = await json(req)
        const patch: Parameters<typeof this.writeProfile>[0] = {}
        if (typeof body.name === 'string') patch.name = body.name
        if (body.avatar === 'dragon' || body.avatar === 'emoji') patch.avatar = body.avatar
        if (typeof body.emoji === 'string') patch.emoji = body.emoji
        if (typeof body.color === 'string' && /^#[0-9a-fA-F]{6}$/.test(body.color)) patch.color = body.color
        return send(res, 200, await this.writeProfile(patch))
      }
      if (req.method === 'POST' && route === '/refresh') return send(res, 200, await this.refresh())
      if (req.method === 'POST' && route === '/allowance/seen') {
        await this.headsUpSeen()
        return send(res, 200, { ok: true })
      }
      if (req.method === 'GET' && route === '/studio/estimate') return send(res, 200, await this.studioEstimate())
      if (req.method === 'POST' && route === '/studio/draw') {
        const body = await json(req)
        const png = await this.studioDraw(String(body.prompt ?? '').slice(0, 2000), body.cloud === true)
        return send(res, 200, { image: png.toString('base64') })
      }
      if (req.method === 'POST' && route === '/studio/pose') {
        const body = await json(req, 8 * 1024 * 1024)
        const image = Buffer.from(String(body.image ?? ''), 'base64')
        if (!image.length) return send(res, 400, { error: { code: 'bad_request', message: 'image is the base64 PNG to pose' } })
        const png = await this.studioPose(image, String(body.prompt ?? '').slice(0, 2000), body.cloud === true)
        return send(res, 200, { image: png.toString('base64') })
      }
      if (req.method === 'POST' && route === '/studio/wear') {
        const body = await json(req, 4 * 1024 * 1024)
        const face = body.face as Record<string, string> | undefined
        if (!face || typeof face !== 'object' || typeof face.idle !== 'string') return send(res, 400, { error: { code: 'bad_request', message: 'face is a {mood: base64 WebP} map with idle' } })
        return send(res, 200, await this.wearFace(String(body.description ?? ''), String(body.style ?? 'muse'), face))
      }
      if (req.method === 'POST' && route === '/sign-out') return send(res, 200, await this.signOut())
      if (req.method === 'POST' && route === '/data/contribute') {
        const body = await json(req)
        return send(res, 200, await this.setContribute(body.on !== false))
      }
      if (req.method === 'POST' && route === '/data/delete-samples') return send(res, 200, await this.deleteSamples())
      // Conversations synced between the account's devices (C7, C8): the switch, the delete, the main chat, the rows from elsewhere.
      if (route === '/sync/state' || route.startsWith('/sync/')) {
        const sync = this.sync
        if (!sync) return send(res, 503, { error: { code: 'not_ready', message: 'The session API is not up yet' } })
        if (req.method === 'GET' && route === '/sync/state') {
          if (url.searchParams.get('refresh') === '1') await sync.relayStatus()
          return send(res, 200, sync.view())
        }
        if (req.method === 'POST' && route === '/sync/state') {
          // the account-wide switch (`enabled`), media sync (`mediaEnabled`), or this device's "Also sync side chats" (`sideChats`, C9)
          const body = await json(req)
          if (typeof body.sideChats === 'boolean') return send(res, 200, await sync.setSideChats(body.sideChats))
          if (typeof body.mediaEnabled === 'boolean') return send(res, 200, await sync.setMediaEnabled(body.mediaEnabled))
          return send(res, 200, await sync.setEnabled(body.enabled !== false))
        }
        if (req.method === 'GET' && route.startsWith('/sync/blob/')) {
          const sha256 = route.slice('/sync/blob/'.length).trim().toLowerCase()
          if (!/^[0-9a-f]{64}$/.test(sha256) || !sync.view().mediaEnabled) return send(res, 404, { error: { code: 'not_found', message: 'Blob unavailable' } })
          const blobDir = join(dshHome(), 'nanomuse', 'sync-blobs')
          const filePath = join(blobDir, sha256)
          const mimePath = `${filePath}.mime`
          try {
            const data = await readFile(filePath)
            const mime = (await readFile(mimePath, 'utf8').catch(() => 'application/octet-stream')).trim() || 'application/octet-stream'
            res.writeHead(200, { 'content-type': mime, 'cache-control': 'private, max-age=31536000, immutable' })
            res.end(data)
            return
          } catch {
            // cache miss: fetch from relay
          }
          const token = await this.token()
          if (!token) return send(res, 401, { error: { code: 'signed_out', message: 'Not signed in' } })
          const blob = await this.relay.getBlob(token, sha256).catch(() => null)
          if (!blob) return send(res, 404, { error: { code: 'not_found', message: 'No such media blob' } })
          await mkdir(blobDir, { recursive: true }).catch(() => undefined)
          await writeFile(filePath, blob.data, { mode: 0o600 }).catch(() => undefined)
          await writeFile(mimePath, blob.mime, { mode: 0o600 }).catch(() => undefined)
          res.writeHead(200, { 'content-type': blob.mime, 'cache-control': 'private, max-age=31536000, immutable' })
          res.end(blob.data)
          return
        }
        if (req.method === 'POST' && route === '/sync/delete') return send(res, 200, await sync.deleteRemote())
        if (req.method === 'POST' && route === '/sync/delete-conversation') {
          const body = await json(req)
          return send(res, 200, await sync.deleteSession(String(body.sessionId ?? '')))
        }
        if (req.method === 'POST' && route === '/sync/pull') return send(res, 200, { applied: await sync.pull(), ...sync.view() })
        if (req.method === 'POST' && route === '/sync/access') {
          const body = await json(req)
          const id = String(body.sessionId ?? '')
          return this.isClearedSession(id)
            ? send(res, 404, { error: { code: 'conversation_cleared', message: 'This conversation was cleared on another device' } })
            : send(res, 204)
        }
        if (req.method === 'POST' && route === '/sync/main') {
          // the session the column named, or the one the account's main conversation already lives in
          const body = await json(req)
          return send(res, 200, { sessionId: await sync.setMain(String(body.sessionId ?? '')) })
        }
        if (req.method === 'GET' && route === '/sync/remote') {
          const sessionId = url.searchParams.get('session') ?? ''
          // another account's chat shows no bubbles and no working line (C10)
          const access = this.scheduleSessionAccess('nanomuse-feed')
          const remote = sessionId && access(sessionId) ? await this.remoteLines(this.ctx, sessionId, sync.owns(sessionId)) : { lines: [], prompts: [] }
          if (!access(sessionId)) return send(res, 200, { lines: [], prompts: [], hidden: [], working: null })
          return send(res, 200, { lines: remote.lines, prompts: remote.prompts, hidden: sync.view().hidden, working: sync.workingOf(sessionId) })
        }
        if (req.method === 'POST' && route === '/sync/archived') {
          const body = await json(req)
          await sync.archived(Array.isArray(body.sessionIds) ? body.sessionIds.map(String) : [])
          return send(res, 204)
        }
      }
      if (req.method === 'POST' && route === '/profile/refresh') return send(res, 200, await this.pullProfile(true))
      if (req.method === 'POST' && route === '/devices/conversations') {
        const body = await json(req)
        const chats = this.deviceConversations()
        const id = String(body.id ?? '')
        if (body.action === 'create') return send(res, 200, await chats.openOrCreate(String(body.device ?? ''), body.force_new === true))
        if (body.action === 'delete') return send(res, 200, await chats.remove(id))
        if (body.action === 'draft') return send(res, 200, await chats.saveDraft(id, String(body.text ?? '')))
        if (body.action === 'send') return send(res, 200, await chats.send(id, String(body.text ?? '')))
        if (body.action === 'refresh') return send(res, 200, await chats.refresh(id))
        if (body.action === 'stop') return send(res, 200, { stopped: await chats.stop(id) })
        if (body.action === 'approve') {
          await chats.approve(id, String(body.approval_id ?? ''), body.allow === true)
          return send(res, 204)
        }
        return send(res, 200, chats.list())
      }
      if (req.method === 'POST' && route === '/devices/refresh') {
        this.hub.refreshDevices()
        return send(res, 204)
      }
      if (req.method === 'POST' && route === '/devices/rename') {
        const body = await json(req)
        await this.renameDevice(String(body.name ?? ''))
        return send(res, 204)
      }
      if (req.method === 'POST' && route === '/devices/forget') {
        const body = await json(req)
        this.hub.forget(String(body.device_id ?? ''))
        return send(res, 204)
      }
      if (req.method === 'POST' && route === '/devices/remote-control') {
        const body = await json(req)
        await this.setRemoteControl(body.on === true)
        return send(res, 204)
      }
      if (req.method === 'POST' && route === '/devices/trust') {
        const body = await json(req)
        await this.setTrusted(String(body.device_id ?? ''), String(body.name ?? ''), body.on === true)
        return send(res, 204)
      }
      if (req.method === 'POST' && route === '/devices/answer') {
        const body = await json(req)
        const answer = body.answer
        if (answer !== 'once' && answer !== 'always' && answer !== 'deny') return send(res, 400, { error: { code: 'bad_answer', message: 'answer must be once, always or deny' } })
        if (!this.asks.answer(String(body.id ?? ''), answer)) return send(res, 404, { error: { code: 'not_found', message: 'that question is no longer waiting' } })
        return send(res, 204)
      }
      if (req.method === 'GET' && route === '/update') return send(res, 200, await this.update(url.searchParams.get('force') === '1'))
      if (req.method === 'GET' && route === '/approvals') return send(res, 200, { approvals: this.approvalDesk.list() })
      if (req.method === 'POST' && route === '/safety-level') {
        const body = await json(req)
        if (!isSafetyLevel(body.level)) return send(res, 400, { error: { code: 'bad_safety_level', message: 'Invalid safety level' } })
        await this.setSafetyLevel(body.level)
        return send(res, 204)
      }
      if (req.method === 'POST' && route === '/feedback') {
        const body = await json(req)
        return this.feedback(body) ? send(res, 204) : send(res, 400, { error: { code: 'bad_request', message: 'session with vote (up, down, empty) and reason, or stop_reason' } })
      }
      if (req.method === 'POST' && route.startsWith('/approvals/')) {
        const body = await json(req)
        const scope = body.scope === 'schedule' || body.scope === 'conversation' || body.scope === 'always' ? body.scope : 'once'
        const ok = this.decideApproval(decodeURIComponent(route.slice('/approvals/'.length)), body.approved === true, scope, refusalReason(body.reason))
        return ok ? send(res, 204) : send(res, 404, { error: { code: 'not_found', message: 'That question was answered already' } })
      }
      if (req.method === 'POST' && route === '/approval-refusals/forget') {
        const body = await json(req)
        return (await this.forgetApprovalRefusal(String(body.id ?? ''))) ? send(res, 204) : send(res, 404, { error: { code: 'not_found', message: 'No such refusal' } })
      }
      if (req.method === 'GET' && route === '/holds') return send(res, 200, { holds: this.holdDesk.list() })
      if (req.method === 'POST' && route === '/holds') {
        const body = await json(req)
        const thread = String(body.thread ?? '').trim()
        if (!thread) return send(res, 400, { error: { code: 'bad_request', message: 'thread is required' } })
        const tool: HoldTool = body.tool === 'browser' || body.tool === 'phone' ? body.tool : 'computer'
        return send(res, 200, this.takeHold(thread, tool, String(body.reason ?? '').slice(0, 200)))
      }
      if (req.method === 'POST' && /^\/holds\/[^/]+\/done$/.test(route)) {
        const id = decodeURIComponent(route.split('/')[2] ?? '')
        return this.holdDone(id) ? send(res, 204) : send(res, 404, { error: { code: 'not_found', message: 'No such hold' } })
      }
      // Standing grants (the Permissions page): every remembered permission as one list — the
      // hands' per-app grants, the devices allowed without asking, the remote-control switch —
      // and one revoke for any of them by the id the list gives.
      if (req.method === 'GET' && route === '/grants') return send(res, 200, { grants: this.standingGrants() })
      if (req.method === 'POST' && route === '/grants/revoke') {
        const body = await json(req)
        return (await this.revokeStanding(String(body.id ?? ''))) ? send(res, 204) : send(res, 404, { error: { code: 'not_found', message: 'No such grant' } })
      }
      if (req.method === 'POST' && route === '/chat-model') {
        const body = await json(req)
        await this.setChatModel(String(body.model ?? ''), typeof body.provider === 'string' && body.provider ? body.provider : PROVIDER_ID)
        return send(res, 200, this.chatChoice())
      }
      if (req.method === 'POST' && route === '/hands-model') {
        const body = await json(req)
        await this.setHandsModel(String(body.model ?? ''), typeof body.provider === 'string' && body.provider ? body.provider : PROVIDER_ID)
        return send(res, 200, this.handsChoice())
      }
      // Settings → Models (0.1.41): the four slots in one read, the two media slots' setters, the one-time Cloud retry.
      if (req.method === 'GET' && route === '/models') return send(res, 200, await this.modelsView())
      if (req.method === 'POST' && route === '/cloud-models') {
        const body = await json(req)
        await this.setCloudModels(body.on !== false)
        return send(res, 200, await this.modelsView())
      }
      if (req.method === 'POST' && route === '/image-model') {
        const body = await json(req)
        await this.setImageModel(String(body.model ?? ''), typeof body.provider === 'string' && body.provider ? body.provider : PROVIDER_ID)
        return send(res, 200, (await this.modelsView()).slots.image)
      }
      if (req.method === 'POST' && route === '/video-model') {
        const body = await json(req)
        await this.setVideoModel(String(body.model ?? ''), typeof body.provider === 'string' && body.provider ? body.provider : PROVIDER_ID)
        return send(res, 200, (await this.modelsView()).slots.video)
      }
      if (req.method === 'POST' && route === '/retry-cloud') {
        const body = await json(req)
        const sessionId = String(body.sessionId ?? '')
        if (!sessionId) return send(res, 400, { error: { code: 'bad_request', message: 'sessionId is the chat to send through nanoMuse Cloud' } })
        return send(res, 200, await this.retryOnCloud(sessionId))
      }
      // Own keys and the ChatGPT sign-in (C11): the catalogue and the rows, a key saved or removed, the pickers' options.
      if (req.method === 'GET' && route === '/providers') return send(res, 200, await this.providersView(url.searchParams.get('lang') ?? ''))
      if (req.method === 'GET' && route === '/providers/models') {
        const cap = url.searchParams.get('cap')
        if (cap === 'chat') return send(res, 200, { options: this.chatOptions() })
        if (cap === 'vision') return send(res, 200, { options: this.handsOptions() })
        if (cap === 'image') return send(res, 200, { options: this.imageOptions() })
        if (cap === 'video') return send(res, 200, { options: await this.videoOptions() })
        return send(res, 400, { error: { code: 'bad_request', message: 'cap is chat, vision, image or video' } })
      }
      if (req.method === 'POST' && route === '/providers/save') {
        const body = await json(req)
        const input: Parameters<typeof this.saveProvider>[0] = { id: String(body.id ?? '') }
        if (typeof body.row === 'string' && body.row) input.row = body.row
        if (typeof body.apiKey === 'string') input.apiKey = body.apiKey
        if (typeof body.baseURL === 'string') input.baseURL = body.baseURL
        if (typeof body.label === 'string') input.label = body.label
        if (typeof body.lang === 'string') input.lang = body.lang
        if (Array.isArray(body.capabilities)) input.capabilities = body.capabilities.map(String)
        if (Array.isArray(body.models) || typeof body.models === 'string') input.models = typedModelIds(body.models)
        if (typeof body.catalogOnly === 'boolean') input.catalogOnly = body.catalogOnly
        const row = await this.serialize(() => this.saveProvider(input))
        // the "Use it for" card: the slots this row could take and the model each would get
        return send(res, 200, { ...row, offer: this.slotOffer(row.id) })
      }
      if (req.method === 'POST' && route === '/providers/rename') {
        const body = await json(req)
        return send(res, 200, await this.serialize(() => this.renameProvider(String(body.id ?? ''), String(body.label ?? ''), typeof body.lang === 'string' ? body.lang : '')))
      }
      if (req.method === 'POST' && route === '/providers/adopt') {
        const body = await json(req)
        const slots = Array.isArray(body.slots) ? body.slots.map(String).filter((s): s is Slot => (SLOTS as readonly string[]).includes(s)) : []
        return send(res, 200, { done: await this.serialize(() => this.adoptProvider(String(body.id ?? ''), slots)) })
      }
      if (req.method === 'POST' && route === '/providers/remove') {
        const body = await json(req)
        return send(res, 200, await this.serialize(() => this.removeProvider(String(body.id ?? ''))))
      }
      if (req.method === 'GET' && route === '/providers/sync/state') {
        return send(res, 200, await this.providerSync.refreshState())
      }
      if (req.method === 'POST' && route === '/providers/sync/state') {
        const body = await json(req)
        return send(res, 200, await this.providerSync.setEnabled(body.enabled !== false))
      }
      if (req.method === 'POST' && route === '/providers/sync/delete') {
        return send(res, 200, await this.providerSync.deleteRemote())
      }
      if (req.method === 'POST' && route === '/chatgpt/login') return send(res, 200, { url: await this.chatGptLogin() })
      if (req.method === 'POST' && route === '/chatgpt/cancel') {
        this.chatgpt.cancelLogin()
        return send(res, 204)
      }
      if (req.method === 'POST' && route === '/chatgpt/logout') {
        await this.serialize(() => this.chatGptLogout())
        return send(res, 204)
      }
      if (req.method === 'POST' && route === '/notices/clear') {
        this.notices = []
        this.broadcast()
        return send(res, 204)
      }
      // Settings → Media and the face's clips (desk-b)
      if (req.method === 'GET' && route === '/media') return send(res, 200, await this.media())
      if (req.method === 'POST' && route === '/media') {
        const body = await json(req)
        const patch: { videoModel?: string; videoProvider?: string; animate?: boolean } = {}
        if (typeof body.videoModel === 'string') patch.videoModel = body.videoModel
        if (typeof body.videoProvider === 'string' && body.videoProvider) patch.videoProvider = body.videoProvider
        if (typeof body.animate === 'boolean') patch.animate = body.animate
        return send(res, 200, await this.setMedia(patch))
      }
      if (req.method === 'POST' && route === '/media/check') return send(res, 200, { models: await this.checkVideoModels() })
      if (req.method === 'POST' && route === '/media/animate') {
        const body = await json(req)
        const viaCloud = body.cloud === true
        if (!this.faceId()) return send(res, 409, { error: { code: 'no_face', message: 'No drawn face to animate' } })
        const video = await this.videoEndpoint({ cloud: viaCloud })
        const materials = video && wizshotStudio(video)
        if (materials) return send(res, 400, { error: { code: 'wizshot_materials_required', message: `Add the portrait, storyboard and voice reference at ${materials}`, open: materials } })
        if (!video) {
          const signedOut = viaCloud && relayMediaEnabled(this.relay.origin) && (!this.signedInCache || !this.state.account)
          return send(res, signedOut ? 401 : 409, { error: { code: signedOut ? 'signed_out' : 'no_video_model', message: signedOut ? 'Sign in to use the relay' : 'No video model to draw clips with' } })
        }
        const started = await this.motion.animateAll(body.force === true, viaCloud)
        return send(res, 200, { started, motion: this.motion.view() })
      }
      if (req.method === 'POST' && route === '/media/cancel') {
        this.motion.cancel()
        return send(res, 204)
      }
      if (req.method === 'POST' && route === '/media/dismiss') {
        this.motion.clearProgress()
        return send(res, 204)
      }
      // A clip of the person's own as the face (#324): the picked file comes as the body, is looked at and
      // kept as a pending copy for the preview; "Use" makes it the clip, "Cancel" drops it, "Default face" removes it.
      if (req.method === 'POST' && route === '/own-clip/stage') {
        const staged = await this.ownClip.stage(req)
        if (staged.ok) return send(res, 200, staged)
        const seconds = Math.floor((staged.probe.durationMs ?? 0) / 1000)
        return send(res, staged.why === 'too_large' ? 413 : 415, { error: { code: `clip_${staged.why}`, message: `The clip was refused: ${staged.why}` }, seconds, bytes: staged.probe.bytes })
      }
      if (req.method === 'POST' && route === '/own-clip/use') {
        const body = await json(req, 2 * 1024 * 1024)
        if (body.mood != null && !isOwnClipMood(body.mood)) return send(res, 400, { error: { code: 'bad_mood', message: 'Unknown avatar mood' } })
        const poster = typeof body.poster === 'string' && body.poster ? Buffer.from(body.poster, 'base64') : undefined
        if (!(await this.ownClip.use(poster, body.mood as OwnClipMood | undefined))) return send(res, 409, { error: { code: 'no_pending', message: 'No clip waiting to be used' } })
        return send(res, 200, { ownClip: this.ownClip.view() })
      }
      if (req.method === 'POST' && route === '/own-clip/discard') {
        await this.ownClip.discard()
        return send(res, 204)
      }
      if (req.method === 'POST' && route === '/own-clip/clear') {
        const body: Record<string, unknown> = await json(req).catch(() => ({}))
        if (body.mood != null && !isOwnClipMood(body.mood)) return send(res, 400, { error: { code: 'bad_mood', message: 'Unknown avatar mood' } })
        await this.ownClip.clear(body.mood as OwnClipMood | undefined)
        return send(res, 204)
      }
      // Settings → Computer use: the runtime and the "try it" checks (desk-b)
      if (req.method === 'GET' && route === '/hands/runtime') return send(res, 200, await this.runtime())
      if (req.method === 'POST' && route === '/hands/check') {
        const body = await json(req)
        const kind = body.kind === 'move' ? 'move' : 'screenshot'
        return send(res, 200, await this.handsCheck(kind))
      }
      if (req.method === 'POST' && route === '/hands/black-screen/clear') {
        this.blackScreenAt = 0
        this.broadcast()
        return send(res, 204)
      }
      // Settings → Coding agents: this computer's agents and, with `device`, another computer's over the hub
      if (route === '/coding' || route.startsWith('/coding/')) {
        if (await this.coding.http(route.slice('/coding'.length), req, res, url, () => json(req), send)) return
      }
      return send(res, 404, { error: { code: 'not_found', message: `No ${req.method ?? ''} ${route}` } })
    } catch (error: unknown) {
      if (error instanceof RelayError) {
        return send(res, error.status >= 500 ? 502 : error.status, { error: { code: error.code, message: error.message } })
      }
      // the wire, not a refusal: a relay out of reach or past its deadline gets a code the
      // browser half puts into words, instead of `fetch failed` shown as it came
      const transport = transportFailure(error)
      if (transport) {
        this.ctx.logger.warn('nanomuse cloud: %s %s: %s (%s)', req.method, route, transport, message(error))
        return send(res, transport === 'timeout' ? 504 : 503, { error: { code: transport, message: message(error) } })
      }
      this.ctx.logger.warn('nanomuse cloud: %s %s failed: %s', req.method, route, message(error))
      return send(res, 500, { error: { code: 'internal', message: message(error) } })
    }
  }
}

/**
 * The `nanomuse` provider row for a relay's OpenAI root and its model list (see `providerRow`).
 * `deviceId` rides on every chat call as `X-NanoMuse-Device` (relay 0.29, docs/cloud.md), so
 * the record says which device a turn came from; the adapter sends a provider's headers as
 * they are, so the device is named here once rather than per request.
 */
export const CLOUD_RETRY_POLICY = {
  mode: 'normal',
  maxRetries: 5,
  retryableCodes: [
    'EMPTY_RESPONSE',
    'RATE_LIMIT',
    'SERVER',
    'TIMEOUT',
    'TRANSPORT',
    'nanomuse/busy',
    'nanomuse/relay_down',
    'nanomuse/unreachable',
  ],
  backoff: {
    initialDelayMs: 1500,
    maxDelayMs: 30_000,
    jitterRatio: 0.15,
  },
} as const

export function providerRowFor(openaiBase: string, models: RelayModel[], deviceId = ''): Record<string, unknown> {
  const chat = models.filter((m) => modelFor(m).includes('chat'))
  return {
    displayName: 'nanoMuse Cloud',
    api: 'openai-completions',
    baseURL: openaiBase,
    apiKeyEnv: TOKEN_REF,
    ...(deviceId ? { headers: { 'x-nanomuse-device': deviceId } } : {}),
    retryPolicy: {
      ...CLOUD_RETRY_POLICY,
      retryableCodes: [...CLOUD_RETRY_POLICY.retryableCodes],
      backoff: { ...CLOUD_RETRY_POLICY.backoff },
    },
    ...IMAGE_BUDGET,
    models: chat.map((m) => ({
      id: m.id,
      displayName: m.name,
      input: takesImages(m) ? ['text', 'image'] : ['text'],
    })),
  }
}

/** `$DSH_HOME`, or `~/.dsh`: the same rule the launcher applies. */
export function dshHome(): string {
  const configured = process.env.DSH_HOME
  if (configured) return configured
  return join(process.env.HOME ?? process.env.USERPROFILE ?? '.', '.dsh')
}

/** The reason of a `hand_over` action (the agent gives the screen to the person), or nothing. */
export function handOverOf(args: unknown): string | undefined {
  if (!args || typeof args !== 'object') return undefined
  const a = args as Record<string, unknown>
  if (a.action !== 'hand_over') return undefined
  return String(a.reason ?? a.label ?? a.text ?? '').trim().slice(0, 200) || 'Your turn'
}

/** The hands' arguments as the stage shows them: what kind of step, aimed where. */
export function stageAction(args: unknown): StageAction {
  const a = (args && typeof args === 'object' ? args : {}) as Record<string, unknown>
  const num = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) ? v : typeof v === 'string' && v.trim() && Number.isFinite(Number(v)) ? Number(v) : -1)
  const kind = typeof a.action === 'string' ? a.action : 'act'
  const keys = Array.isArray(a.keys) ? a.keys.filter((k): k is string => typeof k === 'string').join('+') : ''
  const text = kind === 'key' ? keys : kind === 'open_app' ? String(a.app ?? '') : typeof a.text === 'string' ? a.text : ''
  // `box: [x1, y1, x2, y2]` stands in for x, y when the model gave a box (computer_act): its centre; `box2` the same for a drag's end
  const centre = (raw: unknown, x: unknown, y: unknown): [number, number] => {
    const box = Array.isArray(raw) && raw.length === 4 ? raw.map(num) : []
    const [bx1 = -1, by1 = -1, bx2 = -1, by2 = -1] = box
    const boxed = box.length === 4 && box.every((v) => v >= 0)
    return [boxed && x === undefined ? (bx1 + bx2) / 2 : num(x), boxed && y === undefined ? (by1 + by2) / 2 : num(y)]
  }
  const [x, y] = centre(a.box, a.x, a.y)
  const [x2, y2] = kind === 'drag' ? centre(a.box2, a.x2, a.y2) : [-1, -1]
  // the runtime scrolls 300 px down when the model names no amount
  const dy = kind === 'scroll' ? (a.dy === undefined ? 300 : num(a.dy)) : 0
  return {
    kind,
    label: typeof a.label === 'string' ? a.label.replace(/\s+/g, ' ').trim().slice(0, 80) : '',
    text: text.replace(/\s+/g, ' ').trim().slice(0, 80),
    x,
    y,
    x2,
    y2,
    dy,
    at: Date.now(),
  }
}

/**
 * The user messages the harness adds to a turn on its own (the time, the runtime, the skills): they
 * do not end a scheduled run. Any other kind is someone writing, and the run is theirs from then on.
 */

/** The grant target 0.1.37 wrote when it took `computer_act`'s first line for the window title. */
export const MISREAD_GRANT = /^computer_app:Done\. Screen now:?$/

/** The screen head reader lives with the hands' checks (hands-check.ts); the tests import it from here. */
export { screenHead }

/** The few arguments the capsule shows, as short strings. */
export function pickArgs(args: unknown): Record<string, string> {
  const out: Record<string, string> = {}
  if (!args || typeof args !== 'object') return out
  const record = args as Record<string, unknown>
  for (const key of ARG_KEYS) {
    const value = record[key]
    if (typeof value === 'string' && value.trim()) out[key] = value.replace(/\s+/g, ' ').trim().slice(0, 80)
    else if (typeof value === 'number') out[key] = String(value)
  }
  return out
}

function sameModels(a: RelayModel[], b: RelayModel[]): boolean {
  const key = (models: RelayModel[]) =>
    models
      .filter((m) => m.kind === 'chat')
      .map((m) => `${m.id}:${m.name}:${m.inputModalities.join(',')}:${m.contextWindow ?? ''}:${m.maxTokens ?? ''}`)
      .sort()
      .join('|')
  return key(a) === key(b)
}

/** A browser on another origin cannot sign this device in or out. */
export function sameOrigin(req: IncomingMessage): boolean {
  const origin = req.headers.origin
  const site = req.headers['sec-fetch-site']
  if (typeof site === 'string' && site !== 'same-origin' && site !== 'none') return false
  if (typeof origin !== 'string') return true
  const host = req.headers.host
  return typeof host === 'string' && (origin === `http://${host}` || origin === `https://${host}`)
}

/** The request body as an object; empty when there is none. */
export async function json(req: IncomingMessage, limit = 64 * 1024): Promise<Record<string, unknown>> {
  const chunks: Buffer[] = []
  let size = 0
  for await (const chunk of req) {
    const buffer = chunk as Buffer
    size += buffer.length
    if (size > limit) throw new RelayError(413, 'too_large', 'Request body too large')
    chunks.push(buffer)
  }
  if (chunks.length === 0) return {}
  try {
    const parsed: unknown = JSON.parse(Buffer.concat(chunks).toString('utf8'))
    return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>) : {}
  } catch {
    throw new RelayError(400, 'bad_json', 'The request body is not JSON')
  }
}

/** A JSON reply, or an empty one for 204. */
export function send(res: ServerResponse, status: number, body?: unknown): void {
  if (body === undefined) {
    res.writeHead(status, { 'cache-control': 'no-store' }).end()
    return
  }
  res.writeHead(status, { 'content-type': 'application/json', 'cache-control': 'no-store' }).end(JSON.stringify(body))
}

/** How the desk's outcome reads in `approval_result`. */
function cardStatus(outcome: ApprovalOutcome): CardStatus {
  return outcome === 'allowed-once' ? 'approved' : outcome === 'rejected' ? 'denied' : 'cancelled'
}

export function message(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}
