import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { join } from "node:path";

/** The helper bundle id that owns Screen Recording and Accessibility grants. */
export const HELPER_TCC_BUNDLE_ID = "io.github.nanomuse.desktop.computer-use";
/** The outer Electron app bundle id (often granted by mistake when users browse via `+` in System Settings). */
export const MAIN_APP_BUNDLE_ID = "io.github.nanomuse.desktop";

export const LSREGISTER_PATH =
  "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister";

export type TccService = "Accessibility" | "ScreenCapture";
export type TccGrantState = "granted" | "denied" | "unknown";

export interface TccSnapshot {
  helperAccessibility: TccGrantState;
  helperScreen: TccGrantState;
  mainAccessibility: TccGrantState;
  mainScreen: TccGrantState;
}

export interface MacPermissionDiagnostics {
  /** TCC lists Accessibility as granted for the helper, yet the running helper is not trusted (stale ad-hoc CDHash). */
  staleAccessibility: boolean;
  /** TCC lists ScreenCapture as granted for the helper, yet a freshly started helper still sees screen denied (stale ad-hoc CDHash). */
  staleScreen: boolean;
  /** TCC lists ScreenCapture as granted while the running helper still reports screen denied (may need one restart to take effect). */
  screenTccGrantedWhileRunning: boolean;
  accessibilityTccGrantedWhileRunning: boolean;
  /** The user enabled the outer `nanoMuse` app in System Settings while `nanoMuse Computer Use` itself is not enabled. */
  mainAppGrantedOnly: {
    accessibility: boolean;
    screen: boolean;
  };
  /** Raw official `tccutil list` answers (`unknown` on macOS releases without `tccutil list`). */
  tcc: TccSnapshot;
}

export interface DiagnoseInput {
  helperAccessibility: boolean;
  helperAccessibilityNeedsRestart?: boolean;
  helperScreen: "granted" | "denied" | "unknown";
  helperScreenNeedsRestart?: boolean;
  /** True when TCC already reported `ScreenCapture = granted` at the moment this helper process started (cannot be a fresh toggle). */
  screenTccGrantedAtStart?: boolean;
  /** Only a previously observed denial proves the switch changed in this process. */
  accessibilityTccGrantedAtStart?: boolean;
  tcc: TccSnapshot;
}

/**
 * Re-register a real `.app` bundle with macOS LaunchServices (`lsregister -f`) so System Settings
 * and `open -a` prefer the active installed copy over stale copies left in DMGs or build folders.
 */
export function registerBundleWithLaunchServices(
  appPath: string,
  run: typeof spawnSync = spawnSync,
  platform: NodeJS.Platform = process.platform,
): boolean {
  if (platform !== "darwin" || !appPath) return false;
  if (!existsSync(join(appPath, "Contents", "Info.plist"))) return false;
  if (!existsSync(LSREGISTER_PATH)) return false;
  const res = run(LSREGISTER_PATH, ["-f", appPath], { encoding: "utf8", timeout: 3000 });
  return !res.error && res.status === 0;
}

/**
 * Query Apple's official `/usr/bin/tccutil list -s <SERVICE> -b <BUNDLE_ID>` (macOS 26/27+).
 * Gracefully returns `"unknown"` on older macOS releases where `tccutil list` is unsupported.
 */
export function queryTccGrant(
  service: TccService,
  bundleId: string,
  run: typeof spawnSync = spawnSync,
  platform: NodeJS.Platform = process.platform,
): TccGrantState {
  if (platform !== "darwin" || !bundleId) return "unknown";
  const res = run("/usr/bin/tccutil", ["list", "-s", service, "-b", bundleId], {
    encoding: "utf8",
    timeout: 1500,
  });
  if (res.error || res.status !== 0) return "unknown";
  const text = String(res.stdout ?? "").trim().toLowerCase();
  if (text === "granted") return "granted";
  if (text === "denied") return "denied";
  return "unknown";
}

/** Read TCC status for both the helper bundle and the outer app bundle (only for missing grants). */
export function readTccSnapshot(
  opts: { checkAccessibility: boolean; checkScreen: boolean },
  run: typeof spawnSync = spawnSync,
  platform: NodeJS.Platform = process.platform,
): TccSnapshot {
  return {
    helperAccessibility: opts.checkAccessibility ? queryTccGrant("Accessibility", HELPER_TCC_BUNDLE_ID, run, platform) : "unknown",
    helperScreen: opts.checkScreen ? queryTccGrant("ScreenCapture", HELPER_TCC_BUNDLE_ID, run, platform) : "unknown",
    mainAccessibility: opts.checkAccessibility ? queryTccGrant("Accessibility", MAIN_APP_BUNDLE_ID, run, platform) : "unknown",
    mainScreen: opts.checkScreen ? queryTccGrant("ScreenCapture", MAIN_APP_BUNDLE_ID, run, platform) : "unknown",
  };
}

