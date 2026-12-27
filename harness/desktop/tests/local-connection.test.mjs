import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { test } from "node:test";
import { setImmediate as drain } from "node:timers/promises";
import { runInNewContext } from "node:vm";
import { localConnectionSource } from "../scripts/local-connection.mjs";

test("staging refuses a changed or ambiguous connection watcher", () => {
  const source = "const handle = { isLoopback: true, stopNetworkWatch: watchBrowserNetwork(controller) };";
  const next = localConnectionSource(source);
  assert.equal(localConnectionSource(next), next);
  assert.throws(() => localConnectionSource(""), /watcher changed/);
  assert.throws(() => localConnectionSource(next + source), /watcher changed/);
});

// Installer builds stage the actual browser plugin before running the desktop
// tests. A shell-only checkout doesn't install the Harness.
const client = new URL("../dsh/node_modules/@deepseek-ai/dsh-client-connection/lib/client.js", import.meta.url);
test("offline startup connects to the bundled Host but suspends remote connections", {
  skip: !existsSync(client) && "requires a staged Harness",
}, async () => {
  const source = readFileSync(client, "utf8");
  for (const hostname of ["127.0.0.1", "[::1]", "localhost", "remote.invalid"]) {
    const browser = new EventTarget();
    browser.navigator = { onLine: false };
    let connection;
    browser.__ModuleLoader__ = {
      load({ factory }) {
        factory().apply({ provide(_key, service) { connection = service; } });
      },
    };
    runInNewContext(source, { window: browser, location: { hostname }, AbortController, setTimeout, clearTimeout });
    let attempts = 0;
    const detach = connection.registerGenerationSource((signal, ready) => new Promise((resolve) => {
      attempts++;
      signal.addEventListener("abort", () => resolve(), { once: true });
      ready({});
    }));
    const owner = connection.start({});
    try {
      await drain();
      const remote = hostname === "remote.invalid";
      assert.equal(attempts, remote ? 0 : 1, hostname);
      assert.equal(connection.state.getSnapshot(), remote ? "disconnected" : "connected", hostname);
    } finally {
      owner.stop();
      detach();
    }
  }
});
