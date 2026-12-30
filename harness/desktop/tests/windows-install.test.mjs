import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { HOST_FILES, waitForWindowsInstall } from "../out/windows-install.js";

const metadata = "dsh/node_modules/js-yaml/package.json";
const yaml = "dsh/node_modules/js-yaml/dist/js-yaml.mjs";
const runtime = "runtime/nanomuse.exe";
const uninstaller = "../Uninstall nanomuse-desktop.exe";
function partialInstall(t, name = "nanoMuse 桌面") {
  const root = join(mkdtempSync(join(tmpdir(), "nanoMuse install ")), name);
  t.after(() => rmSync(dirname(root), { recursive: true, force: true }));
  const resources = join(root, "resources");
  const pending = join(root, ".nanomuse-installing");
  const copy = (name, bytes = "present") => {
    const path = join(resources, name);
    mkdirSync(dirname(path), { recursive: true });
    writeFileSync(path, bytes);
  };
  for (const file of HOST_FILES) if (!file.includes("js-yaml")) copy(file);
  return { resources, copy, pending };
}

test("an installed Host opens immediately without an uninstaller or Hands", async (t) => {
  const { resources, copy } = partialInstall(t);
  copy(metadata);
  copy(yaml);
  const check = () => waitForWindowsInstall(resources, assert.fail, assert.fail);
  assert.equal(await check(), undefined);
  copy(uninstaller, "");
  assert.equal(await check(), undefined);
  copy("../Uninstall nanoMuse.exe");
  assert.equal(await check(), undefined);
});

test("a shortcut waits for verification even if an old uninstaller remains", async (t) => {
  const { resources, copy, pending } = partialInstall(t);
  copy(uninstaller);
  mkdirSync(pending);
  let messages = 0;
  let tick = 0;
  const result = await waitForWindowsInstall(resources, () => messages++, async () => {
    switch (++tick) {
      case 1: copy(metadata); copy(yaml, ""); break;
      case 2: copy(runtime); break;
      case 3: copy(yaml); break;
      case 4: rmSync(pending, { recursive: true }); break;
      default: assert.fail("kept waiting after the files arrived");
    }
  });
  assert.equal(result, undefined);
  assert.equal(tick, 4, "the Host entry points can arrive before the rest of the files");
  assert.equal(messages, 1);
});

test("a finished install reports the actual missing or empty Host file", async (t) => {
  const { resources, copy } = partialInstall(t);
  const check = () => waitForWindowsInstall(resources, assert.fail, assert.fail);
  assert.deepEqual(await check(), { missing: metadata });
  copy(uninstaller);
  copy(metadata);
  copy(yaml, "");
  assert.deepEqual(await check(), { missing: yaml });
});

test("an interrupted update cannot keep the startup screen open forever", async (t) => {
  const { resources, copy, pending } = partialInstall(t);
  mkdirSync(pending);
  copy(metadata);
  copy(yaml);
  let polls = 0;
  const result = await waitForWindowsInstall(resources, () => {}, async () => {
    assert.ok(++polls < 200);
  });
  assert.ok(polls > 1);
  assert.deepEqual(result, { pending: true });
});

test("unpacked apps also check the Host without an installer", async (t) => {
  const { resources, copy } = partialInstall(t, "win-unpacked");
  copy(metadata);
  copy(yaml);
  const check = () => waitForWindowsInstall(resources, assert.fail, assert.fail);
  assert.equal(await check(), undefined);
  copy(yaml, "");
  assert.deepEqual(await check(), { missing: yaml });
});
