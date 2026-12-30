# Configuration

nanoMuse reads one TOML file. `nanomuse config init` writes a commented copy of [`config/config.example.toml`](../config/config.example.toml) to `config/config.toml`; `nanomuse config show` prints the effective settings with secrets masked.

Search order:

1. `--config PATH` / `NANOMUSE_CONFIG`
2. `./config/config.toml`
3. `~/.nanomuse/config.toml`

Any string value may contain `${VAR}` or `${VAR:-default}`; it is replaced with the environment variable when the file is loaded, so API keys never need to be written down. `api_key`, `address` and `password` may also be `{{vault:NAME}}`: the value is read from the encrypted vault when the client is built, never shown to the model.

Three layers, later ones win: the file, then environment overrides, then whatever was changed in the app's *Connections* screen (`<data_dir>/app-settings.json`: model, email servers, browser switch, MCP servers added from the phone). That last file only ever refers to secrets as `{{vault:NAME}}`.

A key the runtime has no setting for (a misspelt `modle`, a key from another version) is ignored and the default applies; the loader says so in the log with the key's path (`llm.modle`), and `nanomuse doctor` lists such keys as a problem. Free-form tables (`[llm.extra_headers]`, an MCP server's `env` and `headers`) and the `[channels.<name>]` tables of [channels.md](channels.md) take any key.

Calendar drafts with the same day and title receive numbered filenames such as `calendar/<date>-<title>-2.ics`; earlier drafts stay intact.

On Windows, private runtime files such as saved configuration, credentials and calendar
caches receive access permissions for the current process user's SID, avoiding ambiguous
account names. If the process token cannot be read, nanoMuse uses `USERDOMAIN\USERNAME`,
or `USERNAME` when no domain is available. POSIX systems continue to use mode `0600`.

## Environment overrides

These win over the file. They cover the settings people change most often and what Docker needs.

