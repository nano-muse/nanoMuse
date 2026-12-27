import { spawn, spawnSync } from "node:child_process";
import { createHash, randomBytes } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, realpathSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { registerBundleWithLaunchServices } from "./mac-tcc";

/**
 * The client of "nanoMuse Computer Use.app" (mac/computer-use/), the small native app that
 * holds the hands' two macOS permissions and does the capture and the input.
 *
 * Why a separate app: macOS attributes a TCC request to the *responsible process* — the
 * process LaunchServices started, with everything it spawned. A child process of the Electron
 * app is the app, as far as the Screen Recording and Accessibility panes are concerned; an
 * app bundle launched through `open` (LaunchServices → launchd) is responsible for itself
 * and has its own row, named for what it does. (Qt's "The Curious Case of the Responsible
 * Process", qt.io/blog, walks through the attribution and the `open` route; the private
 * `responsibility_spawnattrs_setdisclaim` spawn attribute LLDB and Chromium use is the other
 * way, and Node cannot set it — so: `open`, never `spawn` of the binary.) Codex's "Codex
 * Computer Use.app" is the same arrangement.
 *
 * What that buys: the panes list *nanoMuse Computer Use*, granted and revoked on its own;
 * Screen Recording — which reaches freshly started processes only — takes effect after the
 * helper restarts, not the whole app; the picture comes from ScreenCaptureKit on macOS 14+
 * (CGDisplayCreateImage before — on macOS 26/27 that call returns nil even with the grant,
 * which was 0.1.39's "no screenshot: noImage") and the input from CGEvent, not from
 * Chromium's desktopCapturer and libnut (the black and absent screenshots of 0.1.36 were the
 * Chromium path). When the helper is there and its picture fails, the operator reports the
 * helper's own error and never falls back to desktopCapturer (operator.ts).
 *
 * One thing has to happen before the first launch of an installed copy: the quarantine flag
 * the download left on the helper comes off (`clearQuarantine`), or LaunchServices starts
 * the helper from a translocated copy whose path changes every time — which is why 0.1.38's
 * helper ran, held Accessibility and never appeared in the Screen Recording pane.
 *
 * Protocol (one JSON object each way, a bearer token the shell writes to a 0600 file before
 * the launch, the port written back by the helper):
 *
 *   GET  /status      → { screen: "granted"|"denied"|"unknown", screen_detail, capture, accessibility, pid, version, display }
 *   POST /request     { what: "screen"|"accessibility", pane? }   → the status afterwards
 *   POST /screenshot  { width?, height?, max_pixels?, format?, quality? } → { base64, mime, width, height, screen, scale }
 *   GET  /windows     → { windows: [{ id, pid, app, bundle_id, title, bounds, layer, on_screen }] }
 *   POST /window      { id, max_pixels?, format?, quality? }      → { base64, mime, width, height, window: { id, x, y, width, height }, scale }
 *   POST /execute     { action, … }                                → { ok: true, note }
 *   POST /quit        → { ok: true }
 *
 * Nothing here needs Electron: main.ts passes the paths in, and tests run it under Node.
 */

export const HELPER_NAME = "nanoMuse Computer Use";
export const HELPER_BUNDLE_ID = "io.github.nanomuse.desktop.computer-use";
/** The permission text when the helper is the one that needs the switch (no app restart involved). */
export const HELPER_SCREEN_PERMISSION_TEXT = "macOS: switch on nanoMuse Computer Use under System Settings → Privacy & Security → Screen Recording. The helper restarts by itself; the app does not need to.";

export type HelperScreenState = "granted" | "denied" | "unknown";

export interface HelperResponsibleApp {
  pid?: number;
  name: string;
  bundleId?: string;
  path?: string;
}

export interface HelperStatus {
  screen: HelperScreenState;
  /** Why the screen is `unknown` or `denied` beyond the preflight (ScreenCaptureKit's words), "" otherwise. */
  screenDetail?: string;
  /** TCC preflight (`CGPreflightScreenCaptureAccess`) independent of ScreenCaptureKit's live probe. */
  screenPreflight?: boolean;
  /** Whether ScreenCaptureKit's live probe succeeded in this process. */
  screenLive?: boolean;
  /** True when TCC preflight is ON while ScreenCaptureKit still refuses — helper must restart to pick up the grant. */
  screenNeedsRestart?: boolean;
  /** What takes the picture in this helper: "ScreenCaptureKit" (macOS 14+) or "CoreGraphics". */
  capture?: string;
  accessibility: boolean;
  /** `AXIsProcessTrusted()` independently of `CGPreflightPostEventAccess()`. */
  axTrusted?: boolean;
  /** `CGPreflightPostEventAccess()` independently of `AXIsProcessTrusted()`. */
  postEvent?: boolean;
  /** True when `AXIsProcessTrusted()` is ON while `CGPreflightPostEventAccess()` is still cached OFF until restart. */
  accessibilityNeedsRestart?: boolean;
  /** True when macOS lock screen / screensaver is active. */
  sessionLocked?: boolean;
  /** True when the helper bundle is ad-hoc signed (local dev build whose TCC entry can go stale after rebuilds). */
  adhocSigned?: boolean;
  /** Hex CDHash of the running helper binary, for diagnostics and stale-TCC detection. */
  cdhash?: string;
  /** Bundle path reported by the running helper (`Bundle.main.bundlePath`). */
  bundlePath?: string;
  /** The application macOS attributes TCC grants to (`responsibility_get_pid_responsible_for_pid`). */
  responsibleApp?: HelperResponsibleApp;
  /** Whether this helper supports background `/window/execute`, `/window/show`, `/window/ax`. */
  supportsWindowInput?: boolean;
  /** Whether private SkyLight window-local event routing symbols resolved on this macOS version. */
  supportsSkylightRouting?: boolean;
  pid?: number;
  version?: string;
  display?: { width: number; height: number; scale: number };
}

