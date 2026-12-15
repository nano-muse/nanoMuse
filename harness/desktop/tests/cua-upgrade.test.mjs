// Tests for the cross-platform Desktop CUA upgrade:
// 1. macOS permission restart deadlock auto-heal (Screen Recording preflight & Accessibility PostEvent)
// 2. macOS background /window/execute, /window/show, /window/ax & AX nodes through OperatorServer
// 3. Cross-platform foreground mouse auto-yield (UserInputGuard: idle resume, manual resume, abort, bg bypass)
// 4. Windows UIPI elevation probe & Linux xprop/WM_CLASS parsing + non-macOS Electron window listing
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import Module, { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";
import { MacHelper, HELPER_NAME, isNestedInAppBundle, stageHelperBundle } from "../out/mac-helper.js";
import { diagnoseMacPermissions, HELPER_TCC_BUNDLE_ID, MAIN_APP_BUNDLE_ID, queryTccGrant, resetHelperTcc } from "../out/mac-tcc.js";
import { UserInputGuard, UserYieldAbortedError } from "../out/input-yield.js";
import { parseElectronWindowId, parseLinuxXprop, parseWindowsProbe, uipiErrorMessage } from "../out/platform-cua.js";

const roots = [];
const servers = [];
after(() => {
  for (const s of servers) s.close();
  for (const d of roots) rmSync(d, { recursive: true, force: true });
});

function scratch() {
  const dir = mkdtempSync(join(tmpdir(), "nm-cua-upgrade-"));
  roots.push(dir);
  return dir;
}

function fakeBundle(dir) {
  const app = join(dir, `${HELPER_NAME}.app`);
  mkdirSync(app, { recursive: true });
  return app;
}

function fakeImage(width, height) {
  return {
    getSize: () => ({ width, height }),
    isEmpty: () => false,
    toBitmap: () => Buffer.alloc(width * height * 4, 0x80),
    resize: ({ width: w, height: h }) => fakeImage(w, h),
    toPNG: () => Buffer.from("png-win"),
    toJPEG: () => Buffer.from("jpeg-win"),
  };
}

let cursor = { x: 100, y: 100 };
const electronFake = {
  clipboard: { readText: () => "", writeText: () => undefined, readHTML: () => "", write: () => undefined },
  screen: {
    getPrimaryDisplay: () => ({ id: 1, size: { width: 1440, height: 900 }, scaleFactor: 2, bounds: { x: 0, y: 0, width: 1440, height: 900 } }),
    getCursorScreenPoint: () => ({ ...cursor }),
  },
  desktopCapturer: {
    getSources: async ({ types }) => {
      if (types.includes("window")) {
        return [
          { id: "window:1001:0", name: "Visual Studio Code", thumbnail: fakeImage(800, 600) },
          { id: "window:2002:0", name: "Chrome - Docs", thumbnail: fakeImage(1024, 768) },
        ];
      }
      return [{ display_id: "1", thumbnail: fakeImage(1440, 900) }];
    },
  },
  nativeImage: { createFromBitmap: (_buf, { width, height }) => fakeImage(width, height) },
};

const realLoad = Module._load;
Module._load = function (request, ...rest) {
  if (request === "electron") return electronFake;
  return realLoad.call(this, request, ...rest);
};
const require = createRequire(import.meta.url);
const { Operator } = require("../out/operator.js");
const { startOperatorServer } = require("../out/operator-server.js");
const realPlatform = Object.getOwnPropertyDescriptor(process, "platform");

async function onPlatform(platform, fn) {
  Object.defineProperty(process, "platform", { value: platform, configurable: true });
  try {
    return await fn();
  } finally {
    Object.defineProperty(process, "platform", realPlatform);
  }
}

// ---- 1. Permission restart deadlock auto-heal --------------------------------------------

test("MacHelper automatically restarts when Screen Recording preflight flips ON while SCK still refuses", async (t) => {
  const dir = scratch();
  let generation = 0;
  const reasons = [];
  const helper = new MacHelper({
    appPath: fakeBundle(dir),
    dataDir: join(dir, "data"),
    quarantine: () => ({ result: "none", detail: "" }),
    autoRestartCooldownMs: 0,
    onAutoRestart: (reason) => reasons.push(reason),
    launch: async (_app, args) => {
      generation += 1;
      writeFileSync(args[args.indexOf("--port-file") + 1], JSON.stringify({ port: 4000 + generation }));
    },
    fetch: async (url) => {
      if (url.endsWith("/quit")) return Response.json({ ok: true });
      if (generation === 1) {
        return Response.json({
          screen: "denied",
          screen_detail: "ScreenCaptureKit userDeclined (-3801)",
          screen_preflight: true,
          screen_live: false,
          screen_needs_restart: true,
          accessibility: true,
          ax_trusted: true,
          post_event: true,
          accessibility_needs_restart: false,
          adhoc_signed: true,
          responsible_app: { pid: 99, name: "nanoMuse Computer Use", bundle_id: "io.github.nanomuse.desktop.computer-use" },
          supports_window_input: true,
          supports_skylight_routing: true,
          pid: 101,
        });
      }
      return Response.json({
        screen: "granted",
        screen_preflight: true,
        screen_live: true,
        screen_needs_restart: false,
        accessibility: true,
        ax_trusted: true,
        post_event: true,
        accessibility_needs_restart: false,
        supports_window_input: true,
        supports_skylight_routing: true,
        pid: 102,
      });
    },
  });
  t.after(() => helper.stop());
  assert.equal(await helper.ready(), true);
  // Wait a tick for the queued microtask auto-restart to settle
  await new Promise((r) => setTimeout(r, 60));
  assert.deepEqual(reasons, ["screen"]);
  assert.equal(generation, 2);
  assert.equal(helper.cachedStatus().screen, "granted");
  assert.equal(helper.cachedStatus().pid, 102);
  assert.equal(helper.cachedStatus().supportsWindowInput, true);
  assert.equal(helper.cachedStatus().supportsSkylightRouting, true);
});

test("MacHelper automatically restarts when Accessibility is trusted but PostEvent is cached OFF", async (t) => {
  const dir = scratch();
  let generation = 0;
  const reasons = [];
  const helper = new MacHelper({
    appPath: fakeBundle(dir),
    dataDir: join(dir, "data"),
    quarantine: () => ({ result: "none", detail: "" }),
    autoRestartCooldownMs: 0,
    onAutoRestart: (reason) => reasons.push(reason),
    launch: async (_app, args) => {
      generation += 1;
      writeFileSync(args[args.indexOf("--port-file") + 1], JSON.stringify({ port: 4100 + generation }));
    },
    fetch: async (url) => {
      if (url.endsWith("/quit")) return Response.json({ ok: true });
      if (generation === 1) {
        return Response.json({
          screen: "granted",
          accessibility: false,
          ax_trusted: true,
          post_event: false,
          accessibility_needs_restart: true,
          pid: 201,
        });
      }
      return Response.json({
        screen: "granted",
        accessibility: true,
        ax_trusted: true,
        post_event: true,
        accessibility_needs_restart: false,
        pid: 202,
      });
    },
  });
  t.after(() => helper.stop());
  assert.equal(await helper.ready(), true);
  await new Promise((r) => setTimeout(r, 60));
  assert.deepEqual(reasons, ["accessibility"]);
  assert.equal(generation, 2);
  assert.equal(helper.cachedStatus().accessibility, true);
});

test("persistent PostEvent refusal stays actionable, and a later screen grant can still recover", async (t) => {
  const dir = scratch();
  const reasons = [];
  const requests = [];
  let pid = 0;
  const state = {
    screen: "denied", screen_preflight: false, screen_needs_restart: false,
    accessibility: false, ax_trusted: true, post_event: false, accessibility_needs_restart: true,
  };
  const helper = new MacHelper({
    appPath: fakeBundle(dir), dataDir: join(dir, "data"),
    register: () => true, quarantine: () => ({ result: "none", detail: "" }),
    autoRestartCooldownMs: 0, onAutoRestart: (reason) => reasons.push(reason),
    launch: async (_app, args) => {
      pid++;
      writeFileSync(args[args.indexOf("--port-file") + 1], JSON.stringify({ port: 4200 + pid }));
    },
    fetch: async (url, init) => {
      if (url.endsWith("/quit")) return Response.json({ ok: true });
      if (url.endsWith("/request")) requests.push([pid, JSON.parse(init.body).what]);
      return Response.json({ ...state, pid });
    },
  });
  t.after(() => helper.stop());
  assert.equal(await helper.ready(), true);
  assert.equal(helper.busy(), false, "first ready must wait for the replacement");
  await helper.request("accessibility");
  assert.deepEqual(requests, [[2, "accessibility"]]);
  for (let i = 0; i < 4; i++) {
    await helper.status();
    helper.restartForGrant(false, true);
    await helper.ready();
  }
  assert.equal(helper.cachedStatus().accessibility, false);
  assert.deepEqual(reasons, ["accessibility"]);
  Object.assign(state, { screen_preflight: true, screen_needs_restart: true });
  await helper.status();
  await helper.ready();
  assert.deepEqual(reasons, ["accessibility", "screen"]);
  Object.assign(state, { screen: "granted", screen_needs_restart: false, ax_trusted: false, accessibility_needs_restart: false });
  await helper.status();
  helper.restartForGrant(true, false);
  assert.equal(helper.busy(), false, "a working screen grant needs no restart");
  Object.assign(state, { ax_trusted: true, accessibility_needs_restart: true });
  await helper.status();
  await helper.ready();
  assert.deepEqual(reasons, ["accessibility", "screen", "accessibility"], "revoking and granting starts a fresh attempt");
});

// ---- 2. Background /window/execute & OperatorServer routes -------------------------------

test("OperatorServer routes /window/execute, /window/show, /window/ax and /window AX nodes without triggering foreground yield", async (t) => {
  const dir = scratch();
  const seen = [];
  let token = "";
  const launch = async (_app, args) => {
    token = readFileSync(args[args.indexOf("--token-file") + 1], "utf8").trim();
    const server = createServer((req, res) => {
      let body = "";
      req.on("data", (c) => (body += c));
      req.on("end", () => {
        const send = (st, obj) => {
          res.writeHead(st, { "content-type": "application/json", connection: "close" });
          res.end(JSON.stringify(obj));
        };
        if (req.headers.authorization !== `Bearer ${token}`) return send(401, { error: "unauthorized" });
        const json = body ? JSON.parse(body) : {};
        seen.push({ method: req.method, path: req.url, body: json });
        if (req.url === "/status") {
          return send(200, {
            screen: "granted",
            accessibility: true,
            capture: "ScreenCaptureKit",
            supports_window_input: true,
            supports_skylight_routing: true,
            pid: 555,
            version: "1.0.12",
          });
        }
        if (req.url === "/screenshot") {
          return send(200, {
            base64: Buffer.from("shot").toString("base64"),
            mime: "image/jpeg",
            width: 1440,
            height: 900,
            screen: { width: 1440, height: 900 },
            scale: 2,
            active_window: { pid: 500, app: "Safari", bundle_id: "com.apple.Safari", title: "Apple", window_id: 41 },
          });
        }
        if (req.url === "/window") {
          return send(200, {
            base64: Buffer.from("win").toString("base64"),
            mime: "image/png",
            width: 800,
            height: 600,
            window: { id: 41, x: 100, y: 50, width: 800, height: 600 },
            scale: 1,
            nodes: [{ id: "ax-1", class: "AXButton", text: "Search", cx: 120, cy: 40, clickable: true }],
          });
        }
        if (req.url === "/window/execute") return send(200, { ok: true, note: "pressed through accessibility", method: "ax" });
        if (req.url === "/window/show") return send(200, { ok: true, note: "restored window in background", method: "ax" });
        if (req.url === "/window/ax") return send(200, { id: 41, nodes: [{ id: "ax-1", text: "Search" }] });
        if (req.url === "/quit") {
          send(200, { ok: true });
          setTimeout(() => server.close(), 20);
          return;
        }
        send(404, { error: "not_found" });
      });
    });
    servers.push(server);
    await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
    writeFileSync(args[args.indexOf("--port-file") + 1], JSON.stringify({ port: server.address().port }));
  };

  const helper = new MacHelper({
    appPath: fakeBundle(dir),
    dataDir: join(dir, "data"),
    quarantine: () => ({ result: "none", detail: "" }),
    launch,
  });
  const markers = [];
  const yields = [];
  const operator = new Operator({
    helper,
    permissions: () => ({ accessibility: true, screen: true }),
    onAction: (m) => { markers.push(m); },
    onYieldChange: (y) => { yields.push(y); },
    yieldIdleResumeMs: 200,
  });
  const srv = await startOperatorServer(operator);
  t.after(async () => {
    await srv.close();
    await helper.stop();
  });

  const api = async (method, path, body) => {
    const res = await fetch(srv.url + path, {
      method,
      headers: { authorization: `Bearer ${srv.token}`, "content-type": "application/json" },
      body: body ? JSON.stringify(body) : undefined,
    });
    return { status: res.status, body: await res.json() };
  };

  await onPlatform("darwin", async () => {
    const shot = await api("POST", "/screenshot", {});
    assert.equal(shot.status, 200);
    assert.equal(shot.body.active_window.app_id, "com.apple.Safari");

    const info = await api("GET", "/info");
    assert.equal(info.body.helper.supports_window_input, true);
    assert.equal(info.body.helper.supports_skylight_routing, true);

    const win = await api("POST", "/window", { id: 41 });
    assert.equal(win.status, 200);
    assert.equal(win.body.nodes[0].text, "Search");

    // Even if physical cursor jumps wildly across the screen, background /window/execute NEVER yields!
    cursor = { x: 900, y: 700 };
    const exec = await api("POST", "/window/execute", {
      id: 41,
      pid: 500,
      action: "click",
      x: 120,
      y: 40,
      expected_bounds: [100, 50, 800, 600],
    });
    assert.equal(exec.status, 200);
    assert.equal(exec.body.method, "ax");
    assert.equal(yields.length, 0);
    assert.equal(markers.at(-1).background, true);

    const shown = await api("POST", "/window/show", { id: 41 });
    assert.equal(shown.status, 200);
    const ax = await api("POST", "/window/ax", { id: 41 });
    assert.equal(ax.status, 200);
    assert.equal(ax.body.nodes.length, 1);
  });
});

// ---- 3. Cross-Platform UserInputGuard Auto-Yield -----------------------------------------

test("UserInputGuard pauses when user moves physical mouse and resumes after idle", async () => {
  let t = 1000;
  let pt = { x: 200, y: 200 };
  const changes = [];
  const guard = new UserInputGuard({
    getCursorPoint: () => pt,
    thresholdPx: 30,
    settleJitterPx: 6,
    idleResumeMs: 500,
    pollMs: 100,
    now: () => t,
    sleep: async (ms) => {
      t += ms;
      // Keep moving once at 1100ms, then rest
      if (t === 1100) pt = { x: 420, y: 260 };
    },
    onChange: (st) => changes.push(st.yielded),
  });

  guard.recordPoint({ x: 200, y: 200 });
  // Small jitter does not trigger yield
  pt = { x: 210, y: 205 };
  assert.equal((await guard.beforeAction("click")).yielded, false);

  // User moves mouse 200px away
  pt = { x: 400, y: 250 };
  const res = await guard.beforeAction("click");
  assert.equal(res.yielded, true);
  assert.equal(res.resumedBy, "idle");
  assert.deepEqual(changes, [true, false]);
});

test("UserInputGuard supports immediate manual resume and clean abort", async () => {
  let pt = { x: 500, y: 500 };
  const guard = new UserInputGuard({
    getCursorPoint: () => pt,
    thresholdPx: 30,
    idleResumeMs: 60_000,
    pollMs: 25,
  });

  guard.recordPoint({ x: 100, y: 100 });
  const waiting = guard.beforeAction("click");
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(guard.state().yielded, true);
  assert.equal(guard.resumeNow(), true);
  const res = await waiting;
  assert.equal(res.yielded, true);
  assert.equal(res.resumedBy, "manual");

  guard.recordPoint({ x: 100, y: 100 });
  pt = { x: 600, y: 600 };
  const aborted = guard.beforeAction("click");
  await new Promise((r) => setTimeout(r, 15));
  guard.abort("Stopped by user");
  await assert.rejects(aborted, (exc) => exc instanceof UserYieldAbortedError && exc.status === 409 && /Stopped by user/.test(exc.message));
});

// ---- 4. Windows UIPI & Linux X11/Electron Window Listing ---------------------------------

test("Windows UIPI elevation parser detects elevated foreground windows accurately", () => {
  const blocked = parseWindowsProbe(JSON.stringify({
    pid: 4242,
    hwnd: 999111,
    app: "Task Manager",
    exe: "Taskmgr.exe",
    title: "Task Manager",
    self_elevated: false,
    target_elevated: true,
    target_access_denied: false,
  }));
  assert.equal(blocked.uipi_blocked, true);
  assert.equal(blocked.app_id, "Taskmgr.exe");
  assert.match(uipiErrorMessage(blocked), /Administrator/);

  const allowed = parseWindowsProbe(JSON.stringify({
    pid: 4242,
    app: "Task Manager",
    exe: "Taskmgr.exe",
    title: "Task Manager",
    self_elevated: true,
    target_elevated: true,
    target_access_denied: false,
  }));
  assert.equal(allowed.uipi_blocked, false);

  const denied = parseWindowsProbe(JSON.stringify({
    pid: 1200,
    app: "Registry Editor",
    exe: "regedit.exe",
    title: "Registry Editor",
    self_elevated: false,
    target_elevated: false,
    target_access_denied: true,
  }));
  assert.equal(denied.uipi_blocked, true);
});

test("Linux xprop parser and Electron window listing work on Windows and Linux X11", async () => {
  const info = parseLinuxXprop(
    12345,
    "README.md - Visual Studio Code\n",
    'WM_CLASS(STRING) = "code", "Code"\n_NET_WM_PID(CARDINAL) = 8844\n',
  );
  assert.deepEqual(info, {
    pid: 8844,
    app: "Code",
    app_id: "code",
    title: "README.md - Visual Studio Code",
    window_id: 12345,
  });
  assert.equal(parseElectronWindowId("window:98765:0", 0), 98765);
  assert.equal(parseElectronWindowId("custom-src", 3), 4);

  const op = new Operator({ inputYield: false });
  await onPlatform("win32", async () => {
    const wins = await op.windows();
    assert.equal(wins.length, 2);
    assert.equal(wins[0].id, 1001);
    assert.equal(wins[0].title, "Visual Studio Code");
    const shot = await op.windowShot({ id: 2002 });
    assert.equal(shot.window.id, 2002);
    assert.equal(Buffer.from(shot.base64, "base64").toString(), "png-win");
  });
});

// ---- 5. macOS stale ad-hoc TCC diagnostics, reset scoping, and bottom-up signing ----------

test("mac-tcc detects stale ad-hoc CDHash grants, pending Screen flips, and main-app-only grants", () => {
  // Exact failure mode observed on macOS 27: helper Accessibility is granted in TCC to an older
  // ad-hoc CDHash while running helper is denied, and user accidentally granted ScreenCapture
  // to the outer `nanoMuse.app` instead of `nanoMuse Computer Use.app`.
  const diag = diagnoseMacPermissions({
    helperAccessibility: false,
    helperAccessibilityNeedsRestart: false,
    helperScreen: "denied",
    helperScreenNeedsRestart: false,
    screenTccGrantedAtStart: false,
    tcc: {
      helperAccessibility: "granted",
      helperScreen: "denied",
      mainAccessibility: "granted",
      mainScreen: "granted",
    },
  });
  assert.equal(diag.staleAccessibility, true);
  assert.equal(diag.staleScreen, false);
  assert.equal(diag.screenTccGrantedWhileRunning, false);
  assert.deepEqual(diag.mainAppGrantedOnly, { accessibility: false, screen: true });

  // Screen Recording toggled ON while helper was already running (CGPreflightScreenCaptureAccess
  // cached false): should request one helper restart rather than flagging stale immediately.
  const flipped = diagnoseMacPermissions({
    helperAccessibility: true,
    helperScreen: "denied",
    helperScreenNeedsRestart: false,
    screenTccGrantedAtStart: false,
    tcc: {
      helperAccessibility: "granted",
      helperScreen: "granted",
      mainAccessibility: "denied",
      mainScreen: "denied",
    },
  });
  assert.equal(flipped.screenTccGrantedWhileRunning, true);
  assert.equal(flipped.staleScreen, false);

  // Freshly started helper already sees TCC ScreenCapture=granted while SCK/preflight still
  // refuses -> confirmed stale ad-hoc CDHash entry.
  const staleScreen = diagnoseMacPermissions({
    helperAccessibility: true,
    helperScreen: "denied",
    helperScreenNeedsRestart: false,
    screenTccGrantedAtStart: true,
    tcc: {
      helperAccessibility: "granted",
      helperScreen: "granted",
      mainAccessibility: "denied",
      mainScreen: "denied",
    },
  });
  assert.equal(staleScreen.staleScreen, true);
  assert.equal(staleScreen.screenTccGrantedWhileRunning, false);
});

test("mac-tcc queryTccGrant handles macOS 26/27 list output and older macOS fallback cleanly", () => {
  const okRunner = (_cmd, args) => {
    assert.equal(args[0], "list");
    return { status: 0, stdout: args[4] === HELPER_TCC_BUNDLE_ID ? "granted\n" : "denied\n", stderr: "" };
  };
  assert.equal(queryTccGrant("Accessibility", HELPER_TCC_BUNDLE_ID, okRunner, "darwin"), "granted");
  assert.equal(queryTccGrant("ScreenCapture", MAIN_APP_BUNDLE_ID, okRunner, "darwin"), "denied");

  // Older macOS where `tccutil list` is unsupported (non-zero exit)
  const legacyRunner = () => ({ status: 1, stdout: "", stderr: "Usage: tccutil reset SERVICE [BUNDLE_ID]" });
  assert.equal(queryTccGrant("ScreenCapture", HELPER_TCC_BUNDLE_ID, legacyRunner, "darwin"), "unknown");
  assert.equal(queryTccGrant("ScreenCapture", HELPER_TCC_BUNDLE_ID, okRunner, "linux"), "unknown");
});

test("resetHelperTcc strictly targets only the nanoMuse Computer Use bundle id", () => {
  const calls = [];
  const fakeRun = (cmd, args) => {
    calls.push([cmd, args]);
    return { status: 0, stdout: "Successfully reset", stderr: "" };
  };
  const out = resetHelperTcc(["Accessibility", "ScreenCapture", "Accessibility"], fakeRun, "darwin");
  assert.equal(out.ok, true);
  assert.deepEqual(out.reset, ["Accessibility", "ScreenCapture"]);
  assert.deepEqual(calls, [
    ["/usr/bin/tccutil", ["reset", "Accessibility", HELPER_TCC_BUNDLE_ID]],
    ["/usr/bin/tccutil", ["reset", "ScreenCapture", HELPER_TCC_BUNDLE_ID]],
  ]);
});

test("MacHelper invokes LaunchServices registration before launch and parses cdhash/bundle_path", async (t) => {
  const dir = scratch();
  const bundle = fakeBundle(dir);
  const events = [];
  const helper = new MacHelper({
    appPath: bundle,
    dataDir: join(dir, "data"),
    quarantine: () => ({ result: "none", detail: "" }),
    register: (p) => {
      events.push(["register", p]);
      return true;
    },
    launch: async (p, args) => {
      events.push(["launch", p]);
      writeFileSync(args[args.indexOf("--port-file") + 1], JSON.stringify({ port: 4299 }));
    },
    fetch: async (url) => {
      if (url.endsWith("/quit")) return Response.json({ ok: true });
      return Response.json({
        screen: "granted",
        accessibility: true,
        adhoc_signed: true,
        cdhash: "deadbeef01234567",
        bundle_path: bundle,
        pid: 909,
      });
    },
  });
  t.after(() => helper.stop());
  assert.equal(await helper.ready(), true);
  assert.equal(helper.appPath(), bundle);
  assert.deepEqual(events, [["register", bundle], ["launch", bundle]]);
  assert.equal(helper.cachedStatus().cdhash, "deadbeef01234567");
  assert.equal(helper.cachedStatus().bundlePath, bundle);
});

test("package-mac.sh signs bottom-up without overwriting the helper via outer --deep", () => {
  const script = readFileSync(new URL("../../../scripts/desktop-app/package-mac.sh", import.meta.url), "utf8");
  assert.doesNotMatch(script, /codesign\s+--force\s+--deep/, "outer app signing must not use --deep");
  assert.match(script, /MAC_SIGN_IDENTITY/, "supports stable local signing identity via MAC_SIGN_IDENTITY");
  assert.match(script, /codesign --verify --strict "\$helper"/, "verifies helper bundle signature independently");
});

test("stageHelperBundle extracts nested Contents/Helpers bundle to standalone path and reuses unchanged copy", () => {
  assert.equal(isNestedInAppBundle("/Applications/nanoMuse.app/Contents/Helpers/nanoMuse Computer Use.app"), true);
  assert.equal(isNestedInAppBundle("/Users/demo/.nanomuse/computer-use/nanoMuse Computer Use.app"), false);

  const root = scratch();
  const nested = join(root, "nanoMuse.app", "Contents", "Helpers", `${HELPER_NAME}.app`);
  const stageDir = join(root, "staged");
  mkdirSync(join(nested, "Contents", "MacOS"), { recursive: true });
  writeFileSync(join(nested, "Contents", "MacOS", HELPER_NAME), "binary-v1");
  writeFileSync(join(nested, "Contents", "Info.plist"), "<plist>1</plist>");

  let copies = 0;
  const fakeDitto = (cmd, args) => {
    assert.equal(cmd, "/usr/bin/ditto");
    copies += 1;
    cpSync(args[0], args[1], { recursive: true });
    return { status: 0, stdout: "", stderr: "" };
  };

  // First stage: copies out of nested `.app/Contents/Helpers/` into standalone `stageDir`.
  const first = stageHelperBundle(nested, stageDir, fakeDitto, "darwin");
  assert.equal(first.status, "staged");
  assert.equal(first.path, join(stageDir, `${HELPER_NAME}.app`));
  assert.equal(isNestedInAppBundle(first.path), false);
  assert.equal(copies, 1);

  // Second stage with identical bytes: reuses existing standalone bundle without overwriting.
  const second = stageHelperBundle(nested, stageDir, fakeDitto, "darwin");
  assert.equal(second.status, "reused");
  assert.equal(second.path, first.path);
  assert.equal(copies, 1);

  // When helper binary updates: replaces standalone copy cleanly.
  writeFileSync(join(nested, "Contents", "MacOS", HELPER_NAME), "binary-v2");
  const third = stageHelperBundle(nested, stageDir, fakeDitto, "darwin");
  assert.equal(third.status, "staged");
  assert.equal(copies, 2);
  assert.equal(readFileSync(join(third.path, "Contents", "MacOS", HELPER_NAME), "utf8"), "binary-v2");

  // A damaged resource can invalidate the deployed bundle signature even when
  // CodeResources and the executable are unchanged. Never install a partial copy.
  mkdirSync(join(nested, "Contents", "Resources"));
  writeFileSync(join(nested, "Contents", "Resources", "AppIcon.icns"), "icon");
  const partialCopy = (cmd, args) => {
    const result = fakeDitto(cmd, args);
    rmSync(join(args[1], "Contents", "Resources", "AppIcon.icns"));
    return result;
  };
  assert.throws(() => stageHelperBundle(nested, stageDir, partialCopy, "darwin"), /does not match/);
  assert.equal(readFileSync(join(third.path, "Contents", "MacOS", HELPER_NAME), "utf8"), "binary-v2");
  assert.equal(stageHelperBundle(nested, stageDir, fakeDitto, "darwin").status, "staged");
  assert.equal(stageHelperBundle(nested, stageDir, fakeDitto, "darwin").status, "reused");

  // Non-nested path is left untouched.
  const standalone = stageHelperBundle(first.path, stageDir, fakeDitto, "darwin");
  assert.equal(standalone.status, "skipped");
  assert.equal(standalone.path, first.path);
});

test("MacHelper launches staged standalone helper path and exposes it via appPath()", async (t) => {
  const dir = scratch();
  const nested = join(dir, "nanoMuse.app", "Contents", "Helpers", `${HELPER_NAME}.app`);
  const stageDir = join(dir, "standalone");
  const expectedStaged = join(stageDir, `${HELPER_NAME}.app`);
  mkdirSync(nested, { recursive: true });
  mkdirSync(expectedStaged, { recursive: true });

  const launched = [];
  const helper = new MacHelper({
    appPath: nested,
    dataDir: join(dir, "data"),
    stageDir,
    stage: () => ({ path: expectedStaged, status: "staged" }),
    quarantine: () => ({ result: "none", detail: "" }),
    register: () => true,
    launch: async (p, args) => {
      launched.push(p);
      writeFileSync(args[args.indexOf("--port-file") + 1], JSON.stringify({ port: 4311 }));
    },
    fetch: async (url) => {
      if (url.endsWith("/quit")) return Response.json({ ok: true });
      return Response.json({ screen: "granted", accessibility: true, bundle_path: expectedStaged, pid: 912 });
    },
  });
  t.after(() => helper.stop());
  assert.equal(await helper.ready(), true);
  assert.deepEqual(launched, [expectedStaged]);
  assert.equal(helper.appPath(), expectedStaged);
});

test("a grant reported by a different installed helper never becomes the active grant", async (t) => {
  const root = scratch();
  const expected = fakeBundle(join(root, "current"));
  const wrong = fakeBundle(join(root, "previous"));
  const helper = new MacHelper({
    appPath: expected, dataDir: join(root, "data"),
    register: () => true, quarantine: () => ({ result: "none", detail: "" }),
    launch: async (_app, args) => {
      writeFileSync(args[args.indexOf("--port-file") + 1], JSON.stringify({ port: 4312 }));
    },
    fetch: async (url) => Response.json(url.endsWith("/quit") ? { ok: true } : {
      screen: "granted", accessibility: true, bundle_path: wrong,
    }),
  });
  t.after(() => helper.stop());
  assert.equal(await helper.ready(), false);
  assert.match(helper.failure(), /different copy/);
  assert.equal(helper.cachedStatus(), null);
  assert.equal(helper.lastKnownStatus(), null);
});

test("an unknown SCK check and a newly enabled grant never offer a destructive reset", () => {
  const tcc = { helperAccessibility: "granted", helperScreen: "granted", mainAccessibility: "unknown", mainScreen: "unknown" };
  const result = diagnoseMacPermissions({
    helperAccessibility: false, helperScreen: "unknown", screenTccGrantedAtStart: true,
    accessibilityTccGrantedAtStart: false, tcc,
  });
  assert.equal(result.staleScreen, false);
  assert.equal(result.staleAccessibility, false);
  assert.equal(result.accessibilityTccGrantedWhileRunning, true);
  assert.equal(result.screenTccGrantedWhileRunning, false);
  const { missingHelperServices } = require("../out/mac-tcc.js");
  assert.deepEqual(missingHelperServices("all", { accessibility: false, screen: "granted" }), ["Accessibility"]);
  assert.deepEqual(missingHelperServices("all", { accessibility: true, screen: "denied" }), ["ScreenCapture"]);
  assert.deepEqual(missingHelperServices("all", { accessibility: false, accessibilityNeedsRestart: true, screen: "unknown" }), []);
  assert.deepEqual(missingHelperServices("screen", { accessibility: false, screen: "granted" }), []);
  assert.deepEqual(missingHelperServices("invalid", { accessibility: false, screen: "denied" }), []);
});

test("a failed helper never reports or requests permissions for the outer application", () => {
  const permissions = require("../out/mac-permissions.js");
  permissions.useHelper({
    present: () => true, running: () => false, busy: () => false, cachedStatus: () => null,
  });
  try {
    assert.equal(permissions.helperInUse(), true);
    assert.equal(permissions.status("accessibility"), "not determined");
    assert.equal(permissions.status("screen"), "not determined");
    assert.equal(permissions.askAccessibility(), false);
    assert.equal(permissions.askScreen(), false);
  } finally {
    permissions.useHelper(null);
  }
});

test("the first /info waits for the real helper, then reports capture separately from input", async () => {
  await onPlatform("darwin", async () => {
    let ready = false;
    let locked = false;
    const helper = {
      present: () => true, running: () => ready, busy: () => !ready, failedToStart: () => false,
      failure: () => "", ready: async () => { ready = true; return true; },
      cachedStatus: () => ready ? { screen: "granted", supportsWindowInput: true, sessionLocked: locked } : null,
    };
    const op = new Operator({ helper, permissions: () => ({ accessibility: false, screen: true, reason: "Reset Accessibility" }) });
    assert.equal(op.info().available, false);
    const server = await startOperatorServer(op);
    try {
      const response = await fetch(server.url + "/info", { headers: { authorization: "Bearer " + server.token } });
      const info = await response.json();
      assert.equal(info.helper.running, true);
      assert.equal(info.helper.supports_window_input, true);
      assert.equal(info.available, false);
      assert.equal(info.can_capture, true);
      assert.equal(info.reason, "Reset Accessibility");
      locked = true;
      assert.equal(op.info().can_capture, false);
    } finally {
      await server.close();
    }
  });
});
