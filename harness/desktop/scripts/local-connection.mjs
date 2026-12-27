// The bundled Host serves the window over loopback even when the OS has no
// network. Leave the Harness's retries intact if the Host itself restarts.
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const watch = "stopNetworkWatch: watchBrowserNetwork(controller)";
const local = "stopNetworkWatch: handle.isLoopback ? () => {} : watchBrowserNetwork(controller)";

export function localConnectionSource(source) {
  const original = source.split(watch).length - 1;
  const patched = source.split(local).length - 1;
  if (original + patched !== 1 || !source.includes("const handle = {") || !source.includes("isLoopback:")) {
    throw new Error("The Harness connection watcher changed; review local connection handling.");
  }
  return source.replace(watch, local);
}

export function patchLocalConnection(stage) {
  const root = join(stage, "node_modules", "@deepseek-ai", "dsh-client-connection");
  const { version } = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
  if (version !== "0.2.0-rc.2") throw new Error(`Review local connection handling for dsh-client-connection ${version}.`);
  const path = join(root, "lib", "client.js");
  const source = readFileSync(path, "utf8");
  const next = localConnectionSource(source);
  if (next !== source) writeFileSync(path, next);
}
