// The shell uses the result of loading the actual Host window. No test listener is needed.
import assert from "node:assert/strict";
import { test } from "node:test";
import { isLoopbackUnreachable, loopbackBlockedText } from "../out/loopback.js";

test("a load failure naming ERR_ADDRESS_UNREACHABLE is recognized", () => {
  assert.equal(isLoopbackUnreachable(new Error("ERR_ADDRESS_UNREACHABLE (-109) loading 'http://127.0.0.1:38421/?token=x'")), true);
  assert.equal(isLoopbackUnreachable("ERR_ADDRESS_UNREACHABLE"), true);
  assert.equal(isLoopbackUnreachable(new Error("ERR_CONNECTION_REFUSED (-102) loading 'http://127.0.0.1:38421/'")), false);
  assert.equal(isLoopbackUnreachable(new Error("ERR_ABORTED (-3) loading 'http://127.0.0.1:38421/'")), false);
});

test("the URL and message text cannot change an unrelated error into a loopback failure", () => {
  assert.equal(isLoopbackUnreachable({ code: "ERR_ADDRESS_UNREACHABLE", url: "https://example.invalid/" }), false);
  assert.equal(isLoopbackUnreachable({ code: "ERR_ABORTED", message: "ERR_ADDRESS_UNREACHABLE" }), false);
  assert.equal(isLoopbackUnreachable("ERR_CONNECTION_REFUSED loading http://127.0.0.1:1/?token=ERR_ADDRESS_UNREACHABLE"), false);
  assert.equal(isLoopbackUnreachable(null), false);
});

test("the loopback text suggests checking direct connections in both languages", () => {
  const en = loopbackBlockedText(false);
  const zh = loopbackBlockedText(true);
  assert.match(en, /127\.0\.0\.1/);
  assert.match(en, /localhost/);
  assert.match(zh, /127\.0\.0\.1/);
  assert.match(zh, /localhost/);
  assert.notEqual(en, zh);
});