/** One window on screen as the helper lists it (`GET /windows`); the runtime's window mode reads this shape. */
export interface HelperWindow {
  id: number;
  pid: number;
  app: string;
  bundle_id: string;
  title: string;
  /** Points, top-left origin: x, y, width, height. */
  bounds: [number, number, number, number];
  layer: number;
  on_screen: boolean;
}

export interface HelperWindowRequest {
  id: number;
  max_pixels?: number;
  format?: "png" | "jpeg";
  quality?: number;
  include_ax?: boolean;
}

export interface HelperWindowShot {
  base64: string;
  mime: "image/png" | "image/jpeg";
  width: number;
  height: number;
  /** The window's frame in points, so a pixel of the picture maps to a point on the screen. */
  window: { id: number; x: number; y: number; width: number; height: number };
  scale: number;
  /** Optional compact accessibility nodes in window-picture pixel coordinates. */
  nodes?: Array<Record<string, unknown>>;
}

export interface HelperActiveWindow {
  pid: number;
  app: string;
  bundle_id: string;
  title: string;
  window_id?: number;
}

export interface HelperWindowExecuteRequest {
  id: number;
  pid?: number;
  action: string;
  x?: number;
  y?: number;
  x2?: number;
  y2?: number;
  dy?: number;
  dx?: number;
  text?: string;
  clear?: boolean;
  submit?: boolean;
  paste?: boolean;
  keys?: string[];
  use_ax?: boolean;
  coord_space?: "local" | "screen";
  expected_bounds?: [number, number, number, number];
  seconds?: number;
}

export interface HelperWindowExecuteResult {
  ok: true;
  note: string;
  method?: string;
}

export interface HelperScreenshotRequest {
  width?: number;
  height?: number;
  max_pixels?: number;
  format?: "png" | "jpeg";
  quality?: number;
}

export interface HelperScreenshot {
  base64: string;
  mime: "image/png" | "image/jpeg";
  width: number;
  height: number;
  screen: { width: number; height: number };
  scale: number;
  active_window?: HelperActiveWindow;
}

export interface MacHelperOptions {
  /** The .app bundle; undefined or missing → the helper is off and every call falls back. */
  appPath: string | undefined;
  /** Where the token and port files live (made 0700). */
  dataDir: string;
  /**
   * Optional standalone directory outside any enclosing `.app/Contents/` bundle (e.g.
   * `~/.nanomuse/computer-use`) where a nested helper bundle is staged before launching.
   * On macOS 15/26/27, `tccd` walks up from `Outer.app/Contents/Helpers/Helper.app` and
   * re-attributes `kTCCServiceScreenCapture` to the enclosing `Outer.app`, while attributing
   * `kTCCServiceAccessibility` to the helper — causing split-brain Screen Recording failures.
   * Staging to a standalone folder (the same pattern Codex uses at `~/.codex/computer-use/`)
   * ensures `tccd` attributes BOTH Screen Recording and Accessibility to `nanoMuse Computer Use`.
   */
  stageDir?: string;
  /** Override bundle staging (default `stageHelperBundle`). Tests put a fake here. */
  stage?: (sourceAppPath: string, stageDir: string) => StageOutcome;
  log?: (line: string) => void;
  /** The launch; the default is `open -n -g -a <app> --args …`. Tests put a fake here. */
  launch?: (appPath: string, args: string[]) => Promise<void>;
  /** The quarantine check before a launch (default `clearQuarantine`). Tests put a fake here. */
  quarantine?: (appPath: string) => QuarantineOutcome;
  /** Re-register the helper bundle with LaunchServices before `open` (default `registerBundleWithLaunchServices`). */
  register?: (appPath: string) => boolean;
  /** How long to wait for the port file (default 10 s). */
  startTimeoutMs?: number;
  /** How long after a failed start before another is tried (default 30 s). */
  retryAfterMs?: number;
  /** Automatically restart the helper when Screen Recording or Accessibility flips ON while running (default true). */
  autoRestartOnGrantFlip?: boolean;
  /** Minimum cooldown between automatic grant-flip restarts (default 15 s). */
  autoRestartCooldownMs?: number;
  /** Called right before an automatic grant-flip restart starts. */
  onAutoRestart?: (reason: "screen" | "accessibility") => void;
  fetch?: typeof fetch;
}

