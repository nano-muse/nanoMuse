/**
 * A task from another device, run by this computer's Muse in a dsh session —
 * the runtime's `task` action (`docs/hub.md`), so the phone's `delegate` lands
 * here exactly as it lands on a runtime.
 *
 * One session per asking device and conversation, titled "From <device>", kept
 * for the next task from the same place. The call streams the run back as
 * `event` frames in the runtime's vocabulary — `tool`, `tool_result`, `text`
 * (interim), `approval`, `approval_result` — and resolves with the final answer.
 * An asker that sends `stream: true` draws a `text` in place of the text since the
 * last `tool`, so it also gets the text of a message while the model writes it
 * (`partial: true`, from the live `agent/assistant-stream`), at most every
 * STREAM_INTERVAL_MS; the finished message follows as before.
 *
 * Approvals the run asks for go to the asker: the person is at the other device,
 * so its card shows there and its `approve {approval_id, allow}` decides; the
 * local card is not raised for these sessions. `stop {call}` cancels the run.
 */
import type { Context } from '@deepseek-ai/cordis'
import type { Agent, AssistantStreamFrame } from '@deepseek-ai/dsh-agent'
import type { ApprovalOutcome, ApprovalRequestEvent } from '@deepseek-ai/dsh-user-approval/types'
import { createUserMessage, type ContentBlock } from '@deepseek-ai/dsh-llm'
import type { Session, SessionEvent, SessionId } from '@deepseek-ai/dsh-session'
import type {} from '@deepseek-ai/dsh-api-session-controller'
import type { SessionCreateRequest } from '@deepseek-ai/dsh-api-session-controller/types'
import { grantKey, grantTarget, mainArgument } from './approval-grants.ts'
import { HubError, type Caller, type IncomingCall } from './hub.ts'

export { grantKey, grantTarget } from './approval-grants.ts'

/** The runtime's TASK_TIMEOUT_S: a task may run this long before the hub gives up on it. */
export const TASK_TIMEOUT_MS = 15 * 60_000
/** How long an approval relayed to the asker may stay unanswered. */
export const APPROVAL_TIMEOUT_S = 180
/** At most this often a message's text so far goes to an asker that wants it streamed. */
export const STREAM_INTERVAL_MS = 250
/** How long to wait for a dsh agent to settle back to idle after a turn ends or is cancelled (#1046). */
export const IDLE_SETTLE_MS = 1500

type ApprovalStatus = 'approved' | 'denied' | 'expired' | 'cancelled'

interface Run {
  readonly callId: string
  readonly call: IncomingCall
  readonly sessionId: SessionId
  readonly agent: Agent
  /** The tool calls of the run so far, for approval previews and result names. */
  readonly tools: Map<string, { name: string; args: string }>
  /** Approvals waiting on the asker, cancelled with the run. */
  readonly approvals: Set<string>
  /** The asker draws `text` in place (`task {stream: true}`): send a message's text as it grows. */
  readonly stream: boolean
  /** Persistent callers distinguish cancellation from a completed answer. */
  readonly persistent: boolean
  /** Provider/model active for this run, for failure diagnostics (#1046). */
  readonly model?: { provider: string; model: string } | undefined
  stopped: boolean
  errored: boolean
  timedOut: boolean
  /** The text of the model attempt being written, and the timer that sends it. */
  streamed: string
  streamTimer?: ReturnType<typeof setTimeout> | undefined
  final: string
  resolve(text: string): void
  reject(error: HubError): void
}

/** The slice of the workspace registry the runner reads: a chat it was told to use may have been archived since. */
interface ArchiveRegistry {
  readonly archivedSessionIds: readonly string[]
  unarchiveSession(sessionId: SessionId): Promise<void>
}

