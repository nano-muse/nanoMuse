import { statSync } from "node:fs";
import { join } from "node:path";
import { setTimeout as delay } from "node:timers/promises";

/** Also used by the installer to hash the files needed before the Host can start. */
export const HOST_FILES = [
  "dsh/node_modules/@deepseek-ai/dsh/lib/bin.js",
  "dsh/node_modules/@deepseek-ai/dsh-app-boot/lib/index.js",
  "dsh/node_modules/js-yaml/package.json",
  "dsh/node_modules/js-yaml/dist/js-yaml.mjs",
  "dsh/node_modules/dsh-nanomuse/lib/index.js",
];

function present(path: string): boolean {
  try {
    const st = statSync(path);
    return st.isFile() && st.size > 0;
  } catch {
    return false;
  }
}

// A shortcut can open Electron while NSIS is still copying resources. The
// uninstaller is written *after* verification. Do not touch the profile or
// launch a Host against a partial tree. An absent optional Hands runtime
// alone must never prevent a chat from opening.
export async function waitForWindowsInstall(
  resources: string,
  onWaiting: () => void,
  wait: () => Promise<void> = () => delay(1000),
): Promise<string | undefined> {
  const uninstaller = join(resources, "..", "Uninstall nanomuse-desktop.exe");
  for (let attempt = 0; ; attempt++) {
    const missing = HOST_FILES.find((name) => !present(join(resources, name)));
    if (!missing && present(join(resources, "runtime", "nanomuse.exe"))) return;
    if (present(uninstaller) || attempt >= 120) return missing;
    if (!attempt) onWaiting();
    await wait();
  }
}
