import { existsSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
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

// NSIS holds this directory only while copying and verifying the payload.
// Neither the uninstaller nor the optional Hands runtime is needed for chat.
export async function waitForWindowsInstall(
  resources: string,
  onWaiting: () => void,
  wait: () => Promise<void> = () => delay(1000),
): Promise<{ missing: string } | { pending: true } | undefined> {
  const pending = join(dirname(resources), ".nanomuse-installing");
  for (let attempt = 0; attempt < 120 && existsSync(pending); attempt++) {
    if (!attempt) onWaiting();
    await wait();
  }
  const missing = HOST_FILES.find((name) => !present(join(resources, name)));
  if (missing) return { missing };
  if (existsSync(pending)) return { pending: true };
}