/** What became of `com.apple.quarantine` on the helper bundle before a launch (`clearQuarantine`). */
export interface QuarantineOutcome {
  /** `none`: the bundle carried no flag; `removed`: it did, and does not now; `kept`: it does, and could not be changed. */
  result: "none" | "removed" | "kept";
  /** For `kept`: the first line of what `xattr` said. */
  detail: string;
}

/** The text of a flag that could not be removed — the one case where the person has to act. */
export const QUARANTINE_KEPT_TEXT = "the helper bundle carries macOS's quarantine flag and it could not be removed; move nanoMuse to the Applications folder and open it again";

/** A path under Gatekeeper's App Translocation: a read-only copy with a random name, different on every launch. */
export function translocated(path: string): boolean {
  return path.includes("/AppTranslocation/");
}

/** True when a helper bundle sits nested inside an enclosing `.app/Contents/` tree. */
export function isNestedInAppBundle(appPath: string): boolean {
  return /\.app\/Contents\//i.test(appPath.replace(/\\/g, "/"));
}

export interface StageOutcome {
  /** Path to launch (`targetApp` when staged, or `sourceAppPath` when unchanged/unneeded). */
  path: string;
  /** `skipped`: already standalone; `reused`: staged copy already matched byte-for-byte; `staged`: copied fresh. */
  status: "skipped" | "reused" | "staged";
}

function bundleFingerprint(bundlePath: string): string | null {
  const execFile = join(bundlePath, "Contents", "MacOS", HELPER_NAME);
  const plistFile = join(bundlePath, "Contents", "Info.plist");
  if (!existsSync(execFile) || !existsSync(plistFile)) return null;
  const hash = createHash("sha256");
  hash.update(readFileSync(execFile));
  hash.update("\0");
  hash.update(readFileSync(plistFile));
  for (const resource of ["_CodeSignature/CodeResources", "Resources/AppIcon.icns"]) {
    const file = join(bundlePath, "Contents", resource);
    if (!existsSync(file)) continue;
    hash.update(resource);
    hash.update(readFileSync(file));
  }
  return hash.digest("hex");
}

/**
 * Copy a nested `nanoMuse Computer Use.app` (inside `nanoMuse.app/Contents/Helpers/`) into a
 * standalone directory (`stageDir`) using macOS `ditto` so Mach-O signatures, symlinks, and
 * permissions are preserved. Skips overwriting when the already-staged copy matches byte-for-byte
 * so macOS TCC grants stay untouched across desktop updates that did not change the helper binary.
 */
export function stageHelperBundle(
  sourceAppPath: string,
  stageDir: string,
  run: typeof spawnSync = spawnSync,
  platform: NodeJS.Platform = process.platform,
): StageOutcome {
  if (platform !== "darwin" || !stageDir || !isNestedInAppBundle(sourceAppPath)) {
    return { path: sourceAppPath, status: "skipped" };
  }
  const sourceHash = bundleFingerprint(sourceAppPath);
  if (!sourceHash) return { path: sourceAppPath, status: "skipped" };
  const targetApp = join(stageDir, `${HELPER_NAME}.app`);
  const existingHash = bundleFingerprint(targetApp);
  if (existingHash && existingHash === sourceHash) {
    return { path: targetApp, status: "reused" };
  }
  mkdirSync(stageDir, { recursive: true, mode: 0o755 });
  const stagingApp = join(stageDir, `.${HELPER_NAME}.app.staging-${process.pid}-${Date.now()}`);
  const backupApp = join(stageDir, `.${HELPER_NAME}.app.old-${process.pid}-${Date.now()}`);
  rmSync(stagingApp, { recursive: true, force: true });
  const copy = run("/usr/bin/ditto", [sourceAppPath, stagingApp], { encoding: "utf8", timeout: 15_000 });
  if (copy.error || copy.status !== 0) {
    rmSync(stagingApp, { recursive: true, force: true });
    const detail = (copy.error?.message ?? copy.stderr ?? "").toString().trim();
    throw new Error(`could not stage ${HELPER_NAME}.app to ${stageDir}${detail ? ` (${detail})` : ""}`);
  }
  try {
    if (bundleFingerprint(stagingApp) !== sourceHash) throw new Error(`The staged copy of ${HELPER_NAME} does not match the installed app.`);
    if (existsSync(targetApp)) renameSync(targetApp, backupApp);
    renameSync(stagingApp, targetApp);
    rmSync(backupApp, { recursive: true, force: true });
  } catch (exc) {
    if (!existsSync(targetApp) && existsSync(backupApp)) {
      try { renameSync(backupApp, targetApp); } catch { /* best-effort rollback */ }
    }
    rmSync(stagingApp, { recursive: true, force: true });
    throw exc;
  }
  return { path: targetApp, status: "staged" };
}

