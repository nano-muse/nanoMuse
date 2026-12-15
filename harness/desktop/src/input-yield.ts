/**
 * Automatic user input yield for foreground CUA actions across macOS, Windows, and Linux.
 *
 * Background window mode on macOS never touches the user's physical pointer and never triggers
 * this guard. Whenever the operator falls back to foreground/system-cursor control (Windows,
 * Linux, or macOS whole-screen mode), this guard records the actual cursor coordinates returned
 * by the OS right after each operator pointer action. Before the next foreground action, if the
 * physical cursor moved beyond `thresholdPx` from that baseline, the user is actively using
 * their mouse — so we pause immediately instead of fighting over the cursor, and resume once
 * the user's mouse rests for `idleResumeMs` or they click Resume on the capsule. Resuming
 * lets the operator take a fresh look. It must not replay the pre-yield action.
 *
 * Recording the OS cursor directly after each action keeps comparison in the exact same display
 * coordinate space across HiDPI, multi-monitor negative origins, and fractional scaling.
 */

export interface CursorPoint {
  x: number;
  y: number;
}

export interface YieldState {
  yielded: boolean;
  since: number;
  reason: string;
}

export interface YieldResult {
  yielded: boolean;
  waitedMs: number;
  resumedBy?: "idle" | "manual";
}

export class UserYieldAbortedError extends Error {
  readonly status = 409;
  readonly code = "user_yield_aborted";
  constructor(message = "Paused because you took control of the mouse.") {
    super(message);
    this.name = "UserYieldAbortedError";
  }
}

export interface UserInputGuardOptions {
  /** Read the current physical cursor position in OS screen coordinates, or null if unavailable. */
  getCursorPoint: () => CursorPoint | null;
  /** Movement beyond this distance (in cursor-point units) triggers automatic yield (default 32). */
  thresholdPx?: number;
  /** Minor cursor jitter ignored while waiting for the user to settle (default 8). */
  settleJitterPx?: number;
  /** How long the user's cursor must remain still before automatically resuming (default 2000 ms). */
  idleResumeMs?: number;
  /** How long after the last operator action the baseline stays active (default 30000 ms). */
  activeWindowMs?: number;
  /** Keep the default below the runtime's 20 s request and device deadlines. */
  maxWaitMs?: number;
  /** Polling interval while yielded (default 150 ms). */
  pollMs?: number;
  now?: () => number;
  sleep?: (ms: number) => Promise<void>;
  onChange?: (state: YieldState) => void;
  log?: (line: string) => void;
}

const defaultSleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

const POINTER_ACTIONS = new Set([
  "move",
  "mouse_move",
  "hover",
  "click",
  "left_click",
  "left_single",
  "double_click",
  "left_double",
  "right_click",
  "right_single",
  "middle_click",
  "drag",
  "left_click_drag",
  "select",
  "scroll",
]);

export function isForegroundYieldedAction(action: string): boolean {
  // A held modifier must always be releasable, even after an interruption.
  return action !== "wait" && action !== "release";
}

export function isPointerPlacementAction(action: string): boolean {
  return POINTER_ACTIONS.has(action);
}

export class UserInputGuard {
  private lastPlaced: (CursorPoint & { at: number }) | null = null;
  private yielded = false;
  private yieldedSince = 0;
  private yieldReason = "";
  private manualResume = false;
  private abortReason: string | null = null;
  private wakeup: (() => void) | null = null;

  private readonly thresholdPx: number;
  private readonly settleJitterPx: number;
  private readonly idleResumeMs: number;
  private readonly activeWindowMs: number;
  private readonly maxWaitMs: number;
  private readonly pollMs: number;
  private readonly now: () => number;
  private readonly sleep: (ms: number) => Promise<void>;

  constructor(private readonly options: UserInputGuardOptions) {
    this.thresholdPx = options.thresholdPx ?? 32;
    this.settleJitterPx = options.settleJitterPx ?? 8;
    this.idleResumeMs = options.idleResumeMs ?? 2000;
    this.activeWindowMs = options.activeWindowMs ?? 30_000;
    this.maxWaitMs = options.maxWaitMs ?? 15_000;
    this.pollMs = options.pollMs ?? 150;
    this.now = options.now ?? (() => Date.now());
    this.sleep = options.sleep ?? defaultSleep;
  }

  state(): YieldState {
    return { yielded: this.yielded, since: this.yieldedSince, reason: this.yieldReason };
  }

