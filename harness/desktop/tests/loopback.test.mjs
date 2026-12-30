// The loopback self-test before the Host starts (src/loopback.ts): a machine whose loopback
// is intercepted must fail with the explanation, not Chromium's ERR_ADDRESS_UNREACHABLE.
// Run after `tsc -p tsconfig.json`.
import assert from "node:assert/strict";
import { test } from "node:test";
import { isLoopbackUnreachable, loopbackBlockedText, loopbackWorks } from "../out/loopback.js";

test("a listener on 127.0.0.1 accepts a connection from this machine", async () => {
  assert.equal(await loopbackWorks("127.0.0.1"), true);
});

test("an address this machine does not hold does not connect", async () => {
  assert.equal(await loopbackWorks("192.0.2.1", 300), false);
});

test("a load failure naming ERR_ADDRESS_UNREACHABLE is recognized", () => {
  assert.equal(isLoopbackUnreachable(new Error("ERR_ADDRESS_UNREACHABLE (-109) loading 'http://127.0.0.1:38421/?token=x'")), true);
  assert.equal(isLoopbackUnreachable("ERR_ADDRESS_UNREACHABLE"), true);
  assert.equal(isLoopbackUnreachable(new Error("ERR_CONNECTION_REFUSED (-102) loading 'http://127.0.0.1:38421/'")), false);
  assert.equal(isLoopbackUnreachable(new Error("ERR_ABORTED (-3) loading 'http://127.0.0.1:38421/'")), false);
});

test("the blocked-loopback text names the cause and the fix in both languages", () => {
  const en = loopbackBlockedText(false);
  const zh = loopbackBlockedText(true);
  assert.match(en, /127\.0\.0\.1/);
  assert.match(en, /Proxifier/);
  assert.match(en, /TUN/);
  assert.match(zh, /127\.0\.0\.1/);
  assert.match(zh, /Proxifier/);
  assert.match(zh, /TUN/);
  assert.notEqual(en, zh);
});