/**
 * The quarantine flag on the helper, removed before the first launch — from the helper alone.
 *
 * An app copied out of a downloaded disk image carries `com.apple.quarantine` on every file,
 * the helper included. The person settles the app's own flag by opening it (Gatekeeper's
 * dialog, *Open Anyway*); nothing settles the helper's, which LaunchServices starts as a
 * bundle of its own. Quarantined and unapproved, it starts from a translocated copy
 * (`/private/var/folders/…/AppTranslocation/<random>/d/…`): a path that is different each
 * launch, which is how the 0.1.38 helper could run, hold Accessibility and still have no row
 * in the Screen Recording pane — and on a fresh install Gatekeeper's own dialog comes up for
 * the helper too, with the port file never written. `xattr -dr` on the bundle takes the flag
 * off (the bundle is the person's copy in Applications, writable); a flag that stays — the app
 * run from the disk image or from Downloads, a read-only install — is reported, and the
 * caller says what to do.
 */
export function clearQuarantine(appPath: string, run: typeof spawnSync = spawnSync, platform: NodeJS.Platform = process.platform): QuarantineOutcome {
  if (platform !== "darwin") return { result: "none", detail: "" };
  const flagged = () => {
    const probe = run("xattr", ["-p", "com.apple.quarantine", appPath], { encoding: "utf8" });
    return !probe.error && probe.status === 0;
  };
  if (!flagged()) return { result: "none", detail: "" };
  const strip = run("xattr", ["-dr", "com.apple.quarantine", appPath], { encoding: "utf8" });
  if (!flagged()) return { result: "removed", detail: "" };
  const said = (strip.error?.message ?? strip.stderr ?? "").toString().trim().split("\n")[0] ?? "";
  return { result: "kept", detail: said };
}

export class MacHelperError extends Error {
  constructor(
    message: string,
    readonly status = 500,
    readonly code = "",
  ) {
    super(message);
    this.name = "MacHelperError";
  }
}

const sleep = (ms: number) => new Promise<void>((r) => setTimeout(r, ms));

/** `open -n -g -a <app> --args …`: LaunchServices starts it, so TCC attributes it to the helper, not to us. */
function openApp(appPath: string, args: string[]): Promise<void> {
  return new Promise((resolve, reject) => {
    const child = spawn("open", ["-n", "-g", "-a", appPath, "--args", ...args], { stdio: "ignore" });
    child.once("error", reject);
    child.once("exit", (code) => (code === 0 ? resolve() : reject(new Error(`open exited with ${code}`))));
  });
}

/**
 * Where the helper bundle is: `NANOMUSE_COMPUTER_USE_APP` when set; inside the packaged app at
 * Contents/Helpers; in development, what mac/computer-use/build.sh built.
 */
export function defaultHelperPath(execPath: string, packaged: boolean, projectDir: string, env: NodeJS.ProcessEnv = process.env): string {
  if (env.NANOMUSE_COMPUTER_USE_APP) return env.NANOMUSE_COMPUTER_USE_APP;
  if (packaged) return join(execPath, "..", "..", "Helpers", `${HELPER_NAME}.app`);
  return join(projectDir, "mac", "computer-use", "build", `${HELPER_NAME}.app`);
}

/** The glow's words for an action the helper carries out (the operator's own wording, operator.ts). */
export function describeAction(action: { action: string; dy?: number; text?: string; keys?: string[]; seconds?: number }): string {
  switch (action.action) {
    case "move":
    case "hover":
      return "move";
    case "click":
    case "left_click":
      return "click";
    case "double_click":
    case "left_double":
      return "double click";
    case "right_click":
    case "right_single":
      return "right click";
    case "middle_click":
      return "middle click";
    case "drag":
    case "left_click_drag":
      return "drag";
    case "scroll":
      return (typeof action.dy === "number" ? action.dy : 300) >= 0 ? "scroll down" : "scroll up";
    case "type": {
      const text = String(action.text ?? "").replace(/\\n$/, "").replace(/\n$/, "");
      return `typing “${text.length > 40 ? `${text.slice(0, 40)}…` : text}”`;
    }
    case "key":
    case "hotkey":
      return `keys ${(Array.isArray(action.keys) ? action.keys : []).map(String).join(" + ")}`;
    case "wait": {
      const seconds = typeof action.seconds === "number" && Number.isFinite(action.seconds) ? Math.max(0.2, Math.min(10, action.seconds)) : 1;
      return `waiting ${seconds} s`;
    }
    default:
      return action.action;
  }
}

export class MacHelper {
  private base: string | null = null;
  private token = "";
  private activeAppPath: string | undefined = undefined;
  private starting: Promise<boolean> | null = null;
  private restarting: Promise<boolean> | null = null;
  private stopping: Promise<void> | null = null;
  private lastStatus: HelperStatus | null = null;
  /** The last status of any process of the helper, kept across a restart (see `lastKnownStatus`). */
  private knownStatus: HelperStatus | null = null;
  private lastFailure = "";
  private lastFailureAt = 0;
  private statusTimer: NodeJS.Timeout | null = null;
  private pendingStatus: Promise<HelperStatus> | null = null;
  private callsInFlight = 0;
  private readonly retried = { screen: false, accessibility: false };
  private readonly lastAutoRestartAt = { screen: 0, accessibility: 0 };