export interface TaskRunnerOptions {
  /** This computer's name on the account, for the result and the approval cards over there. */
  deviceName(): string
  /**
   * What to create a device's chat with: the home workspace (`~/nanoMuse`, `home.ts`), never the
   * bare home folder, where a `workspace-write` command cannot run on Windows (#705). Absent
   * means dsh's default folder.
   */
  home?(): Promise<SessionCreateRequest>
  log(level: 'info' | 'warn', text: string): void
  /** A task started or ended here; the client shows it as a notice. */
  notice?(from: string, text: string): void
  /** The session a conversation lived in before (survives a restart); absent means remember in memory only. */
  recall?(key: string): string | undefined
  remember?(key: string, sessionId: string): void
  /** A turn for another device is about to open in `sessionId` (its calls are a `hub` run, relay 0.31). */
  began?(sessionId: string): void
  /**
   * Align an idle task session with the desktop's current default chat model (for reused non-bound
   * sessions) and report the provider/model the session will actually call (#1046).
   */
  prepareSession?(sessionId: SessionId, options: { bound: boolean }): Promise<{ provider: string; model: string } | undefined>
  /** The other device answered (or did not answer) an approval of its run. */
  approvalSettled?(sessionId: string, toolName: string, callId: string, status: 'approved' | 'denied' | 'expired' | 'cancelled', waitedMs: number): void
  /**
   * Whether this computer is handing over (a protected exit, later a restart-update):
   * while it says true, a task is refused with the usual `busy` error: the asker sees
   * the refusal and can ask again; nothing is taken and dropped.
   */
  closed?: () => boolean
}

/** The text a task arrives as: the model learns where it came from and where it is, as the runtime's bubble says. */
export function frame(from: string, here: string, text: string): string {
  return `[Asked from ${from}, another device on this account. You are the Muse on ${here}: do it here, on ${here}, and answer briefly — the answer goes back to ${from}.]\n${text}`
}

const ASKED_FROM_RE = /^\[Asked from ([^,\]]+), another device on this account\.[^\]]*\]\r?\n?/

/** Extract the originating device and clean prompt from a framed remote task string. */
export function parseAskedFrom(text: string): { from?: string; text: string } {
  const m = ASKED_FROM_RE.exec(text)
  if (!m?.[1]) return { text }
  return { from: m[1].trim(), text: text.slice(m[0].length) }
}

/** Plain text out of content blocks (what the asker sees of a tool result or an answer). */
export function textOf(content: readonly ContentBlock[] | undefined): string {
  if (!content) return ''
  return content
    .map((block) => (block.type === 'text' ? block.text : ''))
    .filter(Boolean)
    .join('\n')
    .trim()
}

/** `name: the arguments on one line`, bounded, for the asker's step list and approval card. */
export function preview(name: string, args: string): string {
  const shown = mainArgument(args)
  return shown ? `${name}: ${shown.length > 160 ? `${shown.slice(0, 159)}…` : shown}` : name
}

export class TaskRunner {
  private readonly bySession = new Map<SessionId, Run>()
  private readonly byCall = new Map<string, Run>()
  /** `<device id>\n<conversation>` → the session that conversation lives in. */
  private readonly conversations = new Map<string, SessionId>()
  /** Sessions whose previous task ended abnormally while the agent stayed non-idle (#1046). */
  private readonly dirtySessions = new Set<SessionId>()
  private readonly pendingApprovals = new Map<string, { fromId: string; decide(status: ApprovalStatus): void }>()
  private approvalSeq = 0

  constructor(
    private readonly ctx: Context,
    private readonly options: TaskRunnerOptions,
  ) {}

  /** Follow the session feed and answer approvals for the runs; returns the disposer. */
  attach(): () => void {
    const offEvents = this.ctx.on('session/event', (session: Session, event: SessionEvent) => this.onEvent(session, event))
    const offApproval = this.ctx.on('approval/request', (req: ApprovalRequestEvent, next: () => Promise<ApprovalOutcome>) => this.onApproval(req, next), true)
    const offStream = this.ctx.on('agent/assistant-stream', ({ agent, frame }: { agent: Agent; frame: AssistantStreamFrame }) => this.onStream(agent.id, frame))
    return () => {
      offEvents()
      offApproval()
      offStream()
      for (const run of [...this.byCall.values()]) run.reject(new HubError('failed', 'this computer stopped taking tasks'))
    }
  }

  get running(): number {
    return this.byCall.size
  }

  rejectPendingApprovals(): void {
    for (const pending of this.pendingApprovals.values()) pending.decide('denied')
  }

  /** The runs on, as the session each lives in and the device that asked: the exit's aggregate names the work with them. */
  origins(): { sessionId: string; from: string }[] {
    return [...this.byCall.values()].map((run) => ({ sessionId: String(run.sessionId), from: run.call.from.name || run.call.from.id }))
  }

