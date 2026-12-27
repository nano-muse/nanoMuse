import assert from "node:assert/strict";
import { test } from "node:test";
import { localModelsSource } from "../scripts/local-models.mjs";

test("staging local model support is idempotent and rejects unexpected provider factories", () => {
  const source = "return createProvider({ api: factory() });";
  const next = localModelsSource(source);
  assert.notEqual(next, source);
  assert.equal(localModelsSource(next), next);
  assert.throws(() => localModelsSource("api: newFactory()"), /factory changed/);
  assert.throws(() => localModelsSource(source + next), /factory changed/);
});
