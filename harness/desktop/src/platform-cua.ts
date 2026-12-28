/**
 * Cross-platform Windows & Linux CUA environment diagnostics, real app identity probing,
 * Windows UIPI elevation detection, and Electron-based window listing/capture fallback.
 *
 * Kept Electron-free (pure Node + injected dependencies) so unit tests run on any OS.
 */

import { execFile } from "node:child_process";

export interface ActiveWindowInfo {
  pid: number;
  /** Human-facing application name (e.g. "Google Chrome", "Firefox"). */
  app: string;
  /** Canonical OS app identifier (macOS bundle_id, Windows exe like "chrome.exe", Linux WM_CLASS). */
  app_id: string;
  title: string;
  window_id?: number;
  /** Windows only: true when the target foreground window runs elevated while nanoMuse is standard user. */
  uipi_blocked?: boolean;
  /** Windows only: whether the target foreground process is elevated (Administrator). */
  target_elevated?: boolean;
  /** Windows only: whether nanoMuse itself is running elevated (Administrator). */
  self_elevated?: boolean;
}

export interface LinuxEnvironmentDiagnostics {
  session: "x11" | "wayland" | "none";
  display: string;
  waylandDisplay: string;
  xdotool: boolean;
  xprop: boolean;
}

export type ExecFileFn = (
  file: string,
  args: string[],
  options: { timeout: number; windowsHide?: boolean; maxBuffer?: number },
) => Promise<{ stdout: string; stderr: string }>;

function defaultExecFile(
  file: string,
  args: string[],
  options: { timeout: number; windowsHide?: boolean; maxBuffer?: number },
): Promise<{ stdout: string; stderr: string }> {
  return new Promise((resolve, reject) => {
    execFile(file, args, { ...options, encoding: "utf8" }, (err, stdout, stderr) => {
      if (err) reject(err);
      else resolve({ stdout: String(stdout ?? ""), stderr: String(stderr ?? "") });
    });
  });
}

// ---- Windows: Foreground Window + UIPI Elevation Probe ------------------------------------

const WINDOWS_FOREGROUND_PS = `
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class NmWinProbe {
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int max);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
  [DllImport("kernel32.dll", SetLastError = true)] public static extern IntPtr OpenProcess(uint access, bool inherit, uint pid);
  [DllImport("kernel32.dll", SetLastError = true)] public static extern bool CloseHandle(IntPtr h);
  [DllImport("advapi32.dll", SetLastError = true)] public static extern bool OpenProcessToken(IntPtr proc, uint access, out IntPtr token);
  [DllImport("advapi32.dll", SetLastError = true)] public static extern bool GetTokenInformation(IntPtr token, int infoClass, out uint elevation, int size, out int retLen);
  public static int IsElevated(uint pid) {
    IntPtr proc = OpenProcess(0x1000, false, pid);
    if (proc == IntPtr.Zero) return -1;
    try {
      IntPtr tok;
      if (!OpenProcessToken(proc, 0x0008, out tok)) return -1;
      try {
        uint elev = 0; int len = 0;
        if (!GetTokenInformation(tok, 20, out elev, 4, out len)) return -1;
        return elev != 0 ? 1 : 0;
      } finally { CloseHandle(tok); }
    } finally { CloseHandle(proc); }
  }
}
"@
$hwnd = [NmWinProbe]::GetForegroundWindow()
$sb = New-Object System.Text.StringBuilder 512
[void][NmWinProbe]::GetWindowText($hwnd, $sb, 512)
$targetPid = [uint32]0
[void][NmWinProbe]::GetWindowThreadProcessId($hwnd, [ref]$targetPid)
$proc = Get-Process -Id $targetPid -ErrorAction SilentlyContinue
$exe = if ($proc -and $proc.ProcessName) { "$($proc.ProcessName).exe" } else { "" }
$app = if ($proc -and $proc.MainModule -and $proc.MainModule.FileVersionInfo.ProductName) {
  $proc.MainModule.FileVersionInfo.ProductName
} elseif ($proc -and $proc.ProcessName) {
  $proc.ProcessName
} else { "" }
$selfElev = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$tElev = if ($targetPid -gt 0) { [NmWinProbe]::IsElevated($targetPid) } else { 0 }
@{
  pid = [int]$targetPid
  hwnd = [int64]$hwnd
  app = "$app"
  exe = "$exe"
  title = $sb.ToString()
  self_elevated = [bool]$selfElev
  target_elevated = ($tElev -eq 1)
  target_access_denied = ($tElev -eq -1)
} | ConvertTo-Json -Compress
`.trim();

/** Parse the JSON printed by the Windows foreground/UIPI probe. */
export function parseWindowsProbe(stdout: string): ActiveWindowInfo | null {
  const trimmed = stdout.trim();
  if (!trimmed) return null;
  try {
    const raw = JSON.parse(trimmed) as Record<string, unknown>;
    const pid = typeof raw.pid === "number" ? raw.pid : 0;
    const exe = typeof raw.exe === "string" ? raw.exe.trim() : "";
    const app = (typeof raw.app === "string" ? raw.app.trim() : "") || exe.replace(/\.exe$/i, "");
    const title = typeof raw.title === "string" ? raw.title.trim() : "";
    const selfElevated = raw.self_elevated === true;
    const targetElevated = raw.target_elevated === true;
    const accessDenied = raw.target_access_denied === true;
    // Standard user process cannot send UI input to an elevated or inaccessible higher-integrity window (UIPI).
    const uipiBlocked = !selfElevated && (targetElevated || (pid > 0 && accessDenied));
    return {
      pid,
      app: app.slice(0, 80),
      app_id: (exe || app).slice(0, 80),
      title: title.slice(0, 160),
      ...(typeof raw.hwnd === "number" && raw.hwnd > 0 ? { window_id: raw.hwnd } : {}),
      self_elevated: selfElevated,
      target_elevated: targetElevated || accessDenied,
      uipi_blocked: uipiBlocked,
    };
  } catch {
    return null;
  }
}

