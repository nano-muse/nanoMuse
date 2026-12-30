import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

// Exercise the injected scripts themselves. Native file and revision checks run in XCTest and JUnit.
const path = "/workspace/spaces/目录 1/index.html";
for (const [platform, file] of [
  ["Android", "android/app/src/main/java/io/github/nanomuse/ui/library/SpaceBridge.kt"],
  ["iOS", "ios/NanoMuse/NanoMuseSpaceBridge.swift"],
]) {
  const source = readFileSync(new URL("../../android/src/" + file, import.meta.url), "utf8")
    .split('"""')[1].replace('${JSONObject.quote(path)}', JSON.stringify(path))
    .replace("\\(path)", JSON.stringify(path)).replaceAll("$token:", "token:");

  test(platform + " keeps a rejected draft independent of later edits and reads", async () => {
    const calls = [];
    let stored = "missing:null";
    function request(body) {
      calls.push(body);
      if (body === "get") return stored;
      if (body === 'set:missing:{"n":0}') return "first";
      if (body === 'set:first:{"n":1}') return "second";
      throw new Error("conflict");
    }
    const window = {
      webkit: { messageHandlers: { nmSpaceMessages: { postMessage: async body => request(body) } } },
      nmSpaceMessages: {
        postMessage(message) {
          const [, id, body] = /^token:([0-9]+):([\s\S]+)$/.exec(message);
          queueMicrotask(() => {
            let result;
            try { result = "ok:" + request(body); }
            catch (error) { result = "error:" + error.message; }
            this.onmessage({ data: id + ":" + result });
          });
        },
      },
    };
    const inject = (location, top = 0) => vm.runInNewContext(source, { window, location, self: 0, top });
    const local = { protocol: "file:", host: "", pathname: encodeURI(path) };
    inject({ ...local, protocol: "https:" });
    inject({ ...local, pathname: "/chat.html" });
    if (platform === "Android") inject(local, 1);
    assert.equal(window.nanoMuseSpace, undefined);
    inject(local);
    const space = window.nanoMuseSpace;
    assert.equal(await space.getState(), null);
    await space.setState({ n: 0 });
    await space.setState({ n: 1 });

    stored = 'agent:{"n":2}';
    const draft = { n: 3, note: "a:b\n汉字" };
    const json = JSON.stringify(draft);
    const pending = space.setState(draft);
    draft.n = 42;
    let unsaved;
    await assert.rejects(pending, error => {
      unsaved = error.unsavedValue;
      return error.code === "conflict";
    });
    assert.equal(calls.at(-1), "set:second:" + json);
    await assert.rejects(space.setState(unsaved), /conflict/);
    assert.equal(calls.at(-1), "set:second:" + json);
    assert.equal((await space.getState("../other")).n, 2);
    assert.equal(JSON.stringify(unsaved), json);

    const before = calls.length;
    const cyclic = {};
    cyclic.self = cyclic;
    for (const value of [cyclic, undefined, 1n, Symbol(), NaN, Infinity, { x: undefined }, [() => {}], "a".repeat(1048576)]) {
      await assert.rejects(space.setState(value));
    }
    assert.equal(calls.length, before);
  });
}