  constructor(private readonly options: MacHelperOptions) {}

  private log(line: string): void {
    this.options.log?.(`helper: ${line}`);
  }

  /** Whether there is a bundle to launch at all. */
  present(): boolean {
    return Boolean(this.options.appPath && existsSync(this.options.appPath));
  }

  /** Active `.app` bundle path (prefers the standalone staged copy when present). */
  appPath(): string | undefined {
    return this.activeAppPath ?? this.options.appPath;
  }

  /** Started and answering as of the last call. */
  running(): boolean {
    return this.base !== null;
  }

  /**
   * Between two processes: a start or a restart under way. Readers that would otherwise take
   * "not running" for "the helper is not in use" (and name the app's own rows, or restart the
   * whole app) wait this out instead.
   */
  busy(): boolean {
    return this.starting !== null || this.restarting !== null || this.stopping !== null;
  }

  /** Why the helper is not in use ("" when it is). */
  failure(): string {
    return this.base ? "" : this.lastFailure || (this.present() ? "not started" : "no helper bundle");
  }

  /** A start was tried and failed, and nothing has succeeded since (the operator refuses with `failure()` meanwhile). */
  failedToStart(): boolean {
    return this.base === null && this.lastFailureAt > 0;
  }

  /** The last `/status` the helper gave (for callers that cannot wait); null before the first. */
  cachedStatus(): HelperStatus | null {
    return this.base ? this.lastStatus : null;
  }

  /** The last status any process of the helper gave, restart or not; null before the first ever. */
  lastKnownStatus(): HelperStatus | null {
    return this.knownStatus;
  }

  /**
   * Running, or started now. False when there is no bundle, or when it failed to start — in
   * which case the next try waits `retryAfterMs`, so a broken helper does not stall every
   * screenshot. With a bundle present the operator refuses on false, with `failure()` as the
   * reason; only without a bundle at all does it use the Electron path.
   */
  ready(): Promise<boolean> {
    if (this.restarting) return this.restarting;
    if (this.stopping) return this.stopping.then(() => this.ready());
    // The first /status can itself trigger a restart. Do not hand an operator
    // or a permission request the process that is about to exit.
    return this.ensureStarted().then((ok) => this.restarting ?? ok);
  }

  private ensureStarted(): Promise<boolean> {
    if (this.starting) return this.starting;
    if (this.base) return Promise.resolve(true);
    if (!this.present()) return Promise.resolve(false);
    if (this.lastFailureAt && Date.now() - this.lastFailureAt < (this.options.retryAfterMs ?? 30_000)) return Promise.resolve(false);
    this.starting = this.start().finally(() => {
      this.starting = null;
    });
    return this.starting;
  }

  private async start(): Promise<boolean> {
    const sourceAppPath = this.options.appPath;
    if (!sourceAppPath || !existsSync(sourceAppPath)) return false;
    const dir = this.options.dataDir;
    const tokenFile = join(dir, "token");
    const portFile = join(dir, "port");
    try {
      mkdirSync(dir, { recursive: true, mode: 0o700 });
      await this.quitStale(portFile, tokenFile);
      let appPath = sourceAppPath;
      if (this.options.stageDir) {
        const staged = (this.options.stage ?? stageHelperBundle)(sourceAppPath, this.options.stageDir);
        appPath = staged.path;
        if (staged.status === "staged") {
          this.log(`staged standalone helper bundle at ${appPath}`);
        }
      }
      this.activeAppPath = appPath;
      // the app itself under App Translocation: when not staged to a standalone path, the
      // helper inside it is read-only and quarantined too, and would start translocated in turn
      if (translocated(appPath)) throw new Error("nanoMuse is running from a temporary copy macOS made of it (App Translocation); move it to the Applications folder and open it again");
      const quarantine = (this.options.quarantine ?? clearQuarantine)(appPath);
      if (quarantine.result === "removed") this.log("removed the quarantine flag from the bundled helper, so macOS starts it in place and the privacy panes list it");
      else if (quarantine.result === "kept") throw new Error(`${QUARANTINE_KEPT_TEXT}${quarantine.detail ? ` (${quarantine.detail})` : ""}`);
      (this.options.register ?? registerBundleWithLaunchServices)(appPath);
      rmSync(portFile, { force: true });
      const token = randomBytes(24).toString("hex");
      writeFileSync(tokenFile, token, { mode: 0o600 });
      const launch = this.options.launch ?? openApp;
      await launch(appPath, ["--token-file", tokenFile, "--port-file", portFile, "--parent-pid", String(process.pid)]);
      const deadline = Date.now() + (this.options.startTimeoutMs ?? 10_000);
      let port = 0;
      while (Date.now() < deadline) {
        port = this.readPort(portFile);
        if (port) break;
        await sleep(100);
      }
      if (!port) throw new Error(`no port after ${Math.round((this.options.startTimeoutMs ?? 10_000) / 1000)} s`);
      this.base = `http://127.0.0.1:${port}`;
      this.token = token;
      // the token file stays (0600, in the app's own data dir) until stop(): a shell that
      // dies without /quit leaves it for the next launch's quitStale()
      const status = await this.status();
      this.log(`${HELPER_NAME} ${status.version ?? "?"} (pid ${status.pid ?? "?"}) at ${this.base} — screen ${status.screen}${status.screenDetail ? ` (${status.screenDetail})` : ""}, accessibility ${status.accessibility}, capture ${status.capture ?? "?"}`);
      this.lastFailure = "";
      this.lastFailureAt = 0;
      this.watchStatus();
      return true;
    } catch (exc) {
      this.disconnect();
      this.lastFailure = String((exc as Error).message ?? exc);
      this.lastFailureAt = Date.now();
      this.log(`${HELPER_NAME} did not start (${this.lastFailure}) — screenshots and actions are refused with this reason until it does`);
      return false;
    }
  }

