import assert from "node:assert/strict";
import { test } from "node:test";
import { readFileSync } from "node:fs";
import { EventEmitter } from "node:events";
import vm from "node:vm";
import ts from "typescript";
import * as windowPermissions from "../out/window-permissions.js";
import { GlowClickThrough, pointerAction } from "../out/glow.js";

// Execute the shipped shell callbacks, with only Electron's window/app side
// effects replaced. AST extraction avoids booting a Host or personal profile.
const source = ts.createSourceFile("main.js", readFileSync(new URL("../out/main.js", import.meta.url), "utf8"), ts.ScriptTarget.Latest, true);
const functions = ["protectedQuit", "mainWindowClosed", "createWindow"].map((name) =>
  source.statements.find((node) => ts.isFunctionDeclaration(node) && node.name?.text === name).getText(source)).join("\n");
const hooks = [];
let operatorOnAction;
function collect(node) {
  if (ts.isCallExpression(node) && node.expression.getText(source) === "electron_1.app.on"
      && ts.isStringLiteral(node.arguments[0]) && ["before-quit", "window-all-closed"].includes(node.arguments[0].text)) {
    hooks.push(node.getText(source));
  }
  if (ts.isPropertyAssignment(node) && node.name.getText(source) === "onAction" && ts.isArrowFunction(node.initializer)) {
    assert.equal(operatorOnAction, undefined, "there is one shell onAction callback");
    operatorOnAction = node.initializer.getText(source);
  }
  ts.forEachChild(node, collect);
}
collect(source);
assert.ok(operatorOnAction, "the shell's real operator callback was found");

function shell(phase = "ready") {
  const requests = [];
  const noop = () => undefined;
  class Window extends EventEmitter {
    webContents = { send: noop, on: noop, setWindowOpenHandler: noop, session: { setPermissionRequestHandler: noop, setPermissionCheckHandler: noop } };
    loadFile = noop;
  }
  const app = Object.assign(new EventEmitter(), { quit: () => requests.push("app quit") });
  const context = vm.createContext({
    requests, quitting: false, sessionEnding: false, mainWindow: null, tray: null,
    app,
    exitGuard: { requestExit: async (intent) => { requests.push(intent); return false; } },
    windowsUpdates: { quit: async () => { requests.push("update quit"); }, dispose: noop, snapshot: () => ({ phase }) },
    showWindow: () => requests.push("show window"),
    process: { platform: "win32" }, log: noop, BrowserWindow: Window,
    nativeTheme: { shouldUseDarkColors: false }, BASE_DARK: "#000", BASE_LIGHT: "#fff",
    nativeImage: { createFromPath: noop }, iconPath: noop, overlayColors: noop,
    join: (...parts) => parts.join("/"), __dirname: ".", ownResources: () => ".", zh: false,
    releaseAwake: noop, startWatch: null, child: null, operatorServer: null, macHelper: null,
    glowRearm: new GlowClickThrough(),
  });
  context.electron_1 = { app, BrowserWindow: Window, nativeTheme: context.nativeTheme, nativeImage: context.nativeImage, globalShortcut: { unregisterAll: noop } };
  context.node_path_1 = { join: context.join };
  context.window_permissions_1 = windowPermissions;
  vm.runInContext(functions, context);
  vm.runInContext(hooks.join(";\n"), context);
  return { context, requests };
}

test("closing to the tray and idling do not request an update installation", () => {
  const { context, requests } = shell();
  context.tray = {};
  vm.runInContext("mainWindowClosed()", context);
  context.app.emit("window-all-closed");
  assert.deepEqual(requests, []);
});

test("closing the main window without a tray is a real protected update quit", () => {
  const { context, requests } = shell();
  vm.runInContext("mainWindowClosed()", context);
  assert.deepEqual(requests, ["update quit"]);
});

test("keeping the work running after the last window closed brings the window back", async () => {
  const { context, requests } = shell("ready");
  vm.runInContext("mainWindowClosed()", context);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(requests, ["update quit", "show window"]);
});