  /** `task {text, from?, conversation?, stream?}` → `{text, conversation, thread, device}`. */
  async task(args: Record<string, unknown>, call: IncomingCall, boundSession?: SessionId): Promise<Record<string, unknown>> {
    if (this.options.closed?.()) throw new HubError('busy', 'this computer is ending its work; ask again in a moment')
    const text = String(args.text ?? '').trim()
    if (!text) throw new HubError('usage', 'text is required')
    const from = call.from
    const conversation = String(args.conversation ?? '').trim() || from.id || 'device'
    const wantsReset = !boundSession && (args.reset === true || args.reset === 'true' || args.new_conversation === true || args.new_conversation === 'true')
    let sessionId = boundSession ?? (wantsReset ? await this.freshSessionFor(from, conversation) : await this.sessionFor(from, conversation))
    let resolved = await this.ctx.sessionController.resolveAgent(sessionId)
    if ('error' in resolved) throw new HubError(boundSession ? 'context_lost' : 'failed', `the session could not be opened: ${String(resolved.error)}`)
    if (boundSession) await this.restore(boundSession)
    let agent = resolved.agent
    if (this.bySession.has(sessionId)) {
      this.options.log('warn', `nanomuse task busy (${String(sessionId)}): a remote task is already running`)
      throw new HubError('busy', 'this conversation is already busy')
    }
    if (!isIdle(agent)) {
      const dirty = this.dirtySessions.has(sessionId)
      if (dirty) {
        this.options.log('warn', `nanomuse task: recovering stuck session ${String(sessionId)} after prior error/timeout`)
        agent.cancel({ kind: 'hook', reason: 'nanomuse: clearing stuck task state' })
      }
      await this.waitForIdle(agent, dirty ? IDLE_SETTLE_MS : 500)
      if (isIdle(agent)) {
        this.dirtySessions.delete(sessionId)
      } else if (!boundSession && dirty) {
        // The old session refused to unwind even after cancel: rotate to a clean one so the user is never wedged (#1046).
        this.options.log('warn', `nanomuse task: session ${String(sessionId)} stayed busy after cancel; rotating to a fresh session`)
        this.dirtySessions.delete(sessionId)
        sessionId = await this.freshSessionFor(from, conversation)
        resolved = await this.ctx.sessionController.resolveAgent(sessionId)
        if ('error' in resolved) throw new HubError('failed', `the session could not be opened: ${String(resolved.error)}`)
        agent = resolved.agent
      } else {
        this.options.log('warn', `nanomuse task busy (${String(sessionId)}): agent status is ${agent.status}`)
        throw new HubError('busy', 'this conversation is already busy')
      }
    }

    const model = await this.options.prepareSession?.(sessionId, { bound: boundSession !== undefined }).catch((error: unknown) => {
      this.options.log('warn', `nanomuse task: could not prepare session model (${String(sessionId)}): ${String(error)}`)
      return undefined
    })

    let resolve!: (text: string) => void
    let reject!: (error: HubError) => void
    const settled = new Promise<string>((res, rej) => {
      resolve = res
      reject = rej
    })
    const stream = args.stream === true || args.stream === 'true'
    const run: Run = { callId: call.id, call, sessionId, agent, tools: new Map(), approvals: new Set(), stream, persistent: boundSession !== undefined, model, stopped: false, errored: false, timedOut: false, streamed: '', final: '', resolve, reject }
    this.bySession.set(sessionId, run)
    this.byCall.set(call.id, run)
    const timer = setTimeout(() => {
      run.timedOut = true
      this.options.log('warn', `nanomuse task timed out (${String(sessionId)}${model ? ` via ${model.provider}/${model.model}` : ''})`)
      agent.cancel({ kind: 'hook', reason: 'nanomuse: the task took longer than the hub allows' })
      run.reject(new HubError('timeout', 'the task took longer than the hub allows'))
    }, TASK_TIMEOUT_MS)
    this.options.log('info', `nanomuse task: ${from.name || from.id} asked${model ? ` [${model.provider}/${model.model}]` : ''}: ${text.replace(/\s+/g, ' ').slice(0, 80)}`)
    this.options.notice?.(from.name || from.id, text.replace(/\s+/g, ' ').slice(0, 120))
    let threw = false
    try {
      this.options.began?.(String(sessionId))
      agent.followup(createUserMessage({ content: [{ type: 'text', text: frame(from.name || from.id, this.options.deviceName(), text) }], source: { kind: 'user' } }))
      const final = await settled
      return { text: final, conversation, thread: sessionId, device: this.options.deviceName() }
    } catch (error) {
      threw = true
      throw error
    } finally {
      clearTimeout(timer)
      cutStream(run)
      for (const id of run.approvals) this.pendingApprovals.get(id)?.decide('cancelled')
      const abnormal = threw || run.errored || run.stopped || run.timedOut
      if (agent.status !== 'idle') {
        if (abnormal && !run.stopped && !run.timedOut) {
          agent.cancel({ kind: 'hook', reason: 'nanomuse: cleaning up ended task' })
        }
        const settledIdle = await this.waitForIdle(agent, IDLE_SETTLE_MS)
        if (!settledIdle && abnormal) {
          this.dirtySessions.add(sessionId)
          this.options.log('warn', `nanomuse task: session ${String(sessionId)} did not return to idle after failure; marked for recovery`)
        } else if (settledIdle) {
          this.dirtySessions.delete(sessionId)
        }
      } else {
        this.dirtySessions.delete(sessionId)
      }
      this.bySession.delete(sessionId)
      this.byCall.delete(call.id)
    }
  }