  private readPort(portFile: string): number {
    if (!existsSync(portFile)) return 0;
    try {
      const parsed = JSON.parse(readFileSync(portFile, "utf8")) as { port?: unknown };
      return typeof parsed.port === "number" && parsed.port > 0 ? parsed.port : 0;
    } catch {
      return 0;
    }
  }

  /** A helper left from a shell that died without `/quit`: ask it to go, if its token is still around. */
  private async quitStale(portFile: string, tokenFile: string): Promise<void> {
    const port = this.readPort(portFile);
    if (!port || !existsSync(tokenFile)) return;
    try {
      const token = readFileSync(tokenFile, "utf8").trim();
      const doFetch = this.options.fetch ?? fetch;
      await doFetch(`http://127.0.0.1:${port}/quit`, { method: "POST", headers: { authorization: `Bearer ${token}` }, signal: AbortSignal.timeout(1500) });
      await sleep(300);
    } catch {
      /* gone already, or someone else's port */
    }
  }

  private disconnect(): void {
    if (this.statusTimer) clearInterval(this.statusTimer);
    this.statusTimer = null;
    this.base = null;
    this.token = "";
    this.lastStatus = null;
    this.pendingStatus = null;
    this.callsInFlight = 0;
  }

  /** The Swift server handles requests serially. Don't queue probes behind an active operation. */
  private watchStatus(): void {
    if (this.statusTimer) clearInterval(this.statusTimer);
    this.statusTimer = setInterval(() => {
      if (this.callsInFlight) return;
      void this.status().catch(() => undefined);
    }, 2000);
    this.statusTimer.unref?.();
  }

  private async call<T>(method: "GET" | "POST", path: string, body?: unknown, timeoutMs = 15_000): Promise<T> {
    if (!this.base) throw new MacHelperError("the helper is not running", 503, "not_running");
    const base = this.base;
    const token = this.token;
    const current = () => this.base === base && this.token === token;
    const doFetch = this.options.fetch ?? fetch;
    const signal = AbortSignal.timeout(timeoutMs);
    let res: Response | undefined;
    let json: Record<string, unknown>;
    this.callsInFlight += 1;
    try {
      res = await doFetch(base + path, {
        method,
        headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
        signal,
      });
      json = await res.json() as Record<string, unknown>;
    } catch (exc) {
      // A deadline only expires this request. The helper may still be finishing a click or
      // capture, so keep its connection and never replay an action with an unknown result.
      if (current() && (signal.aborted || (exc as Error)?.name === "TimeoutError")) {
        throw new MacHelperError(`${method} ${path} timed out after ${timeoutMs / 1000} s`, 504, "timeout");
      }
      if (current() && res && exc instanceof SyntaxError) {
        throw new MacHelperError("invalid helper response", res.ok ? 502 : res.status, "invalid_response");
      }
      // An old process can fail after its replacement is ready. Only retire the process
      // this request belonged to; its failure must not disconnect the replacement.
      if (current()) {
        this.log(`${method} ${path}: ${String((exc as Error).message ?? exc)}; treating the helper as gone`);
        this.disconnect();
      }
      throw new MacHelperError("the helper is not answering", 503, "not_running");
    } finally {
      if (current()) this.callsInFlight -= 1;
    }
    // Also reject a late success, including one whose JSON body arrived after the restart,
    // so status() and request() cannot replace the new process's permission cache.
    if (!current()) throw new MacHelperError("the helper restarted before the request completed", 503, "not_running");
    if (!res.ok) throw new MacHelperError(String(json.message ?? json.error ?? `HTTP ${res.status}`), res.status, String(json.error ?? ""));
    return json as T;
  }

