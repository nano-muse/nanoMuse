import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { HOST_FILES, waitForWindowsInstall } from "../out/windows-install.js";

const yaml = "dsh/node_modules/js-yaml/dist/js-yaml.mjs";
const runtime = "runtime/nanomuse.exe";
function partialInstall(t) {
  const root = mkdtempSync(join(tmpdir(), "nanoMuse install "));
  t.after(() => rmSync(root, { recursive: true, force: true }));
  const resources = join(root, "resources");
  const copy = (name, bytes = "present") => {
    const path = join(resources, name);
    mkdirSync(dirname(path), { recursive: true });
    writeFileSync(path, bytes);
  };
  for (const file of HOST_FILES) if (!file.includes("js-yaml")) copy(file);
  return { resources, copy };
}

test("opening a shortcut mid-update waits across the missing and empty YAML entry", async (t) => {
  const { resources, copy } = partialInstall(t);
  let messages = 0;
  let tick = 0;
  const result = await waitForWindowsInstall(resources, () => messages++, async () => {
    switch (++tick) {
      case 1: copy("dsh/node_modules/js-yaml/package.json"); copy(yaml, ""); break;
      case 2: copy(runtime); break;
      case 3: copy(yaml); break;
      case 4: copy("../Uninstall nanomuse-desktop.exe"); break;
      default: assert.fail("kept waiting after the files arrived");
    }
  });
  assert.equal(result, undefined);
  assert.equal(tick, 4, "the runtime executable alone precedes the rest of its files");
  assert.equal(messages, 1);
});

test("a finished install reports missing Host files but chat still works without Hands", async (t) => {
  const { resources, copy } = partialInstall(t);
  copy("../Uninstall nanomuse-desktop.exe");
  const check = () => waitForWindowsInstall(resources, assert.fail, assert.fail);
  assert.match(await check(), /js-yaml/);
  copy("dsh/node_modules/js-yaml/package.json");
  copy(yaml);
  assert.equal(await check(), undefined);
});

test("an interrupted update cannot keep the startup screen open forever", async (t) => {
  const { resources } = partialInstall(t);
  let polls = 0;
  const missing = await waitForWindowsInstall(resources, () => {}, async () => {
    assert.ok(++polls < 200);
  });
  assert.ok(polls > 1);
  assert.match(missing, /Uninstall/);
});