  /** `stop {call}` → `{stopped}`: the run opened for that call ends; `conversation` picks by place instead. */
  async stop(args: Record<string, unknown>, call: IncomingCall): Promise<Record<string, unknown>> {
    const rawCall = String(args.call ?? '').trim()
    const byCall = rawCall ? this.byCall.get(rawCall) : undefined
    if (byCall && byCall.call.from.id !== call.from.id) {
      this.options.log('warn', `nanomuse task: ${call.from.name || call.from.id} tried to stop ${byCall.call.from.id}'s run ${rawCall}`)
    }
    let run = byCall && byCall.call.from.id === call.from.id ? byCall : undefined
    if (!run && (args.conversation !== undefined || !rawCall)) {
      const conv = String(args.conversation ?? '').trim() || call.from.id
      const sessionId = this.conversations.get(key(call.from.id, conv))
      const sessionRun = sessionId ? this.bySession.get(sessionId) : undefined
      if (sessionRun && sessionRun.call.from.id === call.from.id) {
        run = sessionRun
      }
    }
    if (!run) {
      // Even after a run has left `bySession` (e.g. error/timeout teardown lag), allow `stop`
      // to cancel a lingering non-idle agent on that conversation so it can always be unstuck (#1046).
      if (args.conversation !== undefined || !rawCall) {
        const conv = String(args.conversation ?? '').trim() || call.from.id
        const k = key(call.from.id, conv)
        const sessionId = this.conversations.get(k) ?? (this.options.recall?.(k) as SessionId | undefined)
        if (sessionId) {
          const resolved = await this.ctx.sessionController.resolveAgent(sessionId).catch(() => undefined)
          if (resolved && 'agent' in resolved && !isIdle(resolved.agent)) {
            resolved.agent.cancel({ kind: 'user' })
            await this.waitForIdle(resolved.agent, IDLE_SETTLE_MS)
            if (isIdle(resolved.agent)) this.dirtySessions.delete(sessionId)
            this.options.log('info', `nanomuse task: cancelled lingering busy session ${String(sessionId)} via stop`)
            return { stopped: true }
          }
        }
      }
      return { stopped: false }
    }
    run.stopped = true
    run.agent.cancel({ kind: 'user' })
    return { stopped: true }
  }

  /** `approve {approval_id, allow}` → `{ok}`: the asker's answer to a card relayed from a run here. */
  async approve(args: Record<string, unknown>, call?: IncomingCall): Promise<Record<string, unknown>> {
    const id = String(args.approval_id ?? '')
    const pending = this.pendingApprovals.get(id)
    if (!pending) return { ok: false }
    if (call && call.from.id !== pending.fromId) {
      this.options.log('warn', `nanomuse task: ${call.from.name || call.from.id} tried to approve ${pending.fromId}'s card ${id}`)
      return { ok: false }
    }
    pending.decide(args.allow === true || args.allow === 'true' ? 'approved' : 'denied')
    return { ok: true }
  }

