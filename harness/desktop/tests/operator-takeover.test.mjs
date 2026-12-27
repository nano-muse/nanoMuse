// Deterministic helper and display. No real system capture, cursor or keyboard access.
import assert from "node:assert/strict";
import Module, { createRequire } from "node:module";
import { afterEach, beforeEach, test } from "node:test";

let display;
const originalPlatform = Object.getOwnPropertyDescriptor(process, "platform");
const originalLoad = Module._load;
const require = createRequire(import.meta.url);
Module._load = function (name, ...rest) {
  if (name === "electron") return { screen: { getPrimaryDisplay: () => display } };
  return originalLoad.call(this, name, ...rest);
};
const { Operator } = require("../out/operator.js");
const { startOperatorServer } = require("../out/operator-server.js");
Module._load = originalLoad;

beforeEach(() => {
  Object.defineProperty(process, "platform", { configurable: true, value: "darwin" });
  const size = { width: 1440, height: 900 };
  display = { id: 1, size, scaleFactor: 2, bounds: { x: 0, y: 0, ...size } };
});
afterEach(() => Object.defineProperty(process, "platform", originalPlatform));

function fixture(options = {}) {
  const calls = [];
  const cursor = { x: 80, y: 80 };
  const paused = Promise.withResolvers();
  const resumed = Promise.withResolvers();
  const deliver = async (action) => {
    calls.push(action.action);
    return { ok: true, note: "" };
  };
  const helper = {
    present: () => true,
    running: () => true,
    failedToStart: () => false,
    busy: () => false,
    cachedStatus: () => ({ screen: "granted", supportsWindowInput: true }),
    failure: () => "",
    ready: async () => true,
    screenshot: async () => ({ base64: "ZnJhbWU=" }),
    execute: deliver,
    windowExecute: deliver,
  };
  const operator = new Operator({
    helper, getCursorPoint: () => ({ ...cursor }),
    onYieldChange: (state) => (state.yielded ? paused : resumed).resolve(),
    yieldIdleResumeMs: 10_000,
    yieldPollMs: 5,
    ...options,
  });
  return { calls, cursor, operator, paused: paused.promise, resumed: resumed.promise };
}

const move = { action: "move", x: 80, y: 80 };
const click = { action: "click", x: 200, y: 200 };
const stale = (e) => e.status === 409 && /fresh screenshot/.test(e.message);

test("idle after takeover discards the old click and requires a new frame", async () => {
  const { calls, cursor, operator } = fixture({ yieldIdleResumeMs: 5 });
  await operator.execute(move);
  cursor.x += 100;
  await assert.rejects(operator.execute(click), stale);
  await assert.rejects(operator.execute(click), stale);
  assert.deepEqual(calls, ["move"]);
  await operator.screenshot();
  await operator.execute(click);
  assert.deepEqual(calls, ["move", "click"]);
});

test("manual resume invalidates typing and queued clicks, including a look during takeover", async () => {
  const { calls, cursor, operator, paused } = fixture();
  await operator.execute(move);
  cursor.y += 100;
  const typing = assert.rejects(operator.execute({ action: "type", text: "test" }), stale);
  const queued = assert.rejects(operator.execute(click), stale);
  await paused;
  await operator.screenshot();
  assert.equal(operator.resumeYield(), true);
  await Promise.all([typing, queued]);
  await assert.rejects(operator.execute(click), stale);
  await operator.screenshot();
  await operator.execute(click);
  assert.deepEqual(calls, ["move", "click"]);
});

test("changing displays after a screenshot blocks old coordinates until a new capture", async () => {
  const { calls, operator } = fixture();
  await operator.screenshot();
  display.id = 2;
  await assert.rejects(operator.execute(click), stale);
  await operator.screenshot();
  display.size = { width: 1728, height: 1117 };
  await assert.rejects(operator.execute(click), stale);
  await operator.screenshot();
  await operator.execute(click);
  assert.deepEqual(calls, ["click"]);
});

test("disconnecting the HTTP client ends its running pause without dispatch", { timeout: 3000 }, async (t) => {
  const { calls, cursor, operator, paused, resumed } = fixture();
  const server = await startOperatorServer(operator);
  t.after(() => server.close());
  await operator.execute(move);
  cursor.x += 100;
  const controller = new AbortController();
  const request = fetch(server.url + "/execute", {
    method: "POST", headers: { authorization: "Bearer " + server.token },
    body: JSON.stringify(click), signal: controller.signal,
  });
  await paused;
  controller.abort();
  await assert.rejects(request, { name: "AbortError" });
  await resumed;
  assert.equal(operator.yieldState().yielded, false);
  assert.deepEqual(calls, ["move"]);
});

test("abandoned foreground and background commands never reach a waiting helper", async () => {
  const marker = Promise.withResolvers();
  const resume = Promise.withResolvers();
  const { calls, operator } = fixture({ onAction: () => { marker.resolve(); return resume.promise; } });
  const caller = new AbortController();
  const foreground = operator.execute(click, caller.signal);
  await marker.promise;
  const background = operator.windowExecute({ id: 12, ...click }, caller.signal);
  caller.abort();
  resume.resolve();
  await Promise.all([assert.rejects(foreground, /disconnected/), assert.rejects(background, /disconnected/)]);
  assert.deepEqual(calls, []);
});

test("Stop cancels even a foreground marker and background input waiting behind it", async () => {
  const marker = Promise.withResolvers();
  const resume = Promise.withResolvers();
  const { calls, operator } = fixture({ onAction: () => { marker.resolve(); return resume.promise; } });
  const foreground = operator.execute(click);
  await marker.promise;
  const background = operator.windowExecute({ id: 12, ...click });
  operator.abortYield("Stopped from capsule.");
  resume.resolve();
  await Promise.all([assert.rejects(foreground, /Stopped from capsule/), assert.rejects(background, /Stopped from capsule/)]);
  assert.deepEqual(calls, []);
  await operator.screenshot();
  await operator.execute(click);
  assert.deepEqual(calls, ["click"]);
});

test("both input routes reject missing Accessibility even if screen capture works", async (t) => {
  const { calls, operator } = fixture({ permissions: () => ({ screen: true, accessibility: false }) });
  const server = await startOperatorServer(operator);
  t.after(() => server.close());
  for (const path of ["/execute", "/window/execute"]) {
    const result = await fetch(server.url + path, {
      method: "POST", headers: { authorization: "Bearer " + server.token },
      body: JSON.stringify({ id: 12, ...click }),
    });
    assert.equal(result.ok, false);
    assert.match((await result.json()).error, /Accessibility/);
  }
  assert.deepEqual(calls, []);
});