export function uipiErrorMessage(info: ActiveWindowInfo): string {
  const who = info.app || info.app_id || "the active window";
  return `Windows UIPI blocked input: "${who}" is running as Administrator while nanoMuse is running as a standard user. Run nanoMuse as Administrator, or take over manually for that window.`;
}

/** Probe Windows foreground window & UIPI elevation status with short TTL caching. */
export class PlatformWindowProbe {
  private cached: { at: number; info: ActiveWindowInfo | null } | null = null;
  private inflight: Promise<ActiveWindowInfo | null> | null = null;

  constructor(
    private readonly platform: NodeJS.Platform = process.platform,
    private readonly exec: ExecFileFn = defaultExecFile,
    private readonly ttlMs = 1500,
    private readonly now: () => number = () => Date.now(),
  ) {}

  invalidate(): void {
    this.cached = null;
  }

  async activeWindow(force = false): Promise<ActiveWindowInfo | null> {
    if (this.platform !== "win32" && this.platform !== "linux") return null;
    if (!force && this.cached && this.now() - this.cached.at < this.ttlMs) {
      return this.cached.info;
    }
    if (this.inflight) return this.inflight;
    this.inflight = (this.platform === "win32" ? this.probeWindows() : this.probeLinux())
      .then((info) => {
        this.cached = { at: this.now(), info };
        return info;
      })
      .catch(() => null)
      .finally(() => {
        this.inflight = null;
      });
    return this.inflight;
  }

  private async probeWindows(): Promise<ActiveWindowInfo | null> {
    const { stdout } = await this.exec(
      "powershell.exe",
      ["-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", WINDOWS_FOREGROUND_PS],
      { timeout: 3000, windowsHide: true, maxBuffer: 64 * 1024 },
    );
    return parseWindowsProbe(stdout);
  }

  private async probeLinux(): Promise<ActiveWindowInfo | null> {
    const idRes = await this.exec("xdotool", ["getactivewindow"], { timeout: 1500, maxBuffer: 8 * 1024 });
    const wid = idRes.stdout.trim();
    if (!wid || !/^\d+$/.test(wid)) return null;
    const [nameRes, propRes] = await Promise.all([
      this.exec("xdotool", ["getwindowname", wid], { timeout: 1500, maxBuffer: 16 * 1024 }).catch(() => ({ stdout: "", stderr: "" })),
      this.exec("xprop", ["-id", wid, "WM_CLASS", "_NET_WM_PID"], { timeout: 1500, maxBuffer: 16 * 1024 }).catch(() => ({ stdout: "", stderr: "" })),
    ]);
    return parseLinuxXprop(Number(wid), nameRes.stdout, propRes.stdout);
  }
}

/** Parse `xdotool getwindowname` + `xprop -id <wid> WM_CLASS _NET_WM_PID`. */
export function parseLinuxXprop(windowId: number, titleOut: string, xpropOut: string): ActiveWindowInfo {
  const title = titleOut.trim().slice(0, 160);
  const classLine = xpropOut.split("\n").find((l) => l.startsWith("WM_CLASS")) ?? "";
  const classes = [...classLine.matchAll(/"([^"]+)"/g)].map((m) => m[1]!).filter(Boolean);
  // WM_CLASS carries [instance, class] — class (last) is the canonical app name, instance (first) is lowercase binary id.
  const app = (classes.at(-1) ?? "").slice(0, 80);
  const appId = (classes[0] ?? app).slice(0, 80);
  const pidMatch = /_NET_WM_PID\([^)]*\)\s*=\s*(\d+)/.exec(xpropOut);
  const pid = pidMatch ? Number(pidMatch[1]) : 0;
  return {
    pid,
    app: app || appId,
    app_id: appId || app,
    title,
    window_id: windowId,
  };
}

/** Inspect Linux display & X11 helper tooling availability. */
export async function probeLinuxEnvironment(
  env: NodeJS.ProcessEnv = process.env,
  exec: ExecFileFn = defaultExecFile,
): Promise<LinuxEnvironmentDiagnostics> {
  const type = (env.XDG_SESSION_TYPE ?? "").trim().toLowerCase();
  const display = (env.DISPLAY ?? "").trim();
  const waylandDisplay = (env.WAYLAND_DISPLAY ?? "").trim();
  const session: "x11" | "wayland" | "none" =
    type === "wayland" || (Boolean(waylandDisplay) && !display) ? "wayland" : display ? "x11" : "none";
  const has = async (cmd: string) =>
    exec("which", [cmd], { timeout: 1000, maxBuffer: 4096 })
      .then(({ stdout }) => stdout.trim().length > 0)
      .catch(() => false);
  const [xdotool, xprop] = session === "x11" ? await Promise.all([has("xdotool"), has("xprop")]) : [false, false];
  return { session, display, waylandDisplay, xdotool, xprop };
}

/** Convert an Electron `desktopCapturer` window source ID (`window:<id>:<n>`) into a numeric window id when possible. */
export function parseElectronWindowId(sourceId: string, fallbackIndex: number): number {
  const match = /^window:(\d+):/.exec(sourceId);
  if (match) {
    const parsed = Number(match[1]);
    if (Number.isSafeInteger(parsed) && parsed > 0) return parsed;
  }
  return fallbackIndex + 1;
}