  private parseStatus(raw: Record<string, unknown>): HelperStatus {
    // LaunchServices may know multiple installed copies. Never present a grant from
    // another bundle as belonging to the copy we registered and launched.
    if (typeof raw.bundle_path === "string" && raw.bundle_path && this.activeAppPath &&
        raw.bundle_path !== this.activeAppPath && realpathSync.native(raw.bundle_path) !== realpathSync.native(this.activeAppPath)) {
      throw new MacHelperError(`macOS started a different copy of ${HELPER_NAME}. Quit other copies and retry.`, 503, "wrong_bundle");
    }
    const screen = raw.screen === "granted" || raw.screen === "denied" ? raw.screen : "unknown";
    const display = raw.display && typeof raw.display === "object" ? (raw.display as HelperStatus["display"]) : undefined;
    let responsibleApp: HelperResponsibleApp | undefined;
    if (raw.responsible_app && typeof raw.responsible_app === "object") {
      const ra = raw.responsible_app as Record<string, unknown>;
      if (typeof ra.name === "string" && ra.name) {
        responsibleApp = {
          name: ra.name,
          ...(typeof ra.pid === "number" ? { pid: ra.pid } : {}),
          ...(typeof ra.bundle_id === "string" && ra.bundle_id ? { bundleId: ra.bundle_id } : {}),
          ...(typeof ra.path === "string" && ra.path ? { path: ra.path } : {}),
        };
      }
    }
    return {
      screen,
      ...(typeof raw.screen_detail === "string" && raw.screen_detail ? { screenDetail: raw.screen_detail } : {}),
      ...(typeof raw.screen_preflight === "boolean" ? { screenPreflight: raw.screen_preflight } : {}),
      ...(typeof raw.screen_live === "boolean" ? { screenLive: raw.screen_live } : {}),
      ...(typeof raw.screen_needs_restart === "boolean" ? { screenNeedsRestart: raw.screen_needs_restart } : {}),
      ...(typeof raw.capture === "string" ? { capture: raw.capture } : {}),
      accessibility: raw.accessibility === true,
      ...(typeof raw.ax_trusted === "boolean" ? { axTrusted: raw.ax_trusted } : {}),
      ...(typeof raw.post_event === "boolean" ? { postEvent: raw.post_event } : {}),
      ...(typeof raw.accessibility_needs_restart === "boolean" ? { accessibilityNeedsRestart: raw.accessibility_needs_restart } : {}),
      ...(typeof raw.session_locked === "boolean" ? { sessionLocked: raw.session_locked } : {}),
      ...(typeof raw.adhoc_signed === "boolean" ? { adhocSigned: raw.adhoc_signed } : {}),
      ...(typeof raw.cdhash === "string" && raw.cdhash ? { cdhash: raw.cdhash } : {}),
      ...(typeof raw.bundle_path === "string" && raw.bundle_path ? { bundlePath: raw.bundle_path } : {}),
      ...(responsibleApp ? { responsibleApp } : {}),
      ...(typeof raw.supports_window_input === "boolean" ? { supportsWindowInput: raw.supports_window_input } : {}),
      ...(typeof raw.supports_skylight_routing === "boolean" ? { supportsSkylightRouting: raw.supports_skylight_routing } : {}),
      ...(typeof raw.pid === "number" ? { pid: raw.pid } : {}),
      ...(typeof raw.version === "string" ? { version: raw.version } : {}),
      ...(display ? { display } : {}),
    };
  }

  /** One fresh process per newly enabled permission. A persistent mismatch needs an
   * explicit request, not another restart every time the Settings page polls. */
  private maybeAutoRestart(status: HelperStatus): void {
    if (status.screen === "granted" || status.screenPreflight === false) this.retried.screen = false;
    if (status.accessibility || status.axTrusted === false) this.retried.accessibility = false;
    this.restartForGrant(status.screenNeedsRestart === true, status.accessibilityNeedsRestart === true);
  }

  /** Live probes and the TCC fallback share one restart budget. Never interrupt an action. */
  restartForGrant(screen: boolean, accessibility: boolean): void {
    if (this.options.autoRestartOnGrantFlip === false || this.restarting || this.stopping || this.callsInFlight) return;
    const status = this.cachedStatus();
    if (!status) return;
    const now = Date.now();
    const cooldown = this.options.autoRestartCooldownMs ?? 15_000;
    const eligible = (kind: "screen" | "accessibility") =>
      !this.retried[kind] && now - this.lastAutoRestartAt[kind] >= cooldown;
    const retryScreen = screen && status.screen === "denied" && eligible("screen");
    const retryInput = accessibility && !status.accessibility && eligible("accessibility");
    if (!retryScreen && !retryInput) return;
    if (retryScreen) {
      this.retried.screen = true;
      this.lastAutoRestartAt.screen = now;
    }
    if (retryInput) {
      this.retried.accessibility = true;
      this.lastAutoRestartAt.accessibility = now;
    }
    const reason = retryScreen ? "screen" : "accessibility";
    this.log(`${reason} grant changed while running, restarting helper`);
    this.options.onAutoRestart?.(reason);
    void this.restart().catch(() => undefined);
  }

  status(): Promise<HelperStatus> {
    if (this.pendingStatus) return this.pendingStatus;
    const pending = this.readStatus().finally(() => {
      if (this.pendingStatus === pending) this.pendingStatus = null;
    });
    this.pendingStatus = pending;
    return pending;
  }

