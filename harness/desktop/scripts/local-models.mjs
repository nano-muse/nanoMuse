// pi-ai's OpenAI client requires a key even for servers that do not authenticate.
// Apply the placeholder at dispatch, after Harness has resolved both named keys
// and stored provider credentials. Never put it in settings or the credential store.
import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

function localModelApi(spec, api) {
  if (spec.api !== "openai-completions" || spec.namesCredential || !spec.baseURL) return api;
  if (!["ollama", "lm-studio", "vllm"].includes(spec.provider)) {
    if (!/^custom(?:-\d+)?$/.test(spec.provider) || !URL.canParse(spec.baseURL)) return api;
    const { hostname, protocol } = new URL(spec.baseURL);
    if (protocol !== "http:" && protocol !== "https:") return api;
    if (!/^(?:127\.\d+\.\d+\.\d+|\[::1\]|(?:.+\.)?localhost)$/.test(hostname)) return api;
  }
  const localOptions = (options) => {
    if (options?.apiKey !== undefined || Object.keys(options?.headers ?? {}).some(
      (name) => /^(?:authorization|cf-aig-authorization)$/i.test(name),
    )) return options;
    return { ...options, apiKey: "local" };
  };
  return {
    ...api,
    stream: (model, context, options) => api.stream(model, context, localOptions(options)),
    streamSimple: (model, context, options) => api.streamSimple(model, context, localOptions(options)),
  };
}

const original = "api: factory()";
const patched = `api: (${localModelApi.toString()})(spec, factory())`;

export function localModelsSource(source) {
  const before = source.split(original).length - 1;
  const after = source.split(patched).length - 1;
  if (before + after !== 1) {
    throw new Error("The Harness provider factory changed; review local model handling.");
  }
  return source.replace(original, () => patched);
}

export function patchLocalModels(stage) {
  const root = join(stage, "node_modules", "@deepseek-ai", "dsh-llm-pi-ai");
  const { version } = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
  if (version !== "0.2.0-rc.2") throw new Error(`Review local model handling for dsh-llm-pi-ai ${version}.`);
  const path = join(root, "lib", "index.js");
  const source = readFileSync(path, "utf8");
  const next = localModelsSource(source);
  if (next !== source) writeFileSync(path, next);
}