  private async sessionFor(from: Caller, conversation: string): Promise<SessionId> {
    const k = key(from.id, conversation)
    const known = this.conversations.get(k) ?? (this.options.recall?.(k) as SessionId | undefined)
    if (known) {
      // Still there (live, or on disk and resumable)? Else a new one.
      const resolved = await this.ctx.sessionController.resolveAgent(known).catch(() => undefined)
      if (resolved && 'agent' in resolved) {
        await this.restore(known)
        this.conversations.set(k, known)
        return known
      }
    }
    const session = await this.createTaskSession(from)
    this.conversations.set(k, session)
    this.options.remember?.(k, session)
    return session
  }

  private async freshSessionFor(from: Caller, conversation: string): Promise<SessionId> {
    const k = key(from.id, conversation)
    const session = await this.createTaskSession(from)
    this.conversations.set(k, session)
    this.options.remember?.(k, session)
    return session
  }

  private async waitForIdle(agent: Agent, timeoutMs: number): Promise<boolean> {
    if (isIdle(agent)) return true
    if (typeof agent.whenIdle !== 'function') return false
    let timer: ReturnType<typeof setTimeout> | undefined
    try {
      await Promise.race([
        agent.whenIdle().catch(() => undefined),
        new Promise<void>((resolve) => {
          timer = setTimeout(resolve, timeoutMs)
        }),
      ])
    } finally {
      clearTimeout(timer)
    }
    return isIdle(agent)
  }

  async createTaskSession(from: Caller): Promise<SessionId> {
    const created = await this.ctx.sessionController.create((await this.options.home?.()) ?? { agentPreset: 'nanomuse' })
    const title = `From ${from.name || from.id}`
    await this.ctx.sessionController.rename({ sessionId: created.sessionId, title }).catch(() => undefined)
    return created.sessionId
  }

  /**
   * The conversation lived on in a chat somebody archived since (the chats column's archive, the
   * keyboard shortcut): the archived-session gate would refuse every step of the new task and the
   * turn would end `blocked` without the model ever being asked (#718). A task from another device
   * brings the chat back, as unarchiving it in the chats column does.
   */
  private async restore(sessionId: SessionId): Promise<void> {
    const registry = this.ctx.get('workspaceRegistry') as ArchiveRegistry | undefined
    if (!registry || !registry.archivedSessionIds.includes(sessionId)) return
    try {
      await registry.unarchiveSession(sessionId)
    } catch (error: unknown) {
      // The delivery goes ahead and the refused turn says why it did not run, below.
      this.options.log('warn', `nanomuse task: the archived chat could not be brought back: ${String(error)}`)
      return
    }
    this.options.log('info', `nanomuse task: the chat for another device was archived; brought back (${String(sessionId)})`)
  }

  private onEvent(session: Session, event: SessionEvent): void {
    const run = this.bySession.get(session.id)
    if (!run) return
    // The stored message, a tool call or the turn's end overtakes the live text: nothing
    // partial may land after it. Other events (a retry notice, a header) leave it running.
    if (STREAM_CUTTERS.has(event.type)) cutStream(run)
    switch (event.type) {
      case 'tool/call': {
        const { callId, name, arguments: args } = event.data
        run.tools.set(callId, { name, args })
        run.call.event({ stage: 'tool', id: callId, name, summary: preview(name, args).slice(name.length + 2) })
        return
      }
      case 'tool/result': {
        const message = event.data.message
        const id = String(message.toolCallId)
        run.call.event({
          stage: 'tool_result',
          id,
          name: run.tools.get(id)?.name ?? '',
          ok: message.isError !== true,
          summary: (event.data.error?.reason ?? textOf(message.content)).slice(0, 200),
        })
        return
      }
      case 'assistant/message': {
        const text = textOf(event.data.message.content)
        if (!text) return
        run.final = text
        if (event.data.interrupted !== true) run.call.event({ stage: 'text', text, interim: true })
        return
      }
      case 'turn/end': {
        const reason = event.data.reason
        if (run.persistent && (run.stopped || reason.kind === 'aborted')) {
          run.reject(new HubError('cancelled', 'The turn was stopped'))
        } else if (reason.kind === 'error') {
          run.errored = true
          const raw = String(reason.error.message ?? 'the model failed')
          const route = run.model ? `${run.model.provider}/${run.model.model}` : ''
          const msg = route && !raw.includes(run.model!.provider) ? `${raw} [${route}]` : raw
          this.options.log('warn', `nanomuse task failed (${String(run.sessionId)}${route ? ` via ${route}` : ''}): ${raw}`)
          run.call.event({ stage: 'error', message: msg })
          run.reject(new HubError('failed', msg))
        } else if (reason.kind === 'blocked') {
          run.errored = true
          // The step was refused before the model was asked (an archived chat the restore could not
          // bring back, a hook of the person's own): an empty answer would read as "Done" at the
          // other device, so the task says it did not run (#718).
          const why = 'the step was refused before the model was asked'
          this.options.log('warn', `nanomuse task blocked (${String(run.sessionId)}): ${why}`)
          run.call.event({ stage: 'error', message: why })
          run.reject(new HubError('failed', why))
        } else if (reason.kind === 'aborted') {
          run.resolve(run.final || '(stopped)')
        } else {
          run.resolve(run.final)
        }
        this.options.notice?.(run.call.from.name || run.call.from.id, run.final ? run.final.replace(/\s+/g, ' ').slice(0, 120) : '')
        return
      }
      default:
        return
    }
  }