  private async readStatus(): Promise<HelperStatus> {
    const token = this.token;
    const previous = this.lastStatus;
    const raw = await this.call<Record<string, unknown>>("GET", "/status");
    if (token !== this.token) throw new MacHelperError("the helper restarted before the status arrived", 503, "not_running");
    // A permission request may already have supplied a newer answer than this probe.
    if (this.lastStatus && this.lastStatus !== previous) return this.lastStatus;
    const status = this.parseStatus(raw);
    this.lastStatus = status;
    this.knownStatus = status;
    this.maybeAutoRestart(status);
    return status;
  }

  /** The system's dialog for one permission (and the pane, when asked); the status afterwards. */
  async request(what: "screen" | "accessibility", pane = false): Promise<HelperStatus> {
    const token = this.token;
    const raw = await this.call<Record<string, unknown>>("POST", "/request", { what, pane });
    if (token !== this.token) throw new MacHelperError("the helper restarted before the permission response arrived", 503, "not_running");
    const status = this.parseStatus(raw);
    this.lastStatus = { ...(this.lastStatus ?? {}), ...status };
    this.knownStatus = this.lastStatus;
    this.maybeAutoRestart(this.lastStatus);
    return status;
  }

  screenshot(req: HelperScreenshotRequest = {}): Promise<HelperScreenshot> {
    return this.call<HelperScreenshot>("POST", "/screenshot", req, 20_000);
  }

  /** The windows on screen, front to back (for the runtime's window mode). */
  async windows(): Promise<HelperWindow[]> {
    const raw = await this.call<{ windows?: unknown }>("GET", "/windows", undefined, 20_000);
    return Array.isArray(raw.windows) ? (raw.windows as HelperWindow[]) : [];
  }

  /** One window's own pixels and its frame (`POST /window`); 404 `no_window` when it is gone. */
  window(req: HelperWindowRequest): Promise<HelperWindowShot> {
    return this.call<HelperWindowShot>("POST", "/window", req, 20_000);
  }

  /** Background window-targeted action (`POST /window/execute`): AX-first + SkyLight PID routing. */
  windowExecute(req: HelperWindowExecuteRequest): Promise<HelperWindowExecuteResult> {
    return this.call<HelperWindowExecuteResult>("POST", "/window/execute", req, 30_000);
  }

  /** Restore a hidden/minimized window in the background without activating (`POST /window/show`). */
  windowShow(id: number, pid?: number): Promise<HelperWindowExecuteResult> {
    return this.call<HelperWindowExecuteResult>("POST", "/window/show", pid ? { id, pid } : { id }, 15_000);
  }

  /** Compact accessibility element tree for one window (`POST /window/ax`). */
  windowAx(req: { id: number; width?: number; height?: number; max_nodes?: number }): Promise<{ id: number; nodes: Array<Record<string, unknown>> }> {
    return this.call<{ id: number; nodes: Array<Record<string, unknown>> }>("POST", "/window/ax", req, 15_000);
  }

  execute(action: Record<string, unknown> & { action: string }): Promise<{ ok: true; note: string }> {
    return this.call<{ ok: true; note: string }>("POST", "/execute", action, 30_000);
  }

  /**
   * `/quit`, then a fresh launch: what a Screen Recording grant needs (it reaches new processes
   * only). Two restarts asked for at once are one — the second caller gets the first's promise.
   * In 0.1.38 a second click on the restart button landed while the helper was between
   * processes, read as "not in use", and relaunched the whole app twice.
   */
  restart(): Promise<boolean> {
    if (this.restarting) return this.restarting;
    this.restarting = (async () => {
      this.log("restarting");
      // Wait for an in-flight launch, then quit that process. Calling ready() here
      // would reuse this restart promise rather than start the replacement.
      await this.stopCurrent();
      this.lastFailureAt = 0;
      return this.ensureStarted();
    })().finally(() => {
      this.restarting = null;
    });
    return this.restarting;
  }

  /** `/quit`; finish a pending restart or launch so it cannot outlive the stop. */
  stop(): Promise<void> {
    if (this.restarting) return this.restarting.then(() => this.stopCurrent());
    return this.stopCurrent();
  }

  private stopCurrent(): Promise<void> {
    if (this.stopping) return this.stopping;
    this.stopping = (async () => {
      if (this.starting) await this.starting;
      const base = this.base;
      const token = this.token;
      // Invalidate pending calls before waiting for /quit. ready() waits for this stop,
      // and old replies cannot put their permissions back into the cache.
      this.disconnect();
      if (base) {
        try {
          const doFetch = this.options.fetch ?? fetch;
          await doFetch(base + "/quit", {
            method: "POST",
            headers: { authorization: `Bearer ${token}` },
            signal: AbortSignal.timeout(2000),
          });
        } catch {
          /* already gone */
        }
      } else {
        // A launch whose status probe failed may still have a live process on disk.
        await this.quitStale(join(this.options.dataDir, "port"), join(this.options.dataDir, "token"));
      }
      rmSync(join(this.options.dataDir, "port"), { force: true });
      rmSync(join(this.options.dataDir, "token"), { force: true });
    })().finally(() => {
      this.stopping = null;
    });
    return this.stopping;
  }
}
