import assert from "node:assert/strict";
import { test } from "node:test";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import ts from "typescript";
import * as load_close_1 from "../out/load-close.js";
import * as loopback_1 from "../out/loopback.js";
import * as host_start_1 from "../out/host-start.js";

// The window opens on loading.html and then loads the Host; a back press (a mouse's side
// button too) must not return to the splash, which never moves on by itself.
const text = readFileSync(new URL("../out/main.js", import.meta.url), "utf8");
const source = ts.createSourceFile("main.js", text, ts.ScriptTarget.Latest, true);
const loadHost = source.statements
  .find((node) => ts.isFunctionDeclaration(node) && node.name?.text === "loadHost")
  .getText(source);

function fakeWindow(destroyed = false) {
  const calls = [];
  return {
    calls,
    isDestroyed: () => destroyed,
    loadURL: async (url) => { calls.push(`load ${url}`); },
    webContents: { navigationHistory: { clear: () => calls.push("clear history") } },
  };
}

function run(win, log = () => {}, onRetry = () => {}) {
  const context = vm.createContext({
    win, load_close_1, loopback_1, host_start_1, log, zh: false, hostUrl: "http://127.0.0.1:1/",
    quitting: false, sessionEnding: false,
    setTimeout: (callback) => { onRetry(); callback(); },
  });
  vm.runInContext(loadHost, context);
  return vm.runInContext("loadHost(win, 'http://127.0.0.1:1/')", context);
}

/** The name of the top-level function each `.loadURL(` call in out/main.js sits in. */
function loadURLCallers() {
  const callers = [];
  const visit = (node, top) => {
    if (ts.isCallExpression(node) && ts.isPropertyAccessExpression(node.expression) && node.expression.name.text === "loadURL") {
      callers.push(top);
    }
    ts.forEachChild(node, (child) => visit(child, top));
  };
  for (const statement of source.statements) {
    visit(statement, ts.isFunctionDeclaration(statement) ? statement.name?.text : "(top level)");
  }
  return callers;
}

test("loading the Host drops the splash from the window's history", async () => {
  const win = fakeWindow();
  await run(win);
  assert.deepEqual(win.calls, ["load http://127.0.0.1:1/", "clear history"]);
});

test("a window closed while the Host loads is left alone", async () => {
  const win = fakeWindow(true);
  await run(win);
  assert.deepEqual(win.calls, ["load http://127.0.0.1:1/"]);
});

test("every Host load in the shell goes through loadHost", () => {
  assert.deepEqual(loadURLCallers(), ["loadHost"]);
});

test("a live window's aborted navigation still rejects startup", async () => {
  const win = fakeWindow();
  const aborted = Object.assign(new Error("Navigation replaced"), { code: "ERR_ABORTED" });
  win.loadURL = async () => { throw aborted; };
  await assert.rejects(run(win), (error) => error === aborted);
  assert.deepEqual(win.calls, []);
});

test("a temporary localhost routing failure recovers on the original Host without logging the launch URL", async () => {
  const win = fakeWindow();
  const logs = [];
  win.loadURL = async (url) => {
    win.calls.push(url);
    if (win.calls.length === 1) throw Object.assign(new Error("failed"), { code: "ERR_ADDRESS_UNREACHABLE" });
  };
  await run(win, (line) => logs.push(line));
  assert.deepEqual(win.calls, ["http://127.0.0.1:1/", "http://127.0.0.1:1/", "clear history"]);
  assert.doesNotMatch(logs.join("\n"), /http:/);
});

test("a persistent failure explains the local connection problem without copying launch parameters", async () => {
  const win = fakeWindow();
  const logs = [];
  win.loadURL = async () => {
    win.calls.push("attempt");
    throw new Error("ERR_ADDRESS_UNREACHABLE (-109) loading 'http://127.0.0.1:38421/?token=sample'");
  };
  await assert.rejects(run(win, (line) => logs.push(line)), (error) => {
    assert.match(error.message, /127\.0\.0\.1/);
    assert.doesNotMatch(error.message, /sample/);
    return true;
  });
  assert.deepEqual(win.calls, ["attempt", "attempt"]);
  assert.doesNotMatch(logs.join("\n"), /sample/);
});

test("closing the window before the retry stops the pending navigation", async () => {
  const win = fakeWindow();
  win.loadURL = async () => {
    win.calls.push("attempt");
    throw Object.assign(new Error("failed"), { errno: -109 });
  };
  await run(win, undefined, () => { win.isDestroyed = () => true; });
  assert.deepEqual(win.calls, ["attempt"]);
});

test("other failures keep their reason, without a launch token or an extra attempt", async () => {
  const win = fakeWindow();
  win.loadURL = async () => {
    win.calls.push("attempt");
    throw new Error("ERR_CONNECTION_REFUSED (-102) loading 'http://127.0.0.1:38421/?token=sample'");
  };
  await assert.rejects(run(win), (error) => {
    assert.match(error.message, /ERR_CONNECTION_REFUSED/);
    assert.doesNotMatch(error.message, /sample/);
    return true;
  });
  assert.deepEqual(win.calls, ["attempt"]);
});

test("closing a loading window consumes its rejection without touching its history", async () => {
  const win = fakeWindow(true);
  win.loadURL = async () => { throw Object.assign(new Error("Window closed"), { code: "ERR_ABORTED" }); };
  await run(win);
  assert.deepEqual(win.calls, []);
});