  /** A live model-stream frame: an attempt starts its text afresh, a text delta extends it. */
  private onStream(sessionId: SessionId, frame: AssistantStreamFrame): void {
    const run = this.bySession.get(sessionId)
    if (!run?.stream) return
    if (frame.type !== 'chunk') {
      cutStream(run)
      return
    }
    if (frame.chunk.type !== 'text-delta' || !frame.chunk.text) return
    run.streamed += frame.chunk.text
    run.streamTimer ??= setTimeout(() => {
      run.streamTimer = undefined
      if (run.streamed.trim()) run.call.event({ stage: 'text', text: run.streamed, interim: true, partial: true })
    }, STREAM_INTERVAL_MS)
  }

  private async onApproval(req: ApprovalRequestEvent, next: () => Promise<ApprovalOutcome>): Promise<ApprovalOutcome> {
    const run = req.agent ? this.bySession.get(req.agent.id) : undefined
    if (!run) return next()
    this.approvalSeq += 1
    const id = `ap_${Date.now().toString(36)}${this.approvalSeq.toString(36)}`
    const tool = req.callId ? run.tools.get(String(req.callId)) : undefined
    run.call.event({
      stage: 'approval',
      approval_id: id,
      preview: tool ? preview(tool.name, tool.args) : req.toolName,
      ...(tool
        ? {
            grant_key: grantKey(tool.name, tool.args),
            grant_target: grantTarget(tool.name, tool.args),
          }
        : {}),
      risk: 'moderate',
      reason: req.displayReason?.en ?? req.reason ?? '',
      device: this.options.deviceName(),
      timeout: APPROVAL_TIMEOUT_S,
    })
    run.approvals.add(id)
    const askedAt = Date.now()
    const status = await new Promise<ApprovalStatus>((resolve) => {
      const done = (s: ApprovalStatus) => {
        clearTimeout(timer)
        req.signal?.removeEventListener('abort', onAbort)
        this.pendingApprovals.delete(id)
        run.approvals.delete(id)
        resolve(s)
      }
      const onAbort = () => done('cancelled')
      const timer = setTimeout(() => done('expired'), APPROVAL_TIMEOUT_S * 1000)
      req.signal?.addEventListener('abort', onAbort, { once: true })
      this.pendingApprovals.set(id, { fromId: run.call.from.id, decide: done })
    })
    if (status !== 'cancelled') run.call.event({ stage: 'approval_result', approval_id: id, status })
    this.options.approvalSettled?.(String(run.sessionId), req.toolName, String(req.callId ?? ''), status, Date.now() - askedAt)
    this.options.log('info', `nanomuse task: ${run.call.from.name || run.call.from.id} ${status} ${req.toolName}`)
    return status === 'approved' ? 'allowed-once' : status === 'cancelled' ? 'cancelled' : 'rejected'
  }
}

/** The stored events after which the text of the attempt being written is finished business. */
const STREAM_CUTTERS: ReadonlySet<string> = new Set(['assistant/message', 'assistant/attempt', 'tool/call', 'turn/end'])

/** Drop the text being streamed and its pending send: a new attempt, a stored event, the end of the run. */
function cutStream(run: Run): void {
  clearTimeout(run.streamTimer)
  run.streamTimer = undefined
  run.streamed = ''
}

function isIdle(agent: Agent): boolean {
  return agent.status === 'idle'
}

function key(deviceId: string, conversation: string): string {
  return `${deviceId}\n${conversation}`
}