/**
 * Diagnose why a macOS helper permission is still refused:
 * - `staleAccessibility` / `staleScreen`: TCC already holds a `granted` row for our helper bundle id
 *   from an earlier ad-hoc build's CDHash, so the switch looks ON while macOS refuses the new binary.
 * - `screenTccGrantedWhileRunning`: Screen Recording flipped ON in TCC while this helper process was
 *   already running (even if `CGPreflightScreenCaptureAccess()` stayed cached `false`), so one helper
 *   restart should activate it.
 * - `mainAppGrantedOnly`: the user turned on `nanoMuse` instead of `nanoMuse Computer Use` (a common
 *   trap because macOS's `+` file picker cannot navigate inside `nanoMuse.app/Contents/Helpers/`).
 */
export function diagnoseMacPermissions(input: DiagnoseInput): MacPermissionDiagnostics {
  const { tcc } = input;
  const accessibilityTccGrantedWhileRunning =
    !input.helperAccessibility && input.accessibilityTccGrantedAtStart === false &&
    tcc.helperAccessibility === "granted";
  const staleAccessibility =
    !accessibilityTccGrantedWhileRunning &&
    !input.helperAccessibility &&
    !input.helperAccessibilityNeedsRestart &&
    tcc.helperAccessibility === "granted";

  // A transient SCK failure is neither a revocation nor a reason to reset TCC.
  const screenStillDenied = input.helperScreen === "denied";
  const screenTccGrantedWhileRunning =
    screenStillDenied &&
    input.screenTccGrantedAtStart === false &&
    tcc.helperScreen === "granted";

  const staleScreen =
    screenStillDenied &&
    !input.helperScreenNeedsRestart &&
    tcc.helperScreen === "granted" &&
    Boolean(input.screenTccGrantedAtStart);

  const mainAppGrantedOnly = {
    accessibility:
      !input.helperAccessibility &&
      tcc.helperAccessibility !== "granted" &&
      tcc.mainAccessibility === "granted",
    screen:
      screenStillDenied &&
      tcc.helperScreen !== "granted" &&
      tcc.mainScreen === "granted",
  };

  return {
    staleAccessibility,
    staleScreen,
    screenTccGrantedWhileRunning,
    accessibilityTccGrantedWhileRunning,
    mainAppGrantedOnly,
    tcc,
  };
}

/** Re-evaluate the live grants at click time. Never clear a working or unconfirmed grant. */
export function missingHelperServices(
  kind: "accessibility" | "screen" | "all",
  status: { accessibility: boolean; screen: string; accessibilityNeedsRestart?: boolean; screenNeedsRestart?: boolean },
): TccService[] {
  const services: TccService[] = [];
  if ((kind === "accessibility" || kind === "all") && !status.accessibility && !status.accessibilityNeedsRestart) services.push("Accessibility");
  if ((kind === "screen" || kind === "all") && status.screen === "denied" && !status.screenNeedsRestart) services.push("ScreenCapture");
  return services;
}

/**
 * Run Apple's official `tccutil reset <SERVICE> io.github.nanomuse.desktop.computer-use`
 * strictly for our own helper bundle id, clearing stale ad-hoc CDHash entries so macOS
 * displays its native consent prompt cleanly for the current binary.
 */
export function resetHelperTcc(
  services: TccService[] = ["Accessibility", "ScreenCapture"],
  run: typeof spawnSync = spawnSync,
  platform: NodeJS.Platform = process.platform,
): { ok: boolean; reset: TccService[]; errors: string[] } {
  const reset: TccService[] = [];
  const errors: string[] = [];
  if (platform !== "darwin") return { ok: true, reset, errors };
  const unique = Array.from(new Set(services));
  for (const service of unique) {
    const res = run("/usr/bin/tccutil", ["reset", service, HELPER_TCC_BUNDLE_ID], {
      encoding: "utf8",
      timeout: 5000,
    });
    if (!res.error && res.status === 0) {
      reset.push(service);
    } else {
      const msg = (res.error?.message || String(res.stderr ?? res.stdout ?? "")).trim() || `exit ${res.status}`;
      errors.push(`${service}: ${msg}`);
    }
  }
  return { ok: errors.length === 0, reset, errors };
}
