#!/usr/bin/env node
// Start the harness the way the app does — the Electron binary in Node mode, the staged dsh,
// a throwaway home with the nanoMuse profile — and check that (1) the composed configuration
// carries the bundle's patches and (2) the Host comes up and answers. No display is needed,
// so this runs on every CI platform after packaging.
//
//   node scripts/smoke.mjs                 # development: node_modules/electron + ./dsh
//   node scripts/smoke.mjs --app <dir>     # the unpacked app electron-builder left (dist/*-unpacked, dist/mac*/…​.app)
//   node scripts/smoke.mjs --operator      # also: the app's own hands (src/operator.ts) load and answer
//                                          # /info and /screenshot — needs a display (DISPLAY on Linux)

import { electronPath } from "./electron-path.mjs";
import { spawn, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const appDir = resolve(here, "..");
const args = process.argv.slice(2);
const appArg = args[args.indexOf("--app") + 1];

let electron;
let dshDir;
if (args.includes("--app") && appArg) {
  const unpacked = resolve(appArg);
  if (process.platform === "darwin") {
    const bundle = unpacked.endsWith(".app") ? unpacked : readdirSync(unpacked).map((f) => join(unpacked, f)).find((f) => f.endsWith(".app"));
    if (!bundle) throw new Error(`no .app under ${unpacked}`);
    const macos = join(bundle, "Contents", "MacOS");
    electron = join(macos, readdirSync(macos)[0]);
    dshDir = join(bundle, "Contents", "Resources", "dsh");
  } else {
    const exe = readdirSync(unpacked).find((f) => (process.platform === "win32" ? f.endsWith(".exe") && !/uninstall/i.test(f) : f === "nanomuse-desktop"));
    if (!exe) throw new Error(`no executable under ${unpacked}`);
    electron = join(unpacked, exe);
    dshDir = join(unpacked, "resources", "dsh");
  }
} else {
  const electronPkg = join(appDir, "node_modules", "electron");
  electron = await electronPath(electronPkg).catch(() => undefined);
  dshDir = join(appDir, "dsh");
}
if (!electron || !existsSync(electron)) throw new Error(`no Electron binary at ${electron}`);
const bin = join(dshDir, "node_modules", "@deepseek-ai", "dsh", "lib", "bin.js");
if (!existsSync(bin)) throw new Error(`no staged dsh at ${bin} — run scripts/prepare-dsh.mjs`);

// the profile, as src/main.ts writes it
const home = mkdtempSync(join(tmpdir(), "nanomuse-desktop-smoke-"));
const profile = join(home, "profiles", "nanomuse");
// Exercise persisted access rules after boot, without an account or a model call.
mkdirSync(join(home, "nanomuse"), { recursive: true });
writeFileSync(join(home, "nanomuse", "cloud.json"), JSON.stringify({
  sync: { cleared: { "smoke-cleared": "smoke-conversation" } },
}));
mkdirSync(join(profile, "node_modules"), { recursive: true });
writeFileSync(
  join(profile, "package.json"),
  `${JSON.stringify({ name: "dsh-profile-nanomuse", private: true, dependencies: { "dsh-nanomuse": "*" }, dsh: { profile: { bundles: ["@deepseek-ai/dsh-base", "@deepseek-ai/dsh-web-app", "@deepseek-ai/dsh-experimental-schedule-bundle", "dsh-nanomuse"] } } }, null, 2)}\n`,
);
writeFileSync(join(profile, "cordis.yml"), "[]\n");
writeFileSync(join(profile, "cordis.patch.yml"), "[]\n");
symlinkSync(join(dshDir, "node_modules", "dsh-nanomuse"), join(profile, "node_modules", "dsh-nanomuse"), process.platform === "win32" ? "junction" : "dir");

const env = { ...process.env, ELECTRON_RUN_AS_NODE: "1", DSH_HOME: home, ELECTRON_NO_ATTACH_CONSOLE: "1" };
const redact = (s) => s.replace(/token=\S+/g, "token=…");
const cleanup = () => rmSync(home, { recursive: true, force: true });

console.log(`electron: ${electron}\ndsh: ${dshDir}\nhome: ${home}`);

// 1. the composed configuration
const dump = spawnSync(electron, ["--expose-internals", bin, "--profile", "nanomuse", "--dump-config"], { env, encoding: "utf8", timeout: 180_000 });
const patched = (dump.stdout.match(/patched by dsh-nanomuse/g) ?? []).length;
if (dump.status !== 0 || patched < 3) {
  console.error(dump.stdout.slice(-2000));
  console.error(dump.stderr.slice(-4000));
  cleanup();
  throw new Error(`--dump-config: exit ${dump.status}, ${patched} rows patched by the bundle`);
}
console.log(`dump-config: ${patched} rows patched by dsh-nanomuse`);

// 2. the Host
const port = await new Promise((resolvePort, reject) => {
  const srv = createServer();
  srv.on("error", reject);
  srv.listen(0, "127.0.0.1", () => {
    const p = srv.address().port;
    srv.close(() => resolvePort(p));
  });
});
const child = spawn(electron, ["--expose-internals", bin, "nanomuse", "--no-open", "--port", String(port)], { env, stdio: ["ignore", "pipe", "pipe"] });
let out = "";
let err = "";
child.stdout.setEncoding("utf8");
child.stderr.setEncoding("utf8");
child.stdout.on("data", (c) => {
  out += c;
});
child.stderr.on("data", (c) => {
  err += c;
});
const url = await new Promise((resolveUrl, reject) => {
  const timer = setTimeout(() => reject(new Error("the Host did not announce its address within 120 s")), 120_000);
  const look = () => {
    const m = /dsh web: (http:\/\/127\.0\.0\.1:\d+\/\?token=\S+)/.exec(out);
    if (m) {
      clearTimeout(timer);
      resolveUrl(m[1]);
    }
  };
  child.stdout.on("data", look);
  child.on("exit", (code) => {
    clearTimeout(timer);
    reject(new Error(`the Host exited early (${code})`));
  });
}).catch((exc) => {
  console.error(redact(out.slice(-2000)));
  console.error(err.slice(-4000));
  child.kill("SIGKILL");
  cleanup();
  throw exc;
});
console.log(`host: ${redact(url)}`);
const noToken = await fetch(new URL(url).origin + "/", { redirect: "manual" }).then((r) => r.status);
const entry = await fetch(url, { redirect: "manual" });
const withToken = entry.status;
console.log(`GET / → ${noToken}; with the token → ${withToken}`);
// 3. our own routes answer behind the session the token opened (cookie), as the browser half calls them
const cookie = (entry.headers.getSetCookie?.() ?? []).map((c) => c.split(";")[0]).join("; ");
const origin = new URL(url).origin;
const ours = {};
for (const route of ["/nanomuse/cloud/status", "/nanomuse/rooms/state"]) {
  const res = await fetch(origin + route, { headers: { cookie, "x-nanomuse": "1", "sec-fetch-site": "same-origin" } });
  ours[route] = res.status;
  if (res.status === 200) {
    const body = await res.json().catch(() => ({}));
    if (route.endsWith("/state") && !Array.isArray(body.goals)) ours[route] = `200 but no rooms state`;
  }
}
console.log(`ours: ${Object.entries(ours).map(([k, v]) => `${k} → ${v}`).join(", ")}`);
// A healthy status route alone does not exercise Cordis service injection or the
// staged session policy. An ordinary blank session must still be creatable, while
// a stale cleared ID must be rejected before the Harness adopts or resumes it.
const createSession = async (sessionId) => {
  const response = await fetch(origin + "/api/session/create", {
    method: "POST",
    headers: { cookie, origin, "sec-fetch-site": "same-origin", "content-type": "application/json" },
    body: JSON.stringify({
      type: "client-request", rpcId: "smoke", method: "session/create",
      payload: { args: { request: { sessionId, cwd: home } } },
    }),
  });
  return response.json();
};
const created = await createSession("smoke-live");
const blocked = await createSession("smoke-cleared");
const admissionPassed = created.result?.ok === true && created.result?.value?.sessionId === "smoke-live"
  && blocked.result?.ok === false && blocked.result?.error?.code === "session/not-found";
console.log(`session admission: ordinary ${created.result?.ok === true ? "created" : JSON.stringify(created.result)}, cleared ${blocked.result?.error?.code ?? JSON.stringify(blocked.result)}`);
// Exercise the real registry replacement through both the management route and
// the Harness's native skill catalog, without a model call or shared-file edits.
let skillsPassed = false;
let skillsStage = "management catalog";
try {
  const headers = { cookie, origin, "x-nanomuse": "1", "sec-fetch-site": "same-origin", "content-type": "application/json" };
  const catalogResponse = await fetch(origin + "/nanomuse/skills/catalog", { headers });
  skillsStage = `management catalog: HTTP ${catalogResponse.status}, JSON ${catalogResponse.headers.get("content-type")?.includes("application/json") === true}`;
  const catalog = await catalogResponse.json();
  const skillName = "nanomuse-desktop";
  skillsStage = `management catalog: managed ${catalog.managed === true}, bundled skill ${catalog.skills?.some((skill) => skill.name === skillName) === true}`;
  const visible = async () => {
    const http = await fetch(origin + "/api/skills/list", {
      method: "POST", headers,
      body: JSON.stringify({ type: "client-request", rpcId: "smoke-skills", method: "skills/list", payload: { args: { request: { sessionId: "smoke-live" } } } }),
    });
    const response = await http.json();
    skillsStage = `native catalog: HTTP ${http.status}, RPC success ${response.result?.ok === true}, skill list ${Array.isArray(response.result?.value?.skills)}`;
    if (response.result?.ok !== true || !Array.isArray(response.result.value?.skills)) throw new Error("skill catalog unavailable");
    return response.result.value.skills.some((skill) => skill.name === skillName);
  };
  if (catalog.managed === true && catalog.skills?.some((skill) => skill.name === skillName) && await visible()) {
    skillsPassed = true;
    for (const disabled of [true, false]) {
      const saved = await fetch(origin + "/nanomuse/skills/toggle", {
        method: "POST", headers, body: JSON.stringify({ name: skillName, scope: "global", disabled }),
      });
      if (!saved.ok) { skillsStage = `save preference: HTTP ${saved.status}`; skillsPassed = false; break; }
      if (await visible() === disabled) { skillsStage = `native visibility unchanged after disabled=${disabled}`; skillsPassed = false; break; }
    }
  }
} catch {
  skillsPassed = false;
}
console.log(`skill preferences: ${skillsPassed ? "native discovery follows disable and enable" : `failed (${skillsStage})`}`);
const warnings = (out.match(/did not activate/g) ?? []).length;
if (process.platform === "win32" && child.pid) spawnSync("taskkill", ["/pid", String(child.pid), "/T", "/F"], { stdio: "ignore" });
else child.kill("SIGTERM");
await new Promise((r) => setTimeout(r, 1500));
cleanup();
if (noToken !== 401 || withToken >= 400) throw new Error("the Host did not answer as dsh's web app does");
if (Object.values(ours).some((status) => status !== 200)) throw new Error("the nanoMuse routes did not answer: the cloud or rooms row did not come up");
if (!admissionPassed) throw new Error("the staged session access policy did not admit a new chat and reject a cleared ID");
if (!skillsPassed) {
  console.error(redact(out.slice(-3000)));
  console.error(redact(err.slice(-3000)));
  throw new Error("the staged skill registry did not enforce nanoMuse preferences");
}
if (warnings > 0) {
  console.error(redact(out));
  throw new Error("some entries did not activate");
}
console.log("ok: the harness boots with the nanoMuse bundle");

// 4. opt-in: the operator — the app as an app this time (not Node mode), with the check flag
// src/main.ts answers: it starts the operator server alone, asks it for /info and a small
// /screenshot through HTTP, writes the answers and quits. Shows libnut's addon loaded from
// where the build put it (asarUnpack) and that the display is readable.
if (args.includes("--operator")) {
  const file = join(tmpdir(), `nanomuse-operator-check-${process.pid}.json`);
  const appArgs = args.includes("--app") && appArg ? [] : [appDir];
  const userData = mkdtempSync(join(tmpdir(), "nanomuse-desktop-operator-"));
  const run = spawnSync(electron, [...appArgs, `--user-data-dir=${userData}`, `--operator-check=${file}`], { env: { ...process.env, ELECTRON_NO_ATTACH_CONSOLE: "1" }, encoding: "utf8", timeout: 120_000 });
  rmSync(userData, { recursive: true, force: true });
  if (!existsSync(file)) {
    console.error(run.stdout.slice(-2000));
    console.error(run.stderr.slice(-4000));
    throw new Error(`operator check: the app wrote nothing (exit ${run.status})`);
  }
  const { readFileSync } = await import("node:fs");
  const result = JSON.parse(readFileSync(file, "utf8"));
  rmSync(file, { force: true });
  const shot = result.screenshot ?? {};
  console.log(`operator: ${result.info?.available ? "available" : `not available (${result.info?.reason ?? result.error ?? "?"})`} · display ${result.info?.display?.width}×${result.info?.display?.height} · screenshot ${shot.width}×${shot.height} ${shot.mime ?? ""} ${shot.bytes ?? 0} bytes · no token → ${result.unauthorised}`);
  if (!result.ok || result.unauthorised !== 401 || !shot.png) throw new Error(`operator check failed: ${result.error ?? shot.error ?? "see above"}`);
  if (process.platform === "darwin" && result.info?.helper?.present) {
    const helper = result.info.helper;
    if (!helper.running || !result.info.can_capture || !helper.supports_window_input) {
      throw new Error("operator check: the first /info did not see the running helper and its screen and window capabilities");
    }
    console.log("ok: the first /info sees the running Mac helper with capture and window input");
  }
  console.log("ok: the operator answers");
}