  /** Capture the OS cursor position immediately after the operator completed a pointer action. */
  recordCurrent(): void {
    const pt = this.safeCursor();
    if (pt) this.recordPoint(pt);
  }

  recordPoint(point: CursorPoint): void {
    if (!Number.isFinite(point.x) || !Number.isFinite(point.y)) return;
    this.lastPlaced = { x: point.x, y: point.y, at: this.now() };
  }

  /** Reset baseline (e.g. when a task ends or mode changes). */
  reset(): void {
    this.lastPlaced = null;
  }

  /** Resume immediately from a yielded pause (e.g. user clicked Continue on the capsule). */
  resumeNow(): boolean {
    if (!this.yielded) return false;
    this.manualResume = true;
    this.lastPlaced = null;
    this.wakeup?.();
    return true;
  }

  /** Abort an active yield pause (e.g. user pressed Stop or app is shutting down). */
  abort(reason = "Paused because you took control of the mouse."): void {
    if (!this.yielded) return;
    this.abortReason = reason;
    this.wakeup?.();
  }

  /**
   * Check whether the user moved their physical cursor away from the operator's last placed
   * point. If so, pause and yield until the user pauses for `idleResumeMs` or resumes manually.
   */
  async beforeAction(action: string, signal?: AbortSignal): Promise<YieldResult> {
    if (!isForegroundYieldedAction(action)) return { yielded: false, waitedMs: 0 };
    const baseline = this.lastPlaced;
    if (!baseline) return { yielded: false, waitedMs: 0 };
    const started = this.now();
    if (started - baseline.at > this.activeWindowMs) {
      this.lastPlaced = null;
      return { yielded: false, waitedMs: 0 };
    }
    const current = this.safeCursor();
    if (!current) return { yielded: false, waitedMs: 0 };
    const moved = Math.hypot(current.x - baseline.x, current.y - baseline.y);
    if (moved <= this.thresholdPx) return { yielded: false, waitedMs: 0 };

    this.yielded = true;
    this.yieldedSince = started;
    this.yieldReason = "user_moved_mouse";
    this.manualResume = false;
    this.abortReason = null;
    this.options.log?.(`operator: user moved mouse (${Math.round(moved)} px) — yielding control`);
    const disconnect = () => this.abort(typeof signal?.reason === "string" ? signal.reason : "The caller disconnected during mouse takeover.");
    signal?.addEventListener("abort", disconnect, { once: true });
    if (signal?.aborted) disconnect();

    let anchor = current;
    let stillSince = started;
    try {
      this.options.onChange?.(this.state());
      while (true) {
        if (this.abortReason !== null) {
          throw new UserYieldAbortedError(this.abortReason);
        }
        if (this.manualResume) {
          const waitedMs = Math.max(0, this.now() - started);
          this.options.log?.(`operator: resumed manually after ${waitedMs} ms yield`);
          this.lastPlaced = null;
          return { yielded: true, waitedMs, resumedBy: "manual" };
        }
        const t = this.now();
        if (t - started >= this.maxWaitMs) {
          throw new UserYieldAbortedError("Paused because you are actively using the mouse.");
        }
        const next = this.safeCursor();
        if (next) {
          const delta = Math.hypot(next.x - anchor.x, next.y - anchor.y);
          if (delta > this.settleJitterPx) {
            anchor = next;
            stillSince = t;
          } else if (t - stillSince >= this.idleResumeMs) {
            const waitedMs = Math.max(0, t - started);
            this.options.log?.(`operator: user mouse idle — resuming after ${waitedMs} ms yield`);
            this.lastPlaced = null;
            return { yielded: true, waitedMs, resumedBy: "idle" };
          }
        }
        await this.waitStep(this.pollMs);
      }
    } finally {
      signal?.removeEventListener("abort", disconnect);
      this.yielded = false;
      this.yieldedSince = 0;
      this.yieldReason = "";
      this.manualResume = false;
      this.abortReason = null;
      this.wakeup = null;
      this.options.onChange?.(this.state());
    }
  }

  private safeCursor(): CursorPoint | null {
    try {
      const pt = this.options.getCursorPoint();
      if (pt && Number.isFinite(pt.x) && Number.isFinite(pt.y)) return pt;
      return null;
    } catch {
      return null;
    }
  }

  private waitStep(ms: number): Promise<void> {
    return new Promise<void>((resolve) => {
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        if (this.wakeup === finish) this.wakeup = null;
        resolve();
      };
      this.wakeup = finish;
      void this.sleep(ms).then(finish, finish);
    });
  }
}
