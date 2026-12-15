import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { MacHelper, MacHelperError } from "../out/mac-helper.js";

async function startHelper(t) {
  t.mock.timers.enable({ apis: ["setInterval"] });
  const dir = mkdtempSync(join(tmpdir(), "nm-helper-poll-"));
  const calls = [];
  const routes = {
    "/status": () => Response.json({ screen: "granted", accessibility: true }),
    "/quit": () => Response.json({ ok: true }),
  };
  const helper = new MacHelper({
    appPath: dir,
    dataDir: join(dir, "data"),
    quarantine: () => ({ result: "none", detail: "" }),
    register: () => true,
    launch: async (_app, args) => {
      writeFileSync(args[args.indexOf("--port-file") + 1], JSON.stringify({ port: 4242 }));
    },
    fetch: async (url) => {
      const path = new URL(url).pathname;
      calls.push(path);
      return routes[path]();
    },
  });
  t.after(async () => {
    await helper.stop();
    rmSync(dir, { recursive: true, force: true });
  });
  assert.equal(await helper.ready(), true);
  calls.length = 0;
  return { helper, calls, routes };
}

test("timer and permission readers share one outstanding status probe", async (t) => {
  const { helper, calls, routes } = await startHelper(t);
  const reply = Promise.withResolvers();
  routes["/status"] = () => reply.promise;
  t.mock.timers.tick(2000);
  const first = helper.status();
  const second = helper.status();
  t.mock.timers.tick(6000);
  assert.deepEqual(calls, ["/status"]);
  reply.resolve(Response.json({ screen: "denied", accessibility: true }));
  assert.equal((await first).screen, "denied");
  assert.equal((await second).screen, "denied");
  routes["/status"] = () => Response.json({ screen: "granted", accessibility: true });
  assert.equal((await helper.status()).screen, "granted");
  assert.deepEqual(calls, ["/status", "/status"]);
});

test("polling resumes only after all actions and screenshot bodies have finished", async (t) => {
  const { helper, calls, routes } = await startHelper(t);
  const image = Promise.withResolvers();
  routes["/screenshot"] = () => ({ ok: true, json: () => image.promise });
  routes["/execute"] = () => Response.json({ ok: true });
  const shot = helper.screenshot();
  await helper.execute({ action: "click" });
  t.mock.timers.tick(16_000);
  assert.deepEqual(calls, ["/screenshot", "/execute"]);
  image.resolve({ base64: "image" });
  assert.equal((await shot).base64, "image");
  t.mock.timers.tick(2000);
  assert.deepEqual(calls, ["/screenshot", "/execute", "/status"]);
  await helper.status();
});

test("a timed out probe does not invalidate a concurrent action or its permissions", async (t) => {
  const { helper, calls, routes } = await startHelper(t);
  const poll = Promise.withResolvers();
  const action = Promise.withResolvers();
  routes["/status"] = () => poll.promise;
  routes["/execute"] = () => action.promise;
  const status = helper.status();
  const input = helper.execute({ action: "click" });
  poll.reject(new DOMException("probe timed out", "TimeoutError"));
  await assert.rejects(status, (error) => error instanceof MacHelperError && error.code === "timeout");
  assert.equal(helper.running(), true);
  assert.equal(helper.cachedStatus().screen, "granted");
  action.resolve(Response.json({ ok: true }));
  assert.equal((await input).ok, true);
  assert.deepEqual(calls, ["/status", "/execute"]);
});

test("a timeout reading the action result reports uncertainty without replaying input", async (t) => {
  const { helper, calls, routes } = await startHelper(t);
  routes["/execute"] = () => ({
    ok: true,
    json: async () => { throw new DOMException("body timed out", "TimeoutError"); },
  });
  await assert.rejects(helper.execute({ action: "click" }), (error) => error instanceof MacHelperError && error.code === "timeout");
  assert.equal((await helper.status()).accessibility, true);
  assert.deepEqual(calls, ["/execute", "/status"]);
});

test("a slow status reply cannot undo a newer permission result or trigger a restart", async (t) => {
  const { helper, calls, routes } = await startHelper(t);
  const stale = Promise.withResolvers();
  routes["/status"] = () => stale.promise;
  routes["/request"] = () => Response.json({ screen: "granted", accessibility: true });
  const poll = helper.status();
  await helper.request("screen");
  stale.resolve(Response.json({ screen: "denied", screen_needs_restart: true, accessibility: true }));
  assert.equal((await poll).screen, "granted");
  assert.equal(helper.cachedStatus().screen, "granted");
  assert.deepEqual(calls, ["/status", "/request"]);
});

test("grant recovery never tears down an in-flight action and retries after it settles", async (t) => {
  const { helper, calls, routes } = await startHelper(t);
  const action = Promise.withResolvers();
  routes["/execute"] = () => action.promise;
  routes["/status"] = () => Response.json({ screen: "denied", screen_needs_restart: true, accessibility: true });
  const click = helper.execute({ action: "click" });
  await helper.status();
  helper.restartForGrant(true, false);
  assert.deepEqual(calls, ["/execute", "/status"]);
  action.resolve(Response.json({ ok: true }));
  assert.equal((await click).ok, true);
  await helper.status();
  await helper.ready();
  assert.deepEqual(calls, ["/execute", "/status", "/status", "/quit", "/status"]);
});