test("an update whose installer has started is not read as kept running", async () => {
  const { context, requests } = shell("installing");
  vm.runInContext("mainWindowClosed()", context);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(requests, ["update quit"]);
});

test("an actual session-end window event bypasses installation on shutdown or logoff", () => {
  const { context, requests } = shell();
  const window = vm.runInContext("createWindow()", context);
  window.emit("session-end");
  window.emit("closed");
  assert.deepEqual(requests, ["app quit"]);
});

test("the shell's system/app before-quit callback does not request installation", () => {
  const { context, requests } = shell();
  context.app.emit("before-quit", { preventDefault() { throw new Error("nothing needs stopping"); } });
  vm.runInContext("mainWindowClosed()", context);
  assert.deepEqual(requests, []);
});

test("quitting releases an action waiting for the glow and cancels its deferred window calls", async () => {
  const { context } = shell();
  const waiting = context.glowRearm.arm(() => { assert.fail("repair called after quit"); });
  context.app.emit("before-quit", { preventDefault() { throw new Error("nothing needs stopping"); } });
  await waiting;
});

function actionShell(t) {
  const { context, requests } = shell();
  context.process.platform = "linux";
  context.setMarker = () => requests.push("marker");
  context.capsuleDodge = async () => undefined;
  context.glowStepAside = async () => undefined;
  context.glowWindow = { isDestroyed: () => false, isVisible: () => true };
  context.glow_1 = { pointerAction };
  context.armGlowClickThrough = () => {
    context.glowClickThrough = context.glowRearm.arm(() => requests.push("repair"));
  };
  t.after(() => context.glowRearm.cancel());
  return { context, requests, onAction: vm.runInContext(`(${operatorOnAction})`, context) };
}

test("before-quit releases the real input callback without sending a waiting or queued key", async (t) => {
  const { context, requests, onAction } = actionShell(t);
  const armed = Promise.withResolvers();
  const arm = context.armGlowClickThrough;
  context.armGlowClickThrough = () => { arm(); armed.resolve(); };
  const waitingKey = onAction({ kind: "key" }).then(() => requests.push("send key"));
  await armed.promise;
  context.app.emit("before-quit", { preventDefault() { assert.fail("nothing needs stopping"); } });
  await assert.rejects(waitingKey, /desktop app is shutting down/);
  await assert.rejects(onAction({ kind: "type" }).then(() => requests.push("send type")), /desktop app is shutting down/);
  assert.deepEqual(requests, ["marker"], "neither the released key nor the queued type reaches the input backend");
});

for (const phase of ["capsule", "pointer"]) {
  test(`quitting while the real input callback awaits its ${phase} movement prevents input`, async (t) => {
    const { context, requests, onAction } = actionShell(t);
    const started = Promise.withResolvers();
    const waiting = Promise.withResolvers();
    const wait = () => { started.resolve(); return waiting.promise; };
    if (phase === "capsule") context.capsuleDodge = wait;
    else context.glowStepAside = wait;
    const action = onAction({ kind: "click" }).then(() => requests.push("click"));
    await started.promise;
    context.app.emit("before-quit", { preventDefault() { assert.fail("nothing needs stopping"); } });
    waiting.resolve();
    await assert.rejects(action, /desktop app is shutting down/);
    assert.deepEqual(requests, ["marker"]);
  });
}

test("closing only the glow still permits the real input callback to finish", async (t) => {
  const { context, requests, onAction } = actionShell(t);
  const armed = Promise.withResolvers();
  const arm = context.armGlowClickThrough;
  context.armGlowClickThrough = () => { arm(); armed.resolve(); };
  const action = onAction({ kind: "key" }).then(() => requests.push("send key"));
  await armed.promise;
  context.glowRearm.cancel();
  await action;
  assert.equal(context.quitting, false);
  assert.deepEqual(requests, ["marker", "send key"]);
});