| Variable | Setting |
|---|---|
| `NANOMUSE_LLM_PROVIDER`, `NANOMUSE_LLM_MODEL`, `NANOMUSE_LLM_BASE_URL`, `NANOMUSE_LLM_API_KEY`, `NANOMUSE_LLM_TOOL_MODE`, `NANOMUSE_LLM_VISION`, `NANOMUSE_LLM_IMAGE_MODEL`, `NANOMUSE_LLM_VIDEO_MODEL`, `NANOMUSE_LLM_VIDEO_BASE_URL` | `[llm]` (`video_base_url`: the asynchronous video API on another host than the chat model's; a relaying host such as the showcase gateway names itself here) |
| `DEEPSEEK_API_KEY`, `OPENAI_API_KEY` | used as `llm.api_key` when it is empty: DeepSeek's for a `*.deepseek.com` `base_url`, OpenAI's for every other host (OpenAI itself, OpenRouter, a gateway, vLLM) |
| `NANOMUSE_DATA_DIR` | `data_dir` (default `~/.nanomuse`) |
| `NANOMUSE_WORKSPACE` | `agent.workspace` (default: `./workspace` when the current directory has one, else `<data_dir>/workspace`) |
| `NANOMUSE_SENTINEL_MODE` | `sentinel.mode` |
| `NANOMUSE_SEARCH_PROVIDER`, `NANOMUSE_SEARCH_API_KEY`, `NANOMUSE_SEARCH_BASE_URL` | `[connectors.search]` |
| `NANOMUSE_SERVER_HOST`, `NANOMUSE_SERVER_PORT`, `NANOMUSE_SERVER_TOKEN` | `[server]` |
| `NANOMUSE_BROWSER_ENABLED=1` | `browser.enabled = true` (only ever turns it on; the browser Docker image sets it; the phone sets it through `NANOMUSE_DEVICE`) |
| `NANOMUSE_BROWSER_BACKEND` | `browser.backend`: `auto`, `playwright` or `device` |
| `NANOMUSE_GUI_ENABLED=1`, `NANOMUSE_GUI_PROVIDER`, `NANOMUSE_GUI_MODEL`, `NANOMUSE_GUI_BASE_URL`, `NANOMUSE_GUI_API_KEY` | `[gui]`: operating the phone, and the model that does it |
| `NANOMUSE_IMAGE_PROVIDER`, `NANOMUSE_IMAGE_MODEL`, `NANOMUSE_IMAGE_BASE_URL`, `NANOMUSE_IMAGE_API_KEY`; the same with `VIDEO` | the [`[image]` and `[video]` slots](#image-and-video): where pictures and clips come from |
| `NANOMUSE_VAULT_KEY` | Fernet key for the vault (default: `<data_dir>/vault.key`) |
| `NANOMUSE_CLOUD_BASE_URL`, `NANOMUSE_CLOUD_REQUIRED`, `NANOMUSE_CLOUD_SYNC` | `[cloud]`: the relay a hosted runtime signs in against, whether a nanoMuse Cloud account is required, and the default for *Sync conversations between my devices* (`sync`, on unless set to `0`; the person's switch in *Settings → Data controls*, once touched, is what counts; [every-device.md](every-device.md#the-same-conversations-everywhere)) ([cloud.md](cloud.md); the relay's own variables are in [cloud/README.md](../cloud/README.md)) |
| `NANOMUSE_HUB_NAME` | `hub.name`, what this device is called on the other devices |
| `NANOMUSE_CLOUD_KEY`, `NANOMUSE_CLOUD_HINT`, `NANOMUSE_CLOUD_CHANNEL`, `NANOMUSE_ONBOARDED` | a hosted runtime (nanoMuse Web) starts signed in: the gateway that made the container hands over the account key (it goes into the vault like one typed in), the masked identifier and channel for the account page, and whether the first run is already done; nothing happens when the vault already holds a key |
| `NANOMUSE_IN_CONTAINER=1` | says the runtime is inside a container (the image sets it; `/.dockerenv` is read too), so `sandbox.mode = auto` treats the container as the box instead of reporting bubblewrap missing |
| `NANOMUSE_CODING_HOME` | where the coding CLIs' own homes (`~/.codex`, `~/.claude`, …) are looked for, default the user's home ([coding-agents.md](coding-agents.md)) |
| `NANOMUSE_LOG_LEVEL` | `log_level` |

For the root Docker compose file, `NANOMUSE_RUNTIME_PORT` selects the web app's published host port (default 8787). It is a compose variable, not a runtime setting or a replacement for `NANOMUSE_SERVER_PORT`; see [deployment.md](deployment.md#docker).

## `[llm]`

```toml
[llm]
provider      = "openai"           # "openai" = Chat Completions, "openai_responses" = Responses API;
                                   # "chatgpt" = a ChatGPT plan (below); or a catalogue id such as "bailian"
model         = "deepseek-flash"
base_url      = "https://api.deepseek.com"
api_key       = "${DEEPSEEK_API_KEY}"
max_tokens    = 4096
temperature   = 0.3
timeout       = 180                # seconds per request
max_retries   = 5                  # exponential back-off on 429 / 5xx / timeouts
stream        = true
tool_mode     = "auto"             # "auto" | "native" | "prompt"; see below
vision        = "auto"             # pictures attached in chat go to the model: "auto" | "on" | "off"
pass_reasoning = false             # send reasoning_content back with assistant turns (some DeepSeek endpoints)
extra_headers = {}                 # e.g. { "X-End-User-Id" = "nanomuse" }
extra_body    = {}                 # e.g. { "thinking" = { "type" = "enabled" } }
proxy         = ""                 # an HTTP(S) or SOCKS proxy for this slot only, e.g. "http://127.0.0.1:7890"
image_model   = ""                 # the older way to name the avatar studio's picture model on this host; see [image] below
video_model   = ""                 # the same for clips
video_base_url = ""                # the asynchronous video API when it is not on this host (a relaying gateway)
```

`proxy` sends this slot's requests (and, for a `chatgpt` slot, the sign-in's token refresh) through that proxy and ignores the environment's `HTTPS_PROXY` for them; empty, the environment decides. It never applies to nanoMuse Cloud or the hub. (The phones have the same switch under *Settings → Network*; [own-key.md](own-key.md#when-the-provider-cannot-be-reached).)

Provider recipes:

For Chat Completions and Responses requests to `api.openai.com`, the Python runtime sends a stable `prompt_cache_key` per conversation, or per client instance for calls outside a conversation. An explicit `extra_body.prompt_cache_key` takes precedence. Other API hosts receive no automatically generated cache key. This groups related requests for [OpenAI prompt caching](https://developers.openai.com/api/docs/guides/prompt-caching); cache hits and savings depend on the model, matching prompt prefixes and the provider's cache state.

| Provider | `model` | `base_url` | Notes |
|---|---|---|---|
| DeepSeek | `deepseek-flash` | `https://api.deepseek.com` | default |
| Kimi (Moonshot) | `kimi-k2.6` | `https://api.moonshot.cn/v1` | |
| 阿里云百炼 (Alibaba Cloud Bailian) | `deepseek-v4.1-flash` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | mainland China; the hands model `qwen3.8-27b` is on the same endpoint |
| GLM (智谱) | `glm-5.3` | `https://open.bigmodel.cn/api/paas/v4` | |
| 豆包 (火山方舟) | your endpoint id | `https://ark.cn-beijing.volces.com/api/v3` | models are versioned deployments; the app lists yours |
| MiniMax | `MiniMax-M3` | `https://api.minimaxi.com/v1` | |
| OpenAI | `gpt-5.4-mini` | `https://api.openai.com/v1` | `provider = "openai_responses"` also works |
| OpenRouter | `deepseek/deepseek-v4.1-flash` | `https://openrouter.ai/api/v1` | outside mainland China; the hands model `qwen/qwen3.8-27b` is on the same endpoint |
| Ollama | `qwen3:8b` | `http://localhost:11434/v1` | `api_key = "ollama"`; see [Local models](#local-models) |
| vLLM / LM Studio | your served name | `http://localhost:8000/v1` | set `tool_mode = "prompt"` if the server ignores `tools` |
| Company gateway | as required | as required | use `extra_headers` / `extra_body`; pick the provider by the API shape the gateway speaks |

The same presets are offered in the web console (*Connections → Chat model*, and on first run), each with a link to where its key comes from; the exact hostnames live in `PROVIDERS` in `nanomuse/server/connections.py`. A `base_url` saved from the app that has no path gains `/v1` (`http://host:8000` → `http://host:8000/v1`); the presets' own hosts are kept as they are. Ollama and custom endpoints may have no key. Custom endpoints added from the web console are a list (`endpoints` in `app-settings.json`, each `{id, label, base_url, api_key, models}` with the key in the vault as `ENDPOINT_<ID>_API_KEY`); a slot set on one of them carries its address and that vault reference, so this file never needs to know about the list ([web.md](web.md#where-it-shows)). A `[llm]` chat model set here on an unlisted host stays as it is; only one set from the app is moved into the list.

`provider` may also be an id from the provider catalogue, [`nanomuse/llm/providers.json`](../nanomuse/llm/providers.json) (`bailian`, `deepseek`, `moonshot`, `zhipu`, `openrouter`, `openai`, `gemini`, …), in which case `base_url` and, when empty, `model` fill in from the catalogue and only `api_key` is yours. The catalogue also says what each provider's key covers (chat, the hands, pictures, clips); `GET /api/providers` on the server reports which slots use which provider and what that leaves uncovered, and the app shows one sentence for a feature nothing covers ([own-key.md](own-key.md)).

### A ChatGPT plan instead of a key

```toml
[llm]
provider = "chatgpt"     # the sign-in from `nanomuse chatgpt login`; no base_url, no api_key
model    = ""            # empty → gpt-5.6-sol (also gpt-6.1-sol, gpt-6-sol, gpt-6-luna, gpt-6-astra, gpt-5.4, gpt-5.4-mini)
```

A person with a ChatGPT plan (Plus, Pro, Team) can let nanoMuse use it for chat and for the hands, the way OpenAI's own Codex CLI does: `nanomuse chatgpt login` opens OpenAI's sign-in page in the browser (PKCE, the same client id, scopes and redirect as Codex), waits for the callback on port 1455 of the machine the runtime runs on, and stores the tokens in `<data_dir>/chatgpt.json` (mode 0600), refreshed before they expire. `nanomuse chatgpt status` says who is signed in and until when (never the tokens); `nanomuse chatgpt logout` deletes the store. The same three steps are on the web console's *Connections* screen (*Or sign in with a ChatGPT plan*), which calls `POST /api/chatgpt/login`, `GET /api/chatgpt/status` and `POST /api/chatgpt/logout` on the runtime ([web.md](web.md)). After a sign-in nothing switches by itself: set `provider = "chatgpt"` here, pick *Use it for the chat* on the web, or `PUT /api/connections/llm {"provider": "chatgpt"}`. `[gui] provider = "chatgpt"` works the same way for the hands.

What it covers: chat and vision (the hands read screenshots). The Codex backend has no image or video endpoints, so pictures and clips still want a key: an `[image]` or `[video]` slot below, or a chat provider whose host draws. `base_url` and `api_key` in a `chatgpt` slot are ignored, with a warning in the log.

**The honest line**, printed on every login: *OpenAI's terms cover using a ChatGPT plan inside OpenAI's own Codex; other apps have had this access cut off before (OpenCode, January 2026). If it stops working, an API key does.*

**The callback has to reach the runtime.** OpenAI sends the browser back to `http://localhost:1455/auth/callback`, so the browser must be on the machine the runtime runs on (or forward that port to it). When it is not (a runtime on a server, the console open on a laptop), the sign-in page still works; the browser then lands on an address that does not answer. Copy that whole address (`http://localhost:1455/auth/callback?code=…&state=…`) out of the address bar and give it to the runtime: the CLI asks for it when the port is busy or nothing arrives in time; with `--json` it reads one line from stdin; the web console's card has a box for it; the server takes `POST /api/chatgpt/callback {"url": "<the address>"}` while a login started from `/api/chatgpt/login` is waiting. A `state` that is not the pending login's is refused (400 `state_mismatch`) and nothing is exchanged. `nanomuse chatgpt proxy` serves the sign-in as a loopback OpenAI-compatible endpoint (`GET /v1/models`, `POST /v1/chat/completions`, `GET /v1/usage`, a local bearer token) for other programs on the same machine; `--proxy` (or `[llm] proxy`) sends its upstream calls through a proxy.

On desktop, completing browser authorization saves the sign-in; the ChatGPT models appear after the local proxy starts. `nanomuse chatgpt proxy --json` reports a `ready` event containing its model list, which the desktop uses to register the provider. The list comes from OpenAI when available, with the built-in list as a fallback.

**What is left of the plan.** OpenAI counts a plan's use in two windows (a few hours and a week) and says so in the response headers of every Codex call (`x-codex-primary-used-percent`, `…-window-minutes`, `…-reset-after-seconds`, the same for `secondary`) and on `GET https://chatgpt.com/backend-api/wham/usage`, the endpoint Codex CLI's `/status` reads. `nanomuse chatgpt usage` prints both windows (`--json` for the raw `{label, plan, limits}`), the runtime serves them at `GET /api/chatgpt/usage` for the console, and the loopback proxy at `GET /v1/usage`; the runtime also keeps the headers of the last call (`CodexClient.limits`). Nothing is cached longer than a minute.

**When it fails.** A Codex call that cannot get through is one of a few sentences, never the socket's text: *chatgpt.com cannot be reached from this network* (DNS, connect, TLS, a timeout, or an HTML page where JSON was due: an interception page), *OpenAI does not serve this region* (HTTP 403 `unsupported_country_region_territory`), *The ChatGPT sign-in is no longer valid. Sign in again* (401), *The ChatGPT plan has nothing left for now* (a 429 that names a usage limit, with OpenAI's own words and `Retry-After` after it) and *Too many requests at once* (any other 429). The loopback proxy returns them with a machine code in `error.code` (`unreachable`, `region_blocked`, `not_signed_in`, `quota`, `rate_limited`, `upstream`) so a client can act on them; the phones show the same sentences as a card ([own-key.md](own-key.md#when-the-provider-cannot-be-reached)).

### Tool calling modes

| `tool_mode` | What happens |
|---|---|
| `auto` (default) | The API's function calling. If the endpoint *rejects* the `tools` field (Ollama for a model without a tool template ("does not support tools"), vLLM started without a tool parser), nanoMuse logs one warning and describes the tools in the prompt for the rest of the run. |
| `native` | Always the function-calling API; a rejection is an error. |
| `prompt` | Tools are described in the system prompt and calls are parsed from `<tool_call>` blocks. The only mode that works with endpoints that silently *ignore* `tools` (no error, the model just never calls anything); some "agent app" gateways do this. |

In `prompt` mode, and in `auto` after it falls back, earlier tool calls and results are sent as plain text. This includes requests that offer no tools, such as the summary at `max_steps`.

### Pictures

Pictures the user attaches in chat are sent to the model as image content (Chat Completions `image_url` parts, Responses `input_image`), scaled to 1568 px on the long side first. `vision = "auto"` (the default) sends them and, when the endpoint refuses a request with images (DeepSeek, Ollama for a model without vision: "model does not support multimodal requests"), sends the same request with the text only, drops pictures for the rest of the run, and the app tells the user once; the message the model gets then says which pictures it cannot see, so it does not describe what it never saw. `on` sends them always and a refusal is an error. `off` never sends them: the model gets the file names, and text files, PDFs and spreadsheets it reads with `files` either way. Vision models that work here: GPT-4o and later, Claude through an OpenAI-compatible gateway, Gemini, Qwen-VL, `qwen3.8-*`, `gemma3` and `llava` on Ollama. Some ids are known in advance, so no request is wasted: DeepSeek models are text-only unless the id contains `v4.1`, `vision` or `ocr`; `qwen*-vl` and `qwen3.8-*` see.

### Local models

Ollama serves an OpenAI-compatible API at `http://localhost:11434/v1`; models with a tool template (Qwen 3, Llama 3.1+, Mistral, DeepSeek-R1 distills) call tools natively, the rest work through `auto`'s prompt fallback. [`scripts/provider_check.py`](../scripts/provider_check.py) runs five everyday tasks (chat, a calculation through `python_execute`, writing a file, remembering a preference, a multi-step job) against any model; results on an RTX 4070 (12 GB), Ollama 0.34:

| Model | Tool calling | provider_check | Notes |
|---|---|---|---|
| `qwen3:8b` | native (also 5/5 with `tool_mode = "prompt"`) | 5/5 | the default preset; 7–20 s per task |
| `llama3.2:3b` | native | 5/5 | often writes the call as a bare JSON object in the text and double-escapes newlines in file content; both are repaired (see below) |
| `gemma3:4b` | prompt, via the `auto` fallback | 5/5 | Ollama rejects `tools` for it; emits ```` ```tool_call ```` fences, which the prompt parser accepts |
| DeepSeek V4.1 Flash (hosted) | native | 5/5 | 1–4 s per task |

Small models bend the protocol in predictable ways, and nanoMuse meets them halfway rather than failing the task: a reply that is a bare or fenced JSON object naming one of the tools (with an arguments object) counts as a tool call in every mode; JSON strings may contain real newlines; `files.write` turns a one-line text with two or more spelled-out `\n` into lines (code, which has real newlines, is never touched). A quoted JSON object with other keys stays text.

Set `max_tokens` to what the model can produce in one turn (4096 is fine for these) and keep `agent.max_context_messages` modest: a local 8B model with an 8k context window fills up fast once tool results start coming back.

Models that emit `<think>…</think>` inside the content are handled: the reasoning is separated and shown only with `agent.show_thinking = true`. With that switch on, reasoning a provider streams (`reasoning_content` on a Chat Completions chunk, the reasoning deltas of the Responses API) is shown while the model thinks, in the console under a dim `⌗` line and in the web console's bubble, and folds into *Show thinking* once the answer begins; only the finished reasoning is kept with the reply.

## `[image]` and `[video]`

Where the avatar studio's pictures and the avatar's clips come from when it is not the chat model's host. Both slots empty (the default) follow one order (the Models contract, 0.1.41): the chat provider's own media model when it has one (any catalogue provider with `image` / `video`, using its corresponding default; `[llm] image_model` / `video_model` still name another), then a signed-in relay only when its live menu explicitly offers that media kind, then the first provider of your own that does. Version 1.0.10 uses the [Cloud web tools](cloud.md) for hosted pictures and character video. A self-hosted relay can enable its own media proxy. Set a slot to draw somewhere else, or to draw at all when the chat model is DeepSeek, a ChatGPT plan or a local model:

```toml
[image]
provider = "zhipu"                    # a catalogue id: bailian | zhipu | siliconflow | volcengine | openai | gemini | openrouter | xai
model    = ""                         # empty → the catalogue's default for that provider
api_key  = "{{vault:IMAGE_API_KEY}}"  # empty → the chat model's key when the host is the same
```

```toml
[video]
provider = "bailian"                  # clips speak Bailian's video API this round; the other vendors' video models are behind task APIs not wired yet
model    = ""                         # empty → the catalogue's default (wan2.2-i2v-flash)
api_key  = "{{vault:VIDEO_API_KEY}}"
```

`base_url` may be given instead of `provider` for a host the catalogue does not list; `api_key` goes to that host (a `[video]` host of its own gets the `[video]` key, not the picture host's). A capability nothing configured covers is unavailable with one sentence that names who could (*Pictures need a provider with image models: Alibaba Cloud Bailian, Zhipu GLM, SiliconFlow or Volcengine Ark (how: docs/own-key.md)* on the mainland, OpenRouter, OpenAI, Google Gemini or xAI Grok elsewhere, in English or Chinese after `[agent] language`), in the avatar studio, under *Making pictures* and *Making clips* in Connections, and in `GET /api/providers`. The sentences and the capabilities come from the catalogue, so they change when it does.

The app layer sets the same slots: `PUT /api/connections/image` and `PUT /api/connections/video` take `provider` (a catalogue id, or `openai` / `openai_responses` with a `base_url`), `model` (empty: the catalogue's default), `base_url` and `api_key` (into the vault as `IMAGE_API_KEY` / `VIDEO_API_KEY`, or a `{{vault:NAME}}` reference kept as written; `""` removes it), write the `image` / `video` objects of `app-settings.json` with the same four keys, layered over this file like the rest, and answer the slot as set plus what it resolves to (`effective_provider`, `effective_model`, `effective_source`: `app`, `config`, `chat` or `cloud`); `GET /api/connections/image` and `/video` answer the same, and `GET /api/connections` carries both. All four empty clears the slot. A provider the catalogue lists without the capability is refused with 400 and the one sentence (`DeepSeek has no image models; Pictures need …`), as is the ChatGPT sign-in; a local server or a host the catalogue does not know passes, since it has what you installed. The web console's *Making pictures* and *Making clips* rows are these routes ([web.md](web.md)).

## `[agent]`

```toml
[agent]
name                 = "nanoMuse"      # what the agent calls itself (the app's profile overrides this)
max_steps            = 30              # tool calls per turn before it must wrap up
# workspace          = "./workspace"   # the only directory the files tool can touch; default ./workspace if present here, else <data_dir>/workspace
extra_roots          = []              # directories outside the workspace the files tool may read and write, e.g. ["~/Documents/notes"]; writable inside the sandbox too
language             = "auto"          # or a fixed language: "English", "中文", ...
max_context_messages = 80
max_context_images   = 4               # screenshots kept in the request: the newest N; 0 keeps all
show_thinking        = false
user_profile         = ""              # free text injected into the system prompt
instructions         = ""              # extra rules appended to the system prompt
```

On Windows, the runtime's `files` tool and hub file actions reject reserved device names
(including `NUL.txt`) and path components ending in a dot or space. Choose another name
instead of relying on Windows to rename it. Other platforms retain their own filename rules.

With `language = "auto"` the system prompt names the reply language and tells the model to answer in it: the language of the client's screens when the client sends one with the message (the web console does, as `language` on `POST /api/threads/{id}/send`; a `task` over the hub may), else the language of the latest user message, detected by script. A generic "reply in the user's language" instruction turned out to be unreliable with some models; naming it works. A fixed `language` wins over both.

`max_context_images` is for the hands. A run on a screen appends a screenshot per step and the whole conversation goes up again on every step, so a dozen full-size pictures had passed the relay's body limit (413 `too_large`, 0.1.37). Only the newest four travel now, each downscaled to at most two megapixels; the older ones are replaced by a one-line note so the model still knows a screenshot was there. The desktop app's harness counts bytes rather than pictures (its adapter takes no count): the base64 of a request's pictures is held to 2 MiB, about the newest four to eight screenshots, the older ones replaced by a line the same way.

`max_context_messages` trims older history at a user-message boundary when possible. If a single turn fills the window, or the only boundary left is the newest message, as in the turn after a long one, the runtime keeps the newest messages plus the complete tool exchange at the cutoff. This can exceed the configured message count by the messages needed to retain that exchange. The person's requests for the current turn and the one before it stay in view even when they fall outside the window, so a long turn does not forget what it was asked and "carry on" after one still means something, and the wrap-up at `max_steps` still sees the turn's work. Stored conversation history is unchanged.

At `max_steps`, the agent asks for a summary without tools. It saves the prompt and reply together only after the request succeeds. If you stop the summary or the request fails, the next turn still has the completed work without the instruction to stop using tools. The agent ignores any tool calls in the summary. If the model runs out of output tokens before it writes anything, it is asked once more with a larger output limit, within the task budget. A reply without text is saved as "(step limit reached)". The summary's usage is kept with the message and in the audit log, where the entry is marked `wrap_up`.

## `[sync]`

```toml
[sync]
side_chats = true   # Set to false to sync only the main chat.
```

The account-wide sync switch is in *Data controls → Sync*. With sync on, this device includes side chats by default. A choice saved in *Also sync side chats* takes precedence over this file and is kept in `sync.json`. [every-device.md](every-device.md#the-same-conversations-everywhere) has the whole picture.

## `[cloud]` and `[hub]`

```toml
[cloud]
base_url = "https://cloud.nanomuse.cn"   # a relay you run yourself goes here
required = true
sync = true
models = true        # the account's models as a source; the console's "Use nanoMuse Cloud models"

[hub]
enabled = true
remote_control = true
name = ""            # empty: the host name
```

`[cloud]` is the relay this runtime signs in to ([cloud.md](cloud.md)): `base_url` is its public address (your own relay's, after [self-hosting.md](self-hosting.md)); `required = false` lets the first run finish without an account, for a runtime that uses no relay at all; `sync` is the default of the account-wide *Data controls → Sync* switch, and the person's choice, once made, is what counts; `models = false` (the console's *Use nanoMuse Cloud models* switch, kept in app-settings) takes every model advertised by that relay out of the automatic order and the providers' listing while sign-in stays, so nothing spends the allowance but an explicit *Use nanoMuse Cloud this time*. The public relay offers distinct chat, GUI, picture and clip models. A self-hosted relay may advertise different capabilities. The account key itself is `NANOMUSE_CLOUD_KEY` in the vault.

`[hub]` is this computer as one of the account's devices ([hub.md](hub.md)): `enabled` joins the hub whenever the account is signed in; `remote_control = false` answers other devices with `info` and nothing else; `name` is what the other devices call this one (empty: the host name). `device_id` is per installation and written by the app.

## `[sentinel]`

```toml
[sentinel]
mode               = "ask"           # ask | strict | auto
always_ask_tools   = ["send_email", "shell"]
always_allow_tools = []
deny_tools         = []
taint_tracking     = true
egress_allowlist   = ["duckduckgo.com", "*.duckduckgo.com", "wikipedia.org", "*.wikipedia.org",
                      "github.com", "*.github.com", "*.githubusercontent.com", "pypi.org", "*.pypi.org"]
audit_file         = ""              # default <data_dir>/audit.jsonl

[[sentinel.rules]]                   # first match wins; values are glob patterns matched against str(arg)
tool   = "shell"
match  = { command = "*rm -rf*" }
action = "deny"                      # allow | ask | deny
reason = "recursive deletes are not allowed"
```

How the pieces combine is described in [sentinel.md](sentinel.md).

## `[sandbox]`

```toml
[sandbox]
mode = "auto"                        # auto | bwrap | off
```

On Linux with [bubblewrap](https://github.com/containers/bubblewrap) installed (`apt install bubblewrap`, `dnf install bubblewrap`), every `shell` and `python_execute` call runs in its own namespace: the workspace and `agent.extra_roots` are the only writable places, your home directory is not there, `/tmp` is private, and there is no network unless the call was assessed as needing it. `auto` uses it when it works here and says so in the log when it does not; `bwrap` insists (`nanomuse doctor` fails otherwise); `off` runs commands unboxed, with the scrubbed environment only. `share_read_only` lists directories the box may read (a CLI you want the agent to use: `["~/.nvm"]` for node and lark-cli), `share` those a tool must also write (its login: `["~/.lark-cli", "~/.local/share/lark-cli"]`); a shared directory under your home is visible at the same place under the box's home too, so a tool that looks in `$HOME` finds it. Details and what changes for the Sentinel in [sentinel.md → The sandbox](sentinel.md#the-sandbox).

## `[memory]`

```toml
[memory]
enabled            = true
max_inject         = 20        # memories injected into the system prompt per turn
embeddings         = "auto"    # recall by meaning: auto | on | off
embedding_model    = ""        # empty → the endpoint's default (see below)
embedding_base_url = ""        # empty → the model's endpoint and key (llm.base_url / llm.api_key)
embedding_api_key  = ""        # a key of its own, "{{vault:EMBEDDINGS_API_KEY}}" from the app
```

Recall is by keyword (rare words weigh more, Chinese is matched by character pairs) and, with an embedding endpoint, by meaning too: every memory is embedded once (the vector is kept in `memory.db` next to a hash of the text, so a changed line is embedded again and a switch back to a model is free), the message is embedded per turn, and the memories closest in meaning are fused with the keyword ranking, so "写邮件给房东" recalls "the landlord is Bob Li" though they share no word. Any OpenAI-compatible `/embeddings` works: OpenAI (`text-embedding-3-small` is the default there and on most gateways), [Ollama](https://ollama.com) with an embedding model pulled (`ollama pull qwen3-embedding:0.6b`, the default on `:11434`, small, reads Chinese and English), OpenRouter (`openai/text-embedding-3-small`). DeepSeek has none, so with it point `embedding_base_url` somewhere that has (Ollama next to DeepSeek is the usual pairing) or leave recall by keyword.

Editing the text of a memory or forgetting it removes its old vectors for all models. Searches in progress skip the old text. The next recall by meaning builds a new vector for an edited or restored memory. Approval notes stay out of this index.

`auto` tries the endpoint once per start and falls back to keyword recall when the call fails, saying why in the log: one failed call, not one per turn; an endpoint that was unreachable is tried again after five minutes. `on` insists: recall still falls back, but the failure is a warning and `nanomuse doctor` fails on it. `off` never embeds. `embedding_api_key` empty means the model's own key on its own endpoint; set from the app it is a `{{vault:EMBEDDINGS_API_KEY}}` reference. The gateway headers in `llm.extra_headers` go to the model's endpoint only, not to another one named here. *Connections → Recall by meaning* in the app sets all of this and tests it; `nanomuse memory recall "…"` shows what would be recalled, with each memory's closeness.

## `[skills]`

```toml
[skills]
enabled  = true
dir      = ""                        # your skills; empty → <data_dir>/skills
disabled = ["inbox-triage"]          # built-in ones to leave out of the model's list
```

A skill is a folder with a `SKILL.md` (YAML front matter with `name` and `description`, then the steps in Markdown) in the [Agent Skills](https://agentskills.io) format, so skills written for other agents work here. nanoMuse reads one more key, `channel`: which rung of the [ladder](gui.md#the-ladder) the skill works on: `api` (an MCP server or connector), `cli`, `web` (a fetch), `browser`, `gui` (the phone's screen; `app-only` is accepted) or `mixed`. A `gui` skill is marked *on the phone's screen* in the agent's index, so it knows the job needs the phone before it starts; `metadata.channel` works too for skills that must stay strictly in the shared format. Twelve are built in (`skill-creator`, `weekly-review`, `trip-plan`, `inbox-triage`, `compare-options`, `meeting-prep`; `phone-messages` for the phone's screen; five for Chinese services that need no screen: `feishu` through lark-cli, `tencent-meeting` through tmeet, `amap` through the 高德 MCP server, `kuaidi100` through the 快递100 server, and `train-tickets`, which searches through the 12306 server and books on the phone only when told to; [services.md](services.md) says which have been run where); a folder in `dir` with the same name as a built-in replaces it. The model gets the index (name and description of every enabled skill) in its system prompt and reads a skill's steps with the `skills` tool when a request fits; `/name` at the start of a chat message runs one directly. Saving or removing a skill from chat is a sensitive call: it asks first, whatever the Sentinel mode. Skills switched off in the app are remembered in `app-settings.json`; the list here and that one are merged. Inside the [sandbox](sentinel.md#the-sandbox) a skill's folder (its scripts and reference files) is visible read-only. See [the app → Skills](app.md#skills) and `nanomuse skills` in the [CLI](cli.md#skills).

## Connectors

### Email

```toml
[connectors.email]
enabled       = true
imap_host     = "imap.gmail.com"
imap_port     = 993
smtp_host     = "smtp.gmail.com"
smtp_port     = 587
smtp_starttls = true
address       = "{{vault:EMAIL_ADDRESS}}"
password      = "{{vault:EMAIL_PASSWORD}}"
scrub_secrets = true   # remove one-time codes and reset links before the model reads a mail
```

Store the values with `nanomuse vault set EMAIL_ADDRESS` and `nanomuse vault set EMAIL_PASSWORD`. `read_emails` marks the conversation as tainted; `send_email` is in `always_ask_tools` by default.

### Calendar

Any calendar that offers a private iCalendar link (Google (*Settings → Integrate calendar → Secret address in iCal format*), Outlook (*Shared calendars → Publish*), iCloud (*Share Calendar → Public Calendar*), Fastmail, Nextcloud) or an `.ics` file on disk. `webcal://` links are fetched over HTTPS. The feed text is cached in `<data_dir>/calendar-cache.json` (mode 0600) so the agenda is there at startup and between refreshes.

The agenda includes dates added to a recurring event with `RDATE`, including all-day dates. Duplicate dates appear once, and `EXDATE` still removes an occurrence. `RDATE` entries with their own duration (`VALUE=PERIOD`) are not supported and are skipped.

```toml
[connectors.calendar]
enabled         = true
refresh_minutes = 30          # how often feeds are re-read in the background
day_start       = "09:00"     # working hours, for "when am I free"
day_end         = "18:00"

[[connectors.calendar.feeds]]
name = "Work"
url  = "{{vault:CALENDAR_WORK}}"   # the link is the secret: nanomuse vault set CALENDAR_WORK

[[connectors.calendar.feeds]]
name = "Family"
url  = "~/family.ics"
```

The `calendar` tool reads (agenda, search, free time) and *drafts*: an event it proposes is written as `calendar/<date>-<title>.ics` in the workspace, and the app shows it as a card with an *Add to calendar* button. It never writes to your calendar itself. Today's and tomorrow's events are in the system prompt; the Feed shows them under *Today*. `nanomuse calendar add NAME URL` does the same as the Connections screen.

### Contacts

Who is who. The agent looks people up before writing to them and never guesses an address; the approval card for an email names the recipient from the address book and warns when it does not know them. Sources are `.vcf` files (Google Contacts (*Export → vCard*), iCloud, Outlook (*People → Manage → Export*), Nextcloud, an iPhone (*Contacts → select all → Share*) and Android all export one), as a path, an upload from the phone (kept under `<data_dir>/contacts/`), or a link (kept in the vault). vCard 2.1, 3.0 and 4.0 are read, including Apple's `item1.` label groups and quoted-printable names from old phones. Link text is cached in `<data_dir>/contacts-cache.json` (mode 0600).

```toml
[connectors.contacts]
enabled = true                    # on by default: the agent's own book needs no source

[[connectors.contacts.sources]]
name = "Google"
url  = "~/Downloads/contacts.vcf"

[[connectors.contacts.sources]]
name = "Nextcloud"
url  = "{{vault:CONTACTS_NEXTCLOUD}}"   # a link, kept in the vault: nanomuse vault set CONTACTS_NEXTCLOUD
```

Besides the sources there is always *My contacts*, `<data_dir>/contacts.vcf`: the people the agent was told about in chat ("the landlord is Bob Li, bob@example.com") through `contacts` action=add, the only book it writes to, and the only one it can remove people from. The `contacts` tool searches by name, nickname, company, email or phone (every word must match, prefixes count, a character inside a Chinese name counts); a look-up is private data and taints the conversation. `nanomuse contacts search | list | add | sources | add-source | remove-source` from the CLI.

### Web search

Who answers `web_search`. DuckDuckGo needs nothing and is the default, but it is scraped rather than served: it rate-limits and breaks now and then. For searches that always work, name a provider with an API: [Brave Search](https://brave.com/search/api/), [Tavily](https://app.tavily.com/) or [Serply](https://serply.io/) (for Google results) or [SpecStream](https://specstream.ai/docs/search-api), [AI/ML API](https://docs.aimlapi.com/quickstart/toolbox) or [SearchApi](https://www.searchapi.io/docs/google) (for Google results) with a key, [You.com](https://you.com/platform/api-keys), [Parallel](https://docs.parallel.ai/integrations/mcp/search-mcp) or [Keenable](https://docs.keenable.ai/api-reference) with or without one, [WebRouter](https://docs.webrouter.net/) with no key (an optional extra that tries several keyless services in turn), or a [SearXNG](https://docs.searxng.org/) instance you run yourself (with `json` among its `search.formats`). The same choice is on the phone under *Connections → Web search*, where the key goes to the vault as `SEARCH_API_KEY` and *Test* runs one search.

```toml
[connectors.search]
provider = "duckduckgo"          # duckduckgo | brave | tavily | serply | you | parallel | keenable | specstream | aimlapi | searchapi | webrouter | searxng
api_key  = "{{vault:SEARCH_API_KEY}}"   # brave / tavily / serply / specstream / aimlapi / searchapi, and you, parallel or keenable if you have one: nanomuse vault set SEARCH_API_KEY
base_url = ""                    # searxng: your instance, e.g. "http://127.0.0.1:8080"
fallback = true                  # false: a failed search fails instead of going to DuckDuckGo
```

You.com without a key goes to `api.you.com` and allows 100 searches a day per address, with no account; past that the search says so and DuckDuckGo answers once. With a key it goes to `ydc-index.io`, the keyed Search API with higher limits; the Sentinel shows whichever host the search really uses. Requests to You.com carry the user agent `youdotcom-integration/nano-muse-nanomuse`, at the vendor's request, so they can tell nanoMuse's traffic apart; nothing else is sent, and no other provider gets it.

Parallel is reached through the `web_search` tool of its [Search MCP](https://docs.parallel.ai/integrations/mcp/search-mcp) at `search.parallel.ai`, one call per search with the query as both the objective and the one keyword query. Without a key it is free, in Parallel's Fast mode, at lower rate limits, with no account; a random session id, the same for every search until the runtime restarts, lets Parallel count that free use. A key from [platform.parallel.ai](https://platform.parallel.ai/) is sent as a Bearer token for higher limits. Each result's snippet is its excerpts joined on one line. When Parallel answers with an error (a tool error, a rate limit, a refused key, a reply with no results), the error is what the note or the failed search says.

Keenable without a key goes to `api.keenable.ai/v1/search/public` and allows 1,000 searches an hour per address, with no account; past that the search says so and DuckDuckGo answers once. A key from [keenable.ai/console](https://keenable.ai/console) is sent as `X-API-Key` to `/v1/search` on the same host and lifts the hourly cap, so the Sentinel shows `api.keenable.ai` either way. Every request carries the header `X-Keenable-Title: nanoMuse`, which the keyless endpoint requires to name the calling app; besides it, only the query and the number of results are sent. Each result's snippet is the start of its page text on one line.

Install WebRouter with `pip install 'nanomuse[webrouter]'`. It needs no key and reads none from the environment. Each search tries these services in order until one answers: Nimble (`sdk.nimbleway.com`), Tavily (`api.tavily.com`), You.com (`api.you.com`), Exa (`mcp.exa.ai`), Parallel (`search.parallel.ai`) and Keenable (`api.keenable.ai`). Each receives the query and the requested number of results. A note above the results names the service that answered.

SpecStream sends the query to `api.specstream.ai/v1/web-search` with the key from [specstream.ai/workspace](https://specstream.ai/workspace) as a Bearer token, on the fast tier with page passages: each result's snippet is the passages of its page closest to the query, on one line, and the page summary when there are none. The `region` goes as `country` and `language`. When the account runs out of credit or hits its spending limit, the tool reports the reason. DuckDuckGo handles one fallback search when fallback is enabled.

AI/ML API runs the `web/search` tool of its [Toolbox](https://docs.aimlapi.com/quickstart/toolbox) through `POST tools.aimlapi.com/v1/tools/run`, with the key from [aimlapi.com/app/keys](https://aimlapi.com/app/keys) (the same key as its models in the own-key catalogue) as a Bearer token. Only the query, the number of results and a cost cap of $0.05 per search are sent; each search is billed to that AI/ML API account. A run that fails, is still running when the wait ends, or runs out of balance falls back to DuckDuckGo once, with the reason. The key goes to `tools.aimlapi.com` only: a redirect is treated as a failure and not followed.

A successful AI/ML API reply must confirm that the run completed and include a result list. An empty list is valid; a missing status or malformed result is a failure, including in the connection test. With fallback disabled, those failures are reported without querying DuckDuckGo. The documented `insufficient_funds` error is reported as a balance problem rather than a refused key.

SearchApi sends your query to `www.searchapi.io/api/v1/search` with `engine=google` and your [SearchApi key](https://www.searchapi.io/) as a Bearer token. The tool returns up to ten results from the first page. It maps `region` to Google's `gl` and `hl` (`cn-zh` becomes `gl=cn` and `hl=zh-cn`) and omits unsupported languages. Results include a title, link and snippet, with the date when available. A `google.com/goto` link keeps its redirect and the snippet names the destination site. The model receives no icons or thumbnails.

The connection test and web search both reject API redirects, unfinished searches and malformed result lists. A completed search with no matches returns an empty result without triggering fallback.

The approval card lists every host that may receive the query. If another provider fails, the default `fallback = true` sends the query to DuckDuckGo once and notes this above the results. If a required key, instance URL or WebRouter installation is missing, only DuckDuckGo receives the query. Set `fallback = false` to stop instead. `nanomuse doctor` reports missing settings.

DuckDuckGo searches, including fallback searches, use only `html.duckduckgo.com`. If the DuckDuckGo engine is unavailable, the search stops. The `region` argument (`cn-zh`, `us-en`) goes to providers that support it. Tavily, Parallel, Keenable and WebRouter take none.

The Sentinel treats a configured search service as a destination you chose. If the provider is not configured, [taint tracking](sentinel.md#taint-tracking) checks the fallback host against your allowlist. Opening a result with `web_fetch` is a separate action.

## `[triggers]`

Triggers are standing instructions that start work when something happens: a mail arrives, a calendar event is about to start, a program calls a webhook (see [the app](app.md#triggers)). They are set in chat or under *Upcoming*, not in the config file; this section only tunes how they are watched.

```toml
[triggers]
mail_poll_minutes = 5    # how often the inbox is looked at while a mail trigger is active
hook_min_seconds  = 10   # deliveries to one webhook closer together than this get HTTP 429
```

Mail triggers need the [email connector](#email); event triggers need a [calendar](#calendar). Triggers live in `<data_dir>/triggers.db`.

### Browser

```toml
[browser]
enabled    = true      # pip install "nanomuse[browser]" && playwright install chromium
backend    = "auto"    # auto | playwright | device; device: the phone's own WebView when a nanoMuse app is connected, Chromium otherwise
profile    = ""        # mobile | desktop | "" (mobile on the phone, desktop on a computer)
headless   = true      # Playwright only
timeout_ms = 30000
```

Logins made in Chromium live in `<workspace>/browser-profile/` and survive a restart; on the phone they live in the app's WebView. The two backends, the take-over, the logged-in `fetch` and what cannot log in inside a WebView: [browser.md](browser.md).

### Hands on this computer (`[hands]`)

```toml
[hands]
enabled         = false    # the switch is Devices → Hands on this computer in the app
backend         = "auto"   # auto | desktop | pyautogui | xdotool (X11); desktop: the desktop app's own hands (auto takes them when the app set NANOMUSE_OPERATOR_URL)
mode            = "auto"   # auto | screen | window; window: one app's window on macOS, events to its process, your mouse untouched; auto = window on macOS once an app is named
coords          = "pixels" # pixels | norm1000; what the model's x, y mean: pixels of the picture it was shown (default), or a 0–1000 grid over it
max_image_width = 1600
settle_s        = 0.6
```

The picture the model sees is the unit: `computer_screen` says its size on the first line and in a closing *Coordinates:* line, and `computer_act` takes `x`, `y` (or a `box`) in it; the runtime maps them to the hands' own pixels once, whatever the display's scale. The picture is the screen capped at `max_image_width`, then snapped to the 28-pixel grid Qwen resizes to, so the model sees exactly what it is pointing at ([gui.md](gui.md#hands-on-the-computer-the-picture-is-the-unit)).

The model, the step cap and the sensitive words are `[gui]`'s. Window mode, the per-app ask (*Let <Muse> use <App>?*, a `computer_app:<id>` grant) and the macOS permissions: [every-device.md](every-device.md#hands-on-this-computer).

### The phone (`[gui]`)

With this on, the agent can look at a connected phone's screen and tap, type and swipe in its apps: the way to reach 12306, 微信 or 支付宝, which have no API. Off by default; the *Phone* card on the Connections screen is the same switch. How it works and what Sentinel does with it: [gui.md](gui.md).

```toml
[gui]
enabled          = false
provider         = "openai"          # the operator's own model; openai | openai_responses | chatgpt | a catalogue id
model            = ""                # empty: automatic (the order below: the relay's hands model, the chat provider's own, or the chat model); whichever it is must take images, the screen is a picture
base_url         = "https://dashscope.aliyuncs.com/compatible-mode/v1"
api_key          = "{{vault:GUI_API_KEY}}"
max_steps        = 0                 # the most one phone_task may take; 0 = no cap
device_timeout_s = 20.0              # how long to wait for the phone to answer
reconnect_grace_s = 30.0             # how long a running task waits for a phone whose connection dropped; 0 = give up at once
sensitive_words  = ["确认支付", "立即付款", "转账", "提交订单", "发送", "删除", "pay now", "place order", "send", "delete"]  # a tap on these asks first; a shortened sample, the default has 22 words
```

`base_url` and `api_key` fall back to `[llm]` when empty. An empty `model` follows one order (the Models contract, 0.1.41): with the relay as the chat model, the model that `/v1/models` recommends for `gui` (the public Cloud currently recommends `qwen3.5-397b-a17b`); with an own provider the catalogue lists with `vision`, that provider's own hands model (`defaults.hands`, `qwen3.8-27b` on Bailian, `glm-4.6v` on Zhipu) on the chat key; with a provider that cannot see (a local server by its catalogue id or host) and an account signed in, the relay's hands model under the account key, the chat model staying where it is; else the chat model, as on a host the catalogue does not list. An explicit `model` always wins. A key is only needed when the operator's `base_url` is a different service. Traces of every phone task go to `<data_dir>/phone-traces/` (the last 200 are kept; `nanomuse phone traces`).

The app layer sets this slot through `PUT /api/connections/gui`, which takes `provider` as `PUT /api/connections/llm` does: a protocol (`openai`, `openai_responses`), `chatgpt`, or a catalogue id such as `bailian`, which brings its endpoint along (`base_url` may stay empty); an id the catalogue lacks, or one whose protocol the runtime does not speak, is 400 with the choices. The answer (and `GET /api/connections` → `gui`) carries `provider` as set, `provider_id` (the catalogue entry a protocol plus URL stands for), `effective_model` and `effective_source` (`gui`, `chat` or `cloud`).

### MCP servers

Anything that speaks the [Model Context Protocol](https://modelcontextprotocol.io) becomes a set of tools named `<server>__<tool>`, each passing through Sentinel with the risk level you assign.

```toml
[[mcp.servers]]
name    = "filesystem"
command = "npx"
args    = ["-y", "@modelcontextprotocol/server-filesystem", "./workspace"]
risk    = "moderate"             # safe | moderate | sensitive

[[mcp.servers]]
name               = "calendar"
url                = "http://localhost:8000/mcp"   # streamable HTTP; falls back to SSE
headers            = { Authorization = "Bearer {{vault:CALENDAR_KEY}}" }  # sent with every request to a `url` server
risk               = "sensitive"
egress             = true         # counts as network egress for taint tracking
reads_private_data = true         # taints the conversation when called
connect_timeout_s  = 30           # the handshake (connect, initialize, the tool list); over it the server is skipped
call_timeout_s     = 120          # one call; over it the call fails and the run goes on

# one tool of a server may differ from the server's defaults
[mcp.servers.tools.list_events]
risk               = "moderate"
[mcp.servers.tools.delete_event]
risk               = "sensitive"
reads_private_data = false
```

`egress` left out is read from the address: a `url` on another host sends every argument of a call there, so it counts as egress to that host (taint tracking asks before a call that follows private data, unless the host is on `egress_allowlist`); a `command` or a loopback address does not. Set `egress` to say otherwise. The approval card and the audit log name the tool and the shape of its arguments (a string's length, a list's length, an object's keys), never their values.

`tools` is optional and per tool name (without the `<server>__` prefix); anything not set falls back to the server's values. It is how the phone's own tools get their defaults: on a phone the app's capabilities appear as the server `device` without any configuration ([device.md](device.md)), with the per-tool table from `nanomuse/runtime.py`.

A `url` server can take fixed request headers through `headers`. Streamable HTTP and the SSE fallback send them only to the configured scheme, host and port. Leave `Accept`, `Content-Type`, `Last-Event-ID`, `MCP-Protocol-Version` and `MCP-Session-Id` to the transport. A command takes its keys through `env`, for example `env = { AMAP_MAPS_API_KEY = "{{vault:AMAP_KEY}}" }`. Both resolve vault references when connecting. Changing the headers can switch accounts, so select the resources to follow again in Feed.

If the installed Python `mcp` package cannot restrict where headers go, nanoMuse skips that server and asks you to upgrade `mcp`. Servers without headers still work. `nanomuse config show` lists the header names and masks each value unless it is just a vault reference. Removing or replacing a saved server closes its old session, including one restored at startup.

On the Connections page, enter the URL and choose *Add request header*. Enter a value or a single vault reference, optionally preceded by `Bearer`, `Basic` or `Token` and a space. The app stores typed values in the vault under `MCP_<SERVER>_HEADER_<KEY>` for headers and `MCP_<SERVER>_<KEY>` for environment variables (for example `MCP_AMAP_AMAP_MAPS_API_KEY`). A number is appended if a name is already taken. `app-settings.json` keeps references. Removing the server deletes only the entries it created. A reference you enter yourself stays as typed. A plain value in `config.toml` still works, and the Connections page marks it so you can move it.

A server that does not answer is logged and skipped, and the agent starts without its tools; the line in the log names the server and the transport's error with every URL query value masked (`?key=***`) and the vault's secrets redacted, so a refused key does not end up in `logs/`.

Three Chinese services the built-in skills know come as MCP servers, and `config/config.example.toml` has the block for each: 高德地图 (hosted, `AMAP_KEY` in the vault), 12306 (`npx -y 12306-mcp`, no key; trains, query only) and 快递100 (hosted, `KUAIDI100_KEY`; parcels, paid per tracking number). Which of them have actually been run inside the phone's root file system, and what else is out there: [services.md](services.md).

## `[cost]`

To track estimated spending in the Python runtime, set a monthly budget or add a
model price. Both are unset by default. Replace `model-name` with the model ID and
enter your own USD rates per million tokens. The numbers below are examples.

```toml
[cost]
monthly_budget_usd = 10    # 0 disables the monthly budget
mode = "off"               # off | warn | hard
device_id = ""             # defaults to "this-device"

[cost.prices."model-name"]
input_per_million = 0.1
output_per_million = 0.5
```

When a task ends, the runtime records its [metered usage](runtime-budgets.md) in
`cost_ledger.jsonl` under `data_dir`, one row per model with usage. The CLI and server
share charges when they use the same data directory. Separate directories keep separate
totals. A model without a price counts as zero, and changing prices does not reprice
earlier entries. The estimate can differ from your provider's bill.

`off` records only. With a positive budget, `warn` makes one alert per month available
through `MonthlyBudgetGate.pending_alert()` and lets tasks continue. `hard` refuses
new tasks once the total recorded for the current local month reaches the budget.
Tasks already running can still add charges. The alert and the one-task exception
(`override_once()`) are Python APIs only. The apps have no notification or approval
control for this budget.

## `[decider]`

To see how often a task would reach a difficulty threshold, set `enabled = true`.
The Python runtime keeps the task's model and Sentinel permissions unchanged.
By default there is no scoring request or log.

```toml
[decider]
enabled = false
mode = "shadow"
threshold = 0.6
timeout_seconds = 1.5
model = ""
```

When enabled, each task that passes the monthly budget check starts with one extra
request. It sends up to 2,000 characters of task text to the provider in use for that
turn, without conversation history, attachments or tools. Leave `model` empty to use
the current model or name another model on the same provider. This can cost extra
and delay the task. The runtime waits up to `timeout_seconds` for a score and
continues without one if the request fails or the reply is invalid.

`decider-log.jsonl` in `data_dir` records the wait, a hash of the submitted text
and either a failure category or a score from 0 to 1. `would_choose` is `escalated`
at or above `threshold` and `default` below it. The log contains no task text or
model reply. Scoring is separate from [task budgets](runtime-budgets.md).
With the [cost ledger](#cost) enabled, completed scoring calls count toward monthly
spending as `decider:task_difficulty`, even for invalid replies. A timeout without
a reply leaves no charge in the ledger, though the provider may still bill you.

## `[squad]`

```toml
[squad]
max_depth          = 2     # how deep one task tree may go; a root is depth 0
max_per_root       = 0     # assignments per task tree; 0 means no cap at this level
execute            = false # also run dispatches, when a caller forms a squad with an agent factory
cheap_model        = ""    # model for the cheap tier (research, verify); empty means the [llm] slot
stall_after_errors = 3     # identical errors in a row, with no successful tool call yet, stall a subtask
max_tool_calls     = 0     # cap on one subtask's tool calls; 0 means no cap of the watch's own
```

The squad's task ledger, `squad.db` in the data directory. When a squad is formed with a store, each dispatch is written down as an assignment under a root for the squad, past four enqueue guards: the parent must still be open, work never flows back to an ancestor, an open brief is never handed out twice under the same parent, and depth stays within `max_depth`. `max_per_root` caps the size of one task tree and counts assignments only; money stays with the `[cost]` ledger and its monthly budget gate, the second of the two levels. Assignments carry a seven-state lifecycle and a terminal state is written once, by settling, never revised: the settle is one conditional update, so two connections settling the same assignment cannot both write a terminal state. When the server starts with a ledger on disk it reconciles it once, and only abandoned work is reconciled: each server registers itself as an owner in the ledger and heartbeats while it runs, so an assignment belonging to another live server sharing the same `squad.db` is left exactly as it is and that server's eventual result is the one that lands. An abandoned assignment (its owner stopped, or went silent after a crash) that the cost ledger shows already spent on a model call is settled as interrupted and never handed out again, one that had already started but has no finished cost record is settled as failed with the outcome uncertain and is never handed out again automatically, and only one that never started, with no such record, is spared exactly one restart. Forming a squad, recording a dispatch, and the reconcile are all that exist so far; nothing runs a recorded assignment yet.

With `execute` on, a dispatch also runs, provided the caller that formed the squad handed it an agent factory (`nanomuse.team.runner.build_factory`) beside the store: a fresh agent is built for the role's preset, the assignment moves to running, and the answer settles it, with a result frame back to the steward carrying the assignment id and a short summary. The server does not form an executing squad yet, so the switch alone changes nothing until that wiring exists. The presets give research and verify a read-only tool face on the cheap model tier, and execute the full face on the default tier; read-only is judged per call from the tools' own risk assessments, and a read-only subtask's calls pass a gate in front of the Sentinel that only adds refusals. A dispatch that names no mode is a consult: it runs read-only whatever role it was given, and only an explicit `mode = "work"` in the dispatch body lets the execute preset act. Notify dispatches are recorded and never run. A subtask whose tool calls make no progress (the same error `stall_after_errors` times with no successful call yet, or past `max_tool_calls` when set) is stopped and settled as stalled, with the counts in its events. A subtask's model calls are recorded in the cost ledger under its assignment id, so the reconcile's evidence check sees them; sends and file writes a subtask makes still leave no line there. A subtask also inherits the Sentinel taint of the conversation it was dispatched from: if that conversation had read private data, the subtask's outbound calls to hosts outside `egress_allowlist` need approval just as the parent conversation's would, and clearing the parent conversation does not clear a subtask that already received its brief. The assignment settles by the run's actual outcome: a subtask that ends with `terminate` status failure settles as failed with the outcome `terminate_failure`, summary and all, and a successful finish inside the tool-call cap settles as completed, because the cap is the number of calls allowed and only a call past it stalls the run.

An assignment handed out through `Squad.dispatch` is frozen at enqueue with a risk ceiling (the assignment's `level` in the ledger): the highest tool risk its calls may touch. Dispatch is the supported path for handing out squad work, and it is where the role preset enters: a dispatched child's ceiling is the tighter of its parent's ceiling and its role preset's, so a ceiling only ever narrows down a tree and never widens; research and verify cap at `safe`, a consult assignment caps at `safe` whatever its role, and execute caps at `sensitive`, the top of the scale. The root takes the ceiling the caller forming the squad names (there is no `[squad]` key for it), which defaults to `sensitive`: no extra limit, so the layer refuses nothing and the Sentinel's own judgements are the only ones. The frozen ceiling is read from the ledger row when the assignment runs, so changing a preset or a setting afterwards does not move it. At run time the ceiling sits in front of the Sentinel, beside the read-only gate: a call assessed above the ceiling is refused on the spot, before the Sentinel is consulted, and the refusal is written to the assignment's events as `ceiling_refused`. Because the Sentinel is never reached, no approval, standing permission or approval token inside the assignment can lift the ceiling: a token settles one sensitive action, the ceiling bounds the whole assignment. A call at or under the ceiling goes to the Sentinel unchanged, approvals and all. Assignments recorded before ceilings existed carry no level and get no ceiling layer. The decider takes no part in any of this; it never sets or reads a ceiling.

Writing to the ledger directly is not the same path. `SquadStore.enqueue` and `create_root` are ledger calls: the `role` they record is a label, and the store does not look a role preset up, so a direct assignment gets no preset ceiling from its role name. Its level is only what the caller names in `level`, composed against its parent's (the tighter wins), and a direct assignment that names no level under a parent that froze none carries no level and gets no ceiling layer when it runs. A caller writing to the store directly and wanting a bound names the `level` itself; a caller wanting the preset's bound hands the work out through `Squad.dispatch`.

The Python wiring, with `execute = true` above and a model configured under `[llm]`. The store is the ledger, `build_factory` is the agent factory (hand it the same store and a read-only refusal also lands in the assignment's events), and `Squad.form` puts the two together. A dispatch then runs, `wait_idle` waits for it, and the settled assignment is read back from the store. The tool collection here is a small one; a caller with the app's own collection hands that in instead, and the presets narrow it per role. `HeadlessUI(approve=False)` is the script form, where an approval request is refused; a caller inside the app passes the app's own UI and Sentinel, so approvals still ask the person.

```python
import asyncio
from pathlib import Path

from nanomuse.config import load_settings
from nanomuse.sentinel import AuditLog, Sentinel
from nanomuse.team.runner import build_factory
from nanomuse.team.squad import Squad
from nanomuse.team.store import SquadStore
from nanomuse.tools import Files, Terminate, ToolCollection, WebSearch
from nanomuse.ui import HeadlessUI


async def main() -> None:
    settings = load_settings()
    settings.ensure_dirs()
    store = SquadStore(settings.squad_db)
    audit = AuditLog(settings.audit_file)
    ui = HeadlessUI(approve=False)
    factory = build_factory(
        settings,
        tools=ToolCollection(
            Terminate(),
            Files(workspace=Path(settings.agent.workspace)),
            WebSearch(),
        ),
        sentinel=Sentinel(settings.sentinel, audit, ui),
        ui=ui,
        audit=audit,
        store=store,
    )
    squad = Squad.form(store=store, execute=settings.squad.execute, factory=factory)
    squad.dispatch(
        "research",
        "read the notes",
        {"task": "Read the workspace notes and report what they say.", "mode": "work"},
    )
    await squad.wait_idle()
    for child in store.children(squad.root_assignment_id or ""):
        print(child.status, child.result)


if __name__ == "__main__":
    asyncio.run(main())
```

Every assignment is also frozen at enqueue with a risk ceiling (the assignment's `level` in the ledger): the highest tool risk its calls may touch. A child's ceiling is the tighter of its parent's ceiling and its role preset's, so a ceiling only ever narrows down a tree and never widens; research and verify cap at `safe`, a consult assignment caps at `safe` whatever its role, and execute caps at `sensitive`, the top of the scale. The root takes the ceiling the caller forming the squad names (there is no `[squad]` key for it), which defaults to `sensitive`: no extra limit, so the layer refuses nothing and the Sentinel's own judgements are the only ones. The frozen ceiling is read from the ledger row when the assignment runs, so changing a preset or a setting afterwards does not move it. At run time the ceiling sits in front of the Sentinel, beside the read-only gate: a call assessed above the ceiling is refused on the spot, before the Sentinel is consulted, and the refusal is written to the assignment's events as `ceiling_refused`. Because the Sentinel is never reached, no approval, standing permission or approval token inside the assignment can lift the ceiling: a token settles one sensitive action, the ceiling bounds the whole assignment. A call at or under the ceiling goes to the Sentinel unchanged, approvals and all. Assignments recorded before ceilings existed carry no level and get no ceiling layer. The decider takes no part in any of this; it never sets or reads a ceiling.

## `[server]`

```toml
[server]
host             = "127.0.0.1"   # 0.0.0.0 to reach it from your phone on the same network
port             = 8787
auth             = true          # access token required (in the QR code / link)
token            = ""            # empty → generated once, stored in <data_dir>/server_token
approval_timeout = 3600          # seconds an approval card waits before counting as "deny"
cors_origins     = []            # only for the Vite dev server, e.g. ["http://localhost:5173"]
max_upload_mb    = 25            # largest file the app may attach to a message
update_check     = true          # Settings → About says when a newer release is out (the download index, then GitHub Releases; once a day)
start_grace      = 4             # seconds the services may take before the app answers anyway
```

`update_check` asks the download mirror's index (`nanomuse.cn/dl/index.json`) and, when that does
not answer, `api.github.com`, for the latest release once a day (sooner on *Check now*; a check
that failed, as when the runtime came up before its network, is tried again after an hour) and shows
the version under *Settings → About* with a link to the release page; nothing is downloaded and
nothing about the install is sent beyond the runtime's version in the request's `User-Agent`. `NANOMUSE_NO_UPDATE_CHECK=1` turns it off too, and a hosted
web session (a runtime started with `NANOMUSE_CLOUD_KEY`) never checks; its operator updates it.

These settings apply to the Python runtime. The Windows desktop shell checks separately
after startup and every six hours. Its saved automatic download switch is on by default,
but metered or unknown networks wait for a manual download. See [desktop.md](desktop.md#updating-on-windows).

## Where things live

| Path | Contents |
|---|---|
| `~/.nanomuse/` (`data_dir`) | everything below |
| `memory.db`, `goals.db` | SQLite |
| `vault.enc`, `vault.key` | encrypted secrets and the key (or `NANOMUSE_VAULT_KEY`) |
| `audit.jsonl` | append-only audit log |
| `cost_ledger.jsonl` | optional model usage and estimated costs |
| `decider-log.jsonl` | optional task difficulty scores and failure categories |
| `approvals.json` | permissions you granted for 24 hours or always (tool + target, scope, expiry) |
| `app-settings.json` | what was changed in the app's Connections screen, layered over `config.toml` (no secrets, only `{{vault:NAME}}` references) |
| `chatgpt.json` | the ChatGPT sign-in's tokens (mode 0600; `nanomuse chatgpt logout` removes it) |
| `sessions/` | CLI conversation history |
| `skills/<name>/SKILL.md` | your skills (the Agent Skills format); a name that matches a built-in replaces it |
| `threads/`, `profile.json`, `ideas.json`, `server_token`, `logs/` | app state |
| `./workspace` (`agent.workspace`) | files the agent reads and writes; `screenshots/` holds the last 400 screens a phone sent (the phone traces point at them) |
