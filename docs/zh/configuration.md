# 配置

nanoMuse 从一个 TOML 配置文件读取设置。TOML 是一种用键和值、分组标题表示设置的文本格式。运行 `nanomuse config init`，会把带注释的示例 [`config/config.example.toml`](../../config/config.example.toml) 复制到 `config/config.toml`。`nanomuse config show` 可查看最终生效的设置，其中的密钥等敏感内容会隐藏。

配置文件按以下顺序查找：

1. `--config PATH` / `NANOMUSE_CONFIG`
2. `./config/config.toml`
3. `~/.nanomuse/config.toml`

任何字符串值都可以包含 `${VAR}` 或 `${VAR:-default}`。加载文件时，程序会将其替换为相应环境变量的值，因此无需把 API key（调用服务所需的密钥）直接写入文件。`api_key`、`address`、`password` 还支持 `{{vault:NAME}}`，程序创建客户端时才从加密保险库读取真实值，不会提供给模型。

设置分三层，后者覆盖前者：配置文件、环境变量、应用「连接」页保存的设置。应用设置保存在 `<data_dir>/app-settings.json`，包括模型、邮件服务器、浏览器开关和从手机添加的 MCP 服务器。MCP 是让智能体以统一方式连接外部工具的协议。这份应用设置文件只使用 `{{vault:NAME}}` 引用敏感信息。

无法识别的键会被忽略，对应设置使用默认值。例如拼错的 `modle` 或其他版本的配置键，加载器会在日志中指出完整路径，如 `llm.modle`，`nanomuse doctor` 也会将它列为问题。允许任意内容的配置段不受此限制，包括 `[llm.extra_headers]`、MCP 服务器的 `env` 和 `headers`，以及 [channels.md](channels.md) 中的 `[channels.<name>]`。

日期和标题相同的日历草稿会用序号区分，例如 `calendar/<date>-<title>-2.ics`，不会覆盖已有草稿。

Windows 上保存的运行时配置、凭据和日历缓存等私有文件，会按当前进程用户的 SID（安全标识符）设置访问权限，避免账号名称有歧义时授权给错误账号。无法读取进程令牌时，使用 `USERDOMAIN\USERNAME`；没有域信息时才使用 `USERNAME`。POSIX 系统仍使用 `0600` 权限。

## 环境变量覆盖 {#environment-overrides}

以下环境变量优先于配置文件，涵盖常用设置和 Docker 所需设置。运行时指执行 nanoMuse 任务的程序，容器则是打包并隔离该程序运行环境的方式。

| 变量 | 对应设置 |
|---|---|
| `NANOMUSE_LLM_PROVIDER`、`NANOMUSE_LLM_MODEL`、`NANOMUSE_LLM_BASE_URL`、`NANOMUSE_LLM_API_KEY`、`NANOMUSE_LLM_TOOL_MODE`、`NANOMUSE_LLM_VISION`、`NANOMUSE_LLM_IMAGE_MODEL`、`NANOMUSE_LLM_VIDEO_MODEL`、`NANOMUSE_LLM_VIDEO_BASE_URL` | `[llm]`。其中 `video_base_url` 指位于其他服务地址的异步视频 API；展示站网关等转发服务会在这里设置自己的地址。异步 API 在创建任务后另行查询生成结果 |
| `DEEPSEEK_API_KEY`、`OPENAI_API_KEY` | `llm.api_key` 为空时，DeepSeek 的地址使用 DeepSeek key，其他兼容 OpenAI 的地址使用 OpenAI key。AI API、QuickSilver Pro 和 AIGROW 需单独填写各自的 key，不会沿用其他服务的 key。 |
| `NANOMUSE_DATA_DIR` | `data_dir`，默认 `~/.nanomuse` |
| `NANOMUSE_WORKSPACE` | `agent.workspace`。当前目录中有 `./workspace` 时默认使用它，否则使用 `<data_dir>/workspace` |
| `NANOMUSE_SENTINEL_MODE` | `sentinel.mode` |
| `NANOMUSE_SEARCH_PROVIDER`、`NANOMUSE_SEARCH_API_KEY`、`NANOMUSE_SEARCH_BASE_URL` | `[connectors.search]` |
| `NANOMUSE_SERVER_HOST`、`NANOMUSE_SERVER_PORT`、`NANOMUSE_SERVER_TOKEN` | `[server]` |
| `NANOMUSE_BROWSER_ENABLED=1` | 设置 `browser.enabled = true`，只能启用，不能关闭。浏览器 Docker 镜像会设置此项，手机通过 `NANOMUSE_DEVICE` 设置 |
| `NANOMUSE_BROWSER_BACKEND` | `browser.backend`，可用值为 `auto`、`playwright`、`device` |
| `NANOMUSE_GUI_ENABLED=1`、`NANOMUSE_GUI_PROVIDER`、`NANOMUSE_GUI_MODEL`、`NANOMUSE_GUI_BASE_URL`、`NANOMUSE_GUI_API_KEY` | `[gui]`，控制手机操作及使用的模型 |
| `NANOMUSE_IMAGE_PROVIDER`、`NANOMUSE_IMAGE_MODEL`、`NANOMUSE_IMAGE_BASE_URL`、`NANOMUSE_IMAGE_API_KEY`；将 `IMAGE` 换为 `VIDEO` 同样适用 | [`[image]` 和 `[video]` 配置](#image-and-video)，指定图片和视频的生成服务 |
| `NANOMUSE_VAULT_KEY` | 保险库使用的 Fernet 加密密钥，默认保存在 `<data_dir>/vault.key` |
| `NANOMUSE_CLOUD_BASE_URL`、`NANOMUSE_CLOUD_REQUIRED`、`NANOMUSE_CLOUD_SYNC` | `[cloud]`，分别指定托管运行时登录的中继、是否必须登录 nanoMuse Cloud，以及「在我的设备之间同步对话」的默认状态。中继是负责账号和设备消息转发的服务。`sync` 未设为 `0` 时默认开启，但用户在设置 → 数据控制中选择后，以用户选择为准，见 [every-device.md](every-device.md#the-same-conversations-everywhere)。另见 [cloud.md](cloud.md)，中继自身的变量见 [cloud/README.md](../../cloud/README.md) |
| `NANOMUSE_HUB_NAME` | `hub.name`，其他设备看到的本机名称 |
| `NANOMUSE_CLOUD_KEY`、`NANOMUSE_CLOUD_HINT`、`NANOMUSE_CLOUD_CHANNEL`、`NANOMUSE_ONBOARDED` | 让托管运行时 nanoMuse Web 启动即登录。创建容器的网关传入账号 key、脱敏账号标识、账号渠道及首次引导完成状态。key 与手动输入时一样存入保险库；保险库已有 key 时不再处理 |
| `NANOMUSE_IN_CONTAINER=1` | 表示运行时位于容器内。镜像会设置，程序也会检查 `/.dockerenv`。此时 `sandbox.mode = auto` 将容器本身视为隔离环境，不再因缺少 bubblewrap 报告问题 |
| `NANOMUSE_CODING_HOME` | 查找编程 CLI（命令行程序）数据目录的位置，例如 `~/.codex`、`~/.claude`，默认从用户主目录查找，见 [coding-agents.md](coding-agents.md) |
| `NANOMUSE_LOG_LEVEL` | `log_level` |

仓库根目录的 Docker compose 文件通过 `NANOMUSE_RUNTIME_PORT` 设置网页版映射到宿主机的端口，默认 8787。这是 compose 变量，不属于运行时设置，也不能代替 `NANOMUSE_SERVER_PORT`，见[部署](deployment.md#docker)。

## `[llm]` {#llm}

`[llm]` 配置对话模型。`max_tokens` 中的 token 是模型计算输入输出长度的文本单位，并不等同于字数。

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

`proxy` 只让本组模型请求使用指定代理，`chatgpt` 组还包括登录 token 的刷新。设定后，这些请求不再使用环境中的 `HTTPS_PROXY`；留空时由环境决定。它不影响 nanoMuse Cloud 或 hub（设备互联）连接。手机上的对应设置位于设置 → 网络，见 [own-key.md](own-key.md#when-the-provider-cannot-be-reached)。

各服务商的配置示例：

向 `api.openai.com` 发送 Chat Completions 或 Responses 请求时，Python 运行时会为每个对话添加稳定的 `prompt_cache_key`；对话之外的调用则使用当前模型客户端的标识。显式设置的 `extra_body.prompt_cache_key` 优先，其他 API 主机不会自动收到这个字段。它将相关请求分组，供 [OpenAI 提示词缓存](https://developers.openai.com/api/docs/guides/prompt-caching)使用；是否命中缓存、节省多少费用，取决于模型、提示词前缀是否相同以及服务商的缓存状态。

| 服务商 | `model` | `base_url` | 说明 |
|---|---|---|---|
| DeepSeek | `deepseek-flash` | `https://api.deepseek.com` | 默认配置 |
| Kimi（Moonshot） | `kimi-k2.6` | `https://api.moonshot.cn/v1` | |
| 阿里云百炼（Alibaba Cloud Bailian） | `deepseek-v4.1-flash` | `https://dashscope.aliyuncs.com/compatible-mode/v1` | 中国大陆服务；操作屏幕的模型 `qwen3.8-27b` 使用同一接口 |
| GLM（智谱） | `glm-5.3` | `https://open.bigmodel.cn/api/paas/v4` | |
| 豆包（火山方舟） | 你的接入点 id | `https://ark.cn-beijing.volces.com/api/v3` | 模型以版本化部署提供，应用会列出你的部署 |
| MiniMax | `MiniMax-M3` | `https://api.minimaxi.com/v1` | |
| OpenAI | `gpt-5.4-mini` | `https://api.openai.com/v1` | 也支持 `provider = "openai_responses"` |
| OpenRouter | `deepseek/deepseek-v4.1-flash` | `https://openrouter.ai/api/v1` | 中国大陆以外的服务；操作屏幕的模型 `qwen/qwen3.8-27b` 使用同一接口 |
| Ollama | `qwen3:8b` | `http://localhost:11434/v1` | 使用 `api_key = "ollama"`，见[本地模型](#local-models) |
| vLLM / LM Studio | 你部署的模型名称 | `http://localhost:8000/v1` | 如果服务器忽略 `tools`，设置 `tool_mode = "prompt"` |
| 公司网关 | 按网关要求 | 按网关要求 | 可用 `extra_headers` / `extra_body`，按网关支持的 API 协议选择 provider |

网页控制台的连接 → 对话模型和首次引导也提供这些预设，并附上申请 key 的链接。准确的服务地址保存在 `nanomuse/server/connections.py` 的 `PROVIDERS` 中。从应用保存的 `base_url` 如果不含路径，会自动补上 `/v1`，例如 `http://host:8000` 变为 `http://host:8000/v1`；预设自带的地址则保持原样。Ollama 和自定义接口可以不填 key。

网页版添加的自定义接口保存在 `app-settings.json` 的 `endpoints` 列表中，每项为 `{id, label, base_url, api_key, models}`，key 存入保险库，名称为 `ENDPOINT_<ID>_API_KEY`。某项模型配置使用该接口时，会保存服务地址和保险库引用，因此无需在本文件重复配置接口列表，见 [web.md](web.md#where-it-shows)。如果你在本文件的 `[llm]` 中配置了未收录的服务地址，程序会保留原配置；只有从应用设置的接口才会加入列表。

`provider` 也可以填写[服务商目录 `nanomuse/llm/providers.json`](../../nanomuse/llm/providers.json)中的 id，如 `bailian`、`deepseek`、`moonshot`、`zhipu`、`openrouter`、`openai`、`gemini`。此时程序从目录补全 `base_url`，并在 `model` 为空时填入默认模型，你只需提供自己的 `api_key`。目录还记录各家 key 能用于对话、操作屏幕、图片或视频中的哪些功能。服务器的 `GET /api/providers` 会报告每项配置使用的服务商及尚未覆盖的功能，应用也会为不可用功能显示一句说明，见 [own-key.md](own-key.md)。

### 使用 ChatGPT 套餐 {#a-chatgpt-plan-instead-of-a-key}

```toml
[llm]
provider = "chatgpt"     # the sign-in from `nanomuse chatgpt login`; no base_url, no api_key
model    = ""            # empty → gpt-5.6-sol (also gpt-6.1-sol, gpt-6-sol, gpt-6-luna, gpt-6-astra, gpt-5.4, gpt-5.4-mini)
```

已有 ChatGPT Plus、Pro 或 Team 套餐时，可以像 OpenAI 的 Codex CLI 一样，登录后供 nanoMuse 对话和操作屏幕使用。运行 `nanomuse chatgpt login` 会在浏览器打开 OpenAI 登录页，采用 PKCE（防止授权码被截取后冒用的校验方式），client id、权限范围和重定向地址与 Codex 相同。运行时在本机 1455 端口等待登录回调，将 token（证明登录身份的访问令牌）保存在 `<data_dir>/chatgpt.json`，文件权限为 0600，并在到期前刷新。

`nanomuse chatgpt status` 显示登录账号和有效期，不显示 token；`nanomuse chatgpt logout` 删除凭据。网页控制台连接页的「或者用 ChatGPT 套餐登录」也提供同样流程，分别调用 `POST /api/chatgpt/login`、`GET /api/chatgpt/status`、`POST /api/chatgpt/logout`，见 [web.md](web.md)。登录完成不会自动切换模型。你还需在本文件设置 `provider = "chatgpt"`，在网页选择用于对话，或调用 `PUT /api/connections/llm {"provider": "chatgpt"}`。为手设置 `[gui] provider = "chatgpt"` 的方式相同。

ChatGPT 套餐可用于对话和图片理解，后者供手读取截图。Codex 后端没有图片或视频生成接口，因此这些功能仍需要自己的 key，可配置下面的 `[image]`、`[video]`，或使用支持媒体生成的对话服务商。`chatgpt` 配置中的 `base_url`、`api_key` 会被忽略，日志会给出警告。

**每次登录都会显示的说明**：OpenAI 的条款涵盖在其自家 Codex 中使用 ChatGPT 套餐。其他应用曾被停止此类访问，例如 2026 年 1 月的 OpenCode。如果这种登录方式失效，可以改用 API key。

**登录回调必须送达运行时**。OpenAI 最后会将浏览器跳转至 `http://localhost:1455/auth/callback`。因此，浏览器应与运行时位于同一台电脑，或把该端口转发到运行时。若运行时在服务器、浏览器在笔记本，登录页面仍可完成操作，但最后会跳转到没有服务响应的本机地址。

此时，复制地址栏中的完整地址 `http://localhost:1455/auth/callback?code=…&state=…`，交给运行时。端口被占用或等待超时时，CLI 会提示你输入；带 `--json` 时从标准输入读取一行；网页控制台卡片也有输入框。由 `/api/chatgpt/login` 发起的登录仍在等待时，服务器接受 `POST /api/chatgpt/callback {"url": "<the address>"}`。如果 `state` 与待完成登录不符，会返回 400 `state_mismatch`，不交换任何凭据。

`nanomuse chatgpt proxy` 会把登录后的服务提供为本机 OpenAI 兼容接口，供同一台电脑的其他程序调用，包括 `GET /v1/models`、`POST /v1/chat/completions`、`GET /v1/usage`，通过本地 Bearer token 验证访问。使用 `--proxy` 或 `[llm] proxy`，可让这个服务向上游发出的请求经过代理。

桌面版在浏览器授权完成后保存登录信息，本地代理启动后才会显示 ChatGPT 模型。`nanomuse chatgpt proxy --json` 的 `ready` 事件包含模型列表，桌面版据此注册服务商。能够向 OpenAI 获取列表时使用其返回值，否则使用内置列表。

**查看套餐余量**。OpenAI 按几小时和一周两个用量周期统计使用情况。每次 Codex 响应头都有 `x-codex-primary-used-percent`、`…-window-minutes`、`…-reset-after-seconds`，以及对应的 `secondary` 字段。`GET https://chatgpt.com/backend-api/wham/usage` 也提供用量，Codex CLI 的 `/status` 就读取此接口。`nanomuse chatgpt usage` 显示两个周期，`--json` 返回原始 `{label, plan, limits}`。运行时通过 `GET /api/chatgpt/usage` 提供给控制台，本机代理通过 `GET /v1/usage` 提供。运行时还保留最近一次响应头中的 `CodexClient.limits`，所有缓存都不超过一分钟。

**连接失败时的提示**。Codex 请求失败会被转换为具体说明，不会直接显示底层 socket 错误：网络无法访问 chatgpt.com，可能是 DNS、连接、TLS、超时或收到 HTML 拦截页而非 JSON；OpenAI 不向当前地区提供服务，对应 HTTP 403 `unsupported_country_region_territory`；ChatGPT 登录失效需重新登录，对应 401；套餐暂时用尽，对应说明用量限制的 429，并附 OpenAI 信息和 `Retry-After`；其他 429 则说明同时请求过多。本机代理还会在 `error.code` 中提供 `unreachable`、`region_blocked`、`not_signed_in`、`quota`、`rate_limited`、`upstream`，方便客户端按类别处理。手机会将相同说明显示为卡片，见 [own-key.md](own-key.md#when-the-provider-cannot-be-reached)。

### 工具调用模式 {#tool-calling-modes}

| `tool_mode` | 行为 |
|---|---|
| `auto`（默认） | 使用 API 原生函数调用。如果接口拒绝 `tools` 字段，例如 Ollama 模型没有工具模板并返回 "does not support tools"，或 vLLM 未启用工具解析器，nanoMuse 会记录一次警告，本次运行后续改为在提示词中描述工具 |
| `native` | 始终使用原生函数调用 API，被拒绝时直接报错 |
| `prompt` | 在系统提示词中描述工具，再从 `<tool_call>` 块解析调用。对于忽略 `tools` 却不报错、模型从不调用工具的接口，这是唯一可用方式；部分智能体应用网关采用这种行为 |

在 `prompt` 模式下，或 `auto` 退回提示词方式之后，之前的工具调用和结果会以普通文字发送给模型。不提供工具的请求也是如此，例如达到 `max_steps` 后的总结。

### 图片 {#pictures}

聊天附件中的图片会先将长边缩至 1568 px，再作为图片内容发送给模型：Chat Completions 使用 `image_url`，Responses 使用 `input_image`。

默认 `vision = "auto"` 会先尝试发送图片。如果接口拒绝带图请求，例如 DeepSeek 或不支持视觉的 Ollama 模型返回 "model does not support multimodal requests"，程序会只保留文字重新请求，本次运行后续也不再发送图片，并向用户提示一次。模型收到的消息会注明哪些图片不可见，避免它描述未看到的内容。`on` 始终发送图片，拒绝则报错；`off` 从不发送图片，模型只能看到文件名。无论视觉设置如何，文本文件、PDF 和表格都由 `files` 工具读取。

支持的视觉模型包括 GPT-4o 及之后的版本、经 OpenAI 兼容网关调用的 Claude、Gemini、Qwen-VL、`qwen3.8-*`，以及 Ollama 的 `gemma3` 和 `llava`。部分模型可通过 id 预先判断，无需试错：DeepSeek 默认只支持文字，除非 id 包含 `v4.1`、`vision` 或 `ocr`；`qwen*-vl` 和 `qwen3.8-*` 支持图片。

### 本地模型 {#local-models}

Ollama 在 `http://localhost:11434/v1` 提供 OpenAI 兼容 API。带工具模板的模型，例如 Qwen 3、Llama 3.1+、Mistral 和 DeepSeek-R1 蒸馏模型，可以原生调用工具；其余模型使用 `auto` 的提示词备用方式。[`scripts/provider_check.py`](../../scripts/provider_check.py) 可用任意模型测试五种日常任务：对话、用 `python_execute` 计算、写文件、记住偏好及多步骤任务。以下是在 RTX 4070（12 GB）、Ollama 0.34 上的结果：

| 模型 | 工具调用 | provider_check | 说明 |
|---|---|---|---|
| `qwen3:8b` | 原生，`tool_mode = "prompt"` 也通过 5/5 | 5/5 | 默认预设，每项任务 7–20 秒 |
| `llama3.2:3b` | 原生 | 5/5 | 常将调用写成正文中的普通 JSON 对象，或对文件换行重复转义，程序会修正这两种情况，见下文 |
| `gemma3:4b` | `auto` 失败后使用提示词方式 | 5/5 | Ollama 拒绝它的 `tools`，它输出的 ```` ```tool_call ```` 代码块可由提示词解析器读取 |
| DeepSeek V4.1 Flash（托管） | 原生 | 5/5 | 每项任务 1–4 秒 |

小模型有时不能严格遵循工具协议，nanoMuse 会处理已知情况：若回复是普通或代码块中的 JSON 对象，指定了现有工具并包含 arguments 对象，所有模式都将其视为工具调用；JSON 字符串也允许实际换行。`files.write` 遇到单行文本且包含至少两个字面量 `\n` 时，会将其转换为多行；本身已有实际换行的代码不会改动。带有其他键、以引用形式出现的 JSON 对象仍视为文字。

`max_tokens` 应设置为模型单轮能生成的上限，上述模型使用 4096 即可。`agent.max_context_messages` 不宜过大，本地 8B 模型若只有 8k 上下文窗口，加入工具返回值后很快就会填满。上下文窗口指模型一次请求能够处理的全部历史和内容。

如果模型在正文中输出 `<think>…</think>`，程序会分离其中的推理，只在 `agent.show_thinking = true` 时显示。开启后，服务商逐段发送的推理也会实时显示，包括 Chat Completions 中的 `reasoning_content` 和 Responses API 的推理增量。终端会在暗色 `⌗` 行下显示，网页则在聊天气泡中显示。开始回答后，推理折叠到「显示思考」，最终只保存完整推理。

## `[image]` 和 `[video]` {#image-and-video}

这两组配置用于为形象工作室的图片和视频指定独立服务。默认均为空时，遵循 0.1.41 的模型约定，按以下顺序寻找：先使用对话服务商自己的媒体模型，前提是目录标有 `image` 或 `video` 能力，并使用其相应默认模型，旧的 `[llm] image_model` / `video_model` 仍可指定其他模型；再检查已登录中继的实时模型菜单，只有明确提供该媒体类型时才使用；最后使用你添加的第一家支持相应功能的服务商。

1.0.10 可在 [Cloud 网页](cloud.md)使用托管文生图和人物视频。自己部署的中继可由运营者明确启用旧媒体代理。填写相应配置，可以改用其他生成服务，也可以为 DeepSeek、ChatGPT 套餐或本地对话模型补充媒体生成功能：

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

目录未收录的服务，可以不填 `provider`，直接指定 `base_url`。`api_key` 会发给这个服务地址。如果视频使用独立服务，则使用 `[video]` 的 key，不会使用图像服务的 key。

没有任何配置能提供某项能力时，该功能不可用，并会说明需要什么服务商。例如在中国大陆，图片功能会提示需要阿里云百炼、智谱 GLM、SiliconFlow 或火山方舟等图像服务商，并指向 `docs/own-key.md`；其他地区列出 OpenRouter、OpenAI、Google Gemini 或 xAI Grok。语言遵循 `[agent] language`。这些说明出现在形象工作室、连接页的「生成图片」「生成视频」下方及 `GET /api/providers` 中，内容和能力都来自目录，会随目录更新。

应用通过 `PUT /api/connections/image`、`PUT /api/connections/video` 设置同样的配置。它们接受四个字段：`provider` 可以是目录 id，或配合 `base_url` 的 `openai` / `openai_responses`；`model` 留空时使用目录默认值；`base_url` 指定服务地址；`api_key` 存入保险库的 `IMAGE_API_KEY` / `VIDEO_API_KEY`，已有 `{{vault:NAME}}` 引用会原样保留，`""` 会删除密钥。四个字段写入 `app-settings.json` 的 `image` / `video` 对象，并覆盖本文件。

响应既包含填写的设置，也包含解析后的 `effective_provider`、`effective_model` 和 `effective_source`，来源可为 `app`、`config`、`chat` 或 `cloud`。`GET /api/connections/image`、`/video` 返回相同结构，`GET /api/connections` 同时返回两组。四项都留空会清除该配置。如果目录明确记录该服务商没有此能力，或选择了 ChatGPT 登录，会返回 400 并说明原因，例如 `DeepSeek has no image models; Pictures need …`。本地服务器及目录未知的地址不作这项限制，因为实际能力取决于你部署的服务。网页控制台的「生成图片」「生成视频」使用的就是这些接口，见 [web.md](web.md)。

## `[agent]` {#agent}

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

在 Windows 上，运行时的 `files` 工具和 hub 文件动作会拒绝系统保留设备名，包括 `NUL.txt`，也会拒绝以点或空格结尾的路径部分。遇到这种情况请改名，不要依赖 Windows 自动处理。其他平台遵循各自的文件命名规则。

`language = "auto"` 时，系统提示词会明确告诉模型应使用哪种语言。有客户端随消息传来的界面语言时优先使用它：网页控制台会在 `POST /api/threads/{id}/send` 的 `language` 中传入，hub 的 `task` 也可携带。否则根据最新用户消息的文字判断。部分模型无法可靠执行笼统的「用用户的语言回答」，明确写出语言后才可靠。固定设置的 `language` 优先于上述两种判断。

`max_context_images` 主要限制屏幕操作时的截图数量。每一步都会新增截图，而下一步会重新上传整段对话。0.1.37 时，十几张原尺寸截图曾超出中继请求体限制，返回 413 `too_large`。现在默认只上传最新四张，每张最多两百万像素，旧图替换为一行说明，让模型仍知道该处曾有截图。桌面版 harness 的适配器只接受字节限制，因此将单次请求图片的 base64 总量限制为 2 MiB，约相当于最新四至八张截图，旧图同样以文字说明替代。

`max_context_messages` 尽量在用户消息边界裁去旧历史。截图说明等运行时提示会和对应的交互一起保留或移除，重新打开旧对话时也一样。如果单轮任务就填满上下文，或者唯一剩下的边界就是最新一条消息（例如长任务之后的下一轮），运行时会保留最新消息，并在截断位置保留完整的一组工具调用和结果。因此，实际条数可能略高于设置，以免拆散这组消息。本轮和上一轮用户的要求即使落到窗口之外，也会一直留在请求里，长任务不会忘记被要求做什么，长任务之后说“接着做”也仍然有上下文；到达 `max_steps` 收尾时，模型也仍能看到这一轮做过的工作。已保存的聊天历史不会改变。

达到 `max_steps` 后，智能体会请求模型总结进度，并忽略总结中出现的工具调用。只有请求成功，收尾提示和回复才会一起写入历史。如果你中途停止总结，或请求失败，下一轮仍能看到已完成的工作，也不会收到这次收尾时停用工具的指令。如果模型还没写出内容就用完了输出 token，运行时会提高输出上限再请求一次，仍受任务预算约束。回复没有正文时，会保存为 "(step limit reached)"。总结的用量随消息保存，也会写入审计日志，对应记录带有 `wrap_up` 标记。

## `[sync]` {#sync}

```toml
[sync]
side_chats = true   # 设为 false 时只同步主要聊天。
```

整个账号的同步开关位于应用的数据控制 → 同步。本机「同时同步旁聊」默认开启。关闭时，只上传和拉取主要聊天，旁聊留在创建它的设备，也不会接收其他设备的旁聊。开启后，本机旁聊会同步到账号，也会接收其他设备的旁聊。用户在应用中的选择保存在 `sync.json`，优先于本文件，详见 [every-device.md](every-device.md#the-same-conversations-everywhere)。

## `[cloud]` 与 `[hub]` {#cloud-and-hub}

```toml
[cloud]
base_url = "https://cloud.nanomuse.cn"   # 自己架的中继写在这里
required = true
sync = true
models = true        # 账号的模型是否作为来源；控制台里的「使用 nanoMuse Cloud 模型」

[hub]
enabled = true
remote_control = true
name = ""            # 空：用主机名
```

`[cloud]` 指定运行时登录的中继，见 [cloud.md](cloud.md)。`base_url` 填写中继的公网地址，自己部署后可按 [self-hosting.md](self-hosting.md) 修改。`required = false` 允许不登录账号就完成首次引导，适合完全不使用中继的运行时。`sync` 是账号级「数据控制 → 同步」的默认值，用户选择过后以用户设置为准。

`models = false` 对应控制台的「使用 nanoMuse Cloud 模型」开关，应用中的值保存在 app-settings。关闭后，中继声明的所有模型都会退出自动选择顺序和服务商列表，但账号保持登录。除非主动选择「这次改用 nanoMuse Cloud」，否则不会消耗账号额度。项目托管中继分别提供对话、屏幕操作、图像和视频模型；自建中继可声明其他能力。账号密钥保存在保险库的 `NANOMUSE_CLOUD_KEY`。

`[hub]` 将本机作为账号设备加入设备互联，见 [hub.md](hub.md)。`enabled` 开启后，账号一登录就连接 hub；`remote_control = false` 时，对其他设备只应答 `info`，不允许其他动作；`name` 是其他设备看到的名称，留空使用主机名。`device_id` 每次安装各自生成，由应用写入。

## `[peers]` {#peers}

```toml
[peers]
enabled = false
name = ""        # 对方看到的名字；空："nanoMuse"
url = ""         # 对方的 nanoMuse 访问本机的地址；空：仅限本机
```

其他人的智能体：传递留言，每条都由发送的一方批准。默认关闭；规则和限制见[联系人的智能体](peers.md)。

## `[sentinel]` {#sentinel}

哨兵（Sentinel）在操作执行前检查风险，按配置决定允许、询问审批或拒绝。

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
audit_signing      = false           # true 时为审计记录签名（哈希链），默认关闭

[[sentinel.rules]]                   # first match wins; values are glob patterns matched against str(arg)
tool   = "shell"
match  = { command = "*rm -rf*" }
action = "deny"                      # allow | ask | deny
reason = "recursive deletes are not allowed"
```

各项规则如何配合，见 [sentinel.md](sentinel.md)。

## `[sandbox]` {#sandbox}

沙箱用于限制命令可以访问的文件和网络。

```toml
[sandbox]
mode = "auto"                        # auto | bwrap | off
```

Linux 安装 [bubblewrap](https://github.com/containers/bubblewrap) 后，例如 `apt install bubblewrap` 或 `dnf install bubblewrap`，每次 `shell`、`python_execute` 都在独立的命名空间中运行。这种隔离下，只有工作区和 `agent.extra_roots` 可写，用户主目录不可见，`/tmp` 为私有目录；只有经评估需要网络的调用才能联网。

`auto` 会在可用时启用沙箱，不可用时在日志中说明；`bwrap` 要求沙箱必须可用，否则 `nanomuse doctor` 报告失败；`off` 则只清理环境变量，直接执行命令，不进行沙箱隔离。`share_read_only` 列出允许读取的目录，例如 `["~/.nvm"]` 可提供 node 和 lark-cli 的安装目录；`share` 列出工具需要写入的目录，例如登录信息所在的 `["~/.lark-cli", "~/.local/share/lark-cli"]`。共享的主目录下路径在沙箱主目录中保持相同相对位置，所以工具仍能通过 `$HOME` 找到它们。更多细节及沙箱中哨兵的行为见 [sentinel.md → 沙箱](sentinel.md#the-sandbox)。

## `[memory]` {#memory}

```toml
[memory]
enabled            = true
max_inject         = 20        # memories injected into the system prompt per turn
embeddings         = "auto"    # recall by meaning: auto | on | off
embedding_model    = ""        # empty → the endpoint's default (see below)
embedding_base_url = ""        # empty → the model's endpoint and key (llm.base_url / llm.api_key)
embedding_api_key  = ""        # a key of its own, "{{vault:EMBEDDINGS_API_KEY}}" from the app
```

记忆默认按关键词检索，少见词权重更高，中文按相邻两个字匹配。如果配置了 embedding 接口，还能按含义查找。Embedding（文本向量化）把文字转换为可比较语义接近程度的数字表示。每条记忆只转换一次，向量和文本哈希保存在 `memory.db`；内容改变后才重新生成，切回曾使用的模型可以复用已有结果。每轮再为当前消息生成向量，将语义接近度与关键词排名合并。例如，即使文字没有相同单词，「写邮件给房东」也能找到「the landlord is Bob Li」。

任何 OpenAI 兼容的 `/embeddings` 接口都可使用，包括 OpenAI，默认 `text-embedding-3-small`，多数网关也采用该默认值；[Ollama](https://ollama.com)，需先运行 `ollama pull qwen3-embedding:0.6b`，该小模型支持中英文，也是 `:11434` 的默认值；OpenRouter 则使用 `openai/text-embedding-3-small`。DeepSeek 不提供向量模型，可将 `embedding_base_url` 指向其他服务，常见做法是搭配本地 Ollama，也可以只用关键词检索。

修改记忆内容或删除记忆时，各个模型为旧内容保存的向量会一起删除，正在进行的检索也会跳过旧内容。下次按含义检索时，会为修改或恢复的记忆重新生成向量。审批备注不参与语义检索。

`auto` 在每次启动时尝试一次接口，失败后改用关键词检索并记录原因，不会每轮重复失败；无法连接的接口会在五分钟后重试。`on` 同样允许检索退回关键词，但会将失败记为警告，并使 `nanomuse doctor` 检查失败。`off` 不生成向量。

`embedding_api_key` 为空时，在模型自身接口使用模型的 key；从应用设置时会保存为 `{{vault:EMBEDDINGS_API_KEY}}`。`llm.extra_headers` 只发往对话模型的服务地址，不会发给这里配置的其他地址。应用的连接 → 按含义召回可配置并测试这些选项；`nanomuse memory recall "…"` 会显示能找到哪些记忆及其接近程度。

## `[skills]` {#skills}

```toml
[skills]
enabled  = true
dir      = ""                        # your skills; empty → <data_dir>/skills
disabled = ["inbox-triage"]          # built-in ones to leave out of the model's list
```

技能是包含 `SKILL.md` 的目录，采用 [Agent Skills](https://agentskills.io) 格式。文件开头的 YAML 元数据包含 `name`、`description`，后面用 Markdown 写操作步骤，因此为其他智能体编写的技能也能使用。

nanoMuse 还会读取 `channel`，说明技能使用哪类操作方式，见[工具选择顺序](gui.md#the-ladder)：`api` 表示 MCP 服务器或连接器，`cli` 表示命令行，`web` 表示网页抓取，`browser` 表示浏览器，`gui` 表示手机屏幕，也接受 `app-only`，`mixed` 表示混合使用。`gui` 技能在索引中标注「在手机屏幕上」，让智能体执行前就知道需要手机。要严格保持通用格式的技能可写 `metadata.channel`。

内置十二个技能：`skill-creator`、`weekly-review`、`trip-plan`、`inbox-triage`、`compare-options`、`meeting-prep`；操作手机屏幕的 `phone-messages`；以及五个可不使用屏幕的中国服务技能：通过 lark-cli 的 `feishu`、通过 tmeet 的 `tencent-meeting`、通过高德 MCP 的 `amap`、通过快递100 的 `kuaidi100`，以及通过 12306 服务器查询、只有明确要求才在手机订票的 `train-tickets`。实际验证过的服务和环境见 [services.md](services.md)。`dir` 中与内置技能同名的目录会替换内置版本。

模型在系统提示中收到所有启用技能的名称和描述。遇到适用请求时，会用 `skills` 工具读取详细步骤；聊天消息以 `/name` 开头则直接调用该技能。从聊天中保存或删除技能属于敏感操作，无论哨兵模式如何，都必须先征求允许。应用中停用的技能保存在 `app-settings.json`，会与此处的停用列表合并。技能目录中的脚本和参考文件在[沙箱](sentinel.md#the-sandbox)内以只读方式提供。另见[应用 → 技能](app.md#skills)和 [CLI](cli.md#skills) 中的 `nanomuse skills`。

## 连接器 {#connectors}

### 邮件 {#email}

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

用 `nanomuse vault set EMAIL_ADDRESS`、`nanomuse vault set EMAIL_PASSWORD` 保存邮箱地址和密码。调用 `read_emails` 后，对话会标为「已污染」，表示其中已包含私密数据，后续外发操作需要相应检查。`send_email` 默认列在 `always_ask_tools`，每次发送都需要审批。

如需指定默认邮箱，把 `default_account` 写在上面的 `[connectors.email]` 中。每增加一个邮箱，就添加一段 `[[connectors.email.accounts]]`：

```toml
default_account = "work"   # 可选：调用没有指定账户时使用的账户

[[connectors.email.accounts]]
name          = "work"
imap_host     = "imap.example.com"
imap_port     = 993
smtp_host     = "smtp.example.com"
smtp_port     = 587
smtp_starttls = true
scrub_secrets = true
```

省略 `address` 或 `password` 时，`work` 会从保险库读取 `EMAIL_WORK_ADDRESS` 和 `EMAIL_WORK_PASSWORD`。中文等非 ASCII 名称生成的条目名会带一段短哈希。也可以用 `{{vault:...}}` 指定条目。两个邮箱的名称不能生成同一组条目。

`read_emails` 和 `send_email` 用 `account` 指定邮箱。省略时使用 `default_account`，未设置默认邮箱时使用主邮箱。邮件触发器和主动提醒分别记录每个邮箱的读取进度。本轮处理不完的邮箱，下轮会优先处理。在「连接」里管理主邮箱，其他邮箱在配置文件或 `app-settings.json` 中设置。

### 日历 {#calendar}

可以填写私密 iCalendar 订阅链接，也可以读取磁盘上的 `.ics` 文件。Google 日历的入口是「设置 → 整合日历 → iCal 格式的私密地址」，Outlook 是「共享日历 → 发布」，iCloud 是「共享日历 → 公共日历」。Fastmail 和 Nextcloud 也提供订阅链接。`webcal://` 链接通过 HTTPS 读取。

日历缓存在 `<data_dir>/calendar-cache.json`（权限 0600）。更新时先写入私有临时文件，写完再替换原文件。读取失败时保留同一订阅上一次完整的日程。损坏的条目会跳过，刷新成功后再重建。新增订阅或更改地址后会重新读取，移除订阅后不再显示对应日程。

旧版缓存只按名称区分订阅。离线升级时，这些缓存里的日程要等首次刷新成功后才会显示。订阅恢复可用后，可运行 `nanomuse calendar agenda --refresh` 立即刷新。本地 `.ics` 文件无需联网即可重新读取。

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

`calendar` 工具可查看日程和空闲时间，默认搜索过去 90 天和未来 180 天的日程。今天和明天的日程会加入系统提示，也会在动态里显示。运行 `nanomuse calendar add NAME URL` 与在连接页添加订阅的效果相同。

草稿写入工作区的 `calendar/<date>-<title>.ics`。标题、地点和备注保留换行，包括从 Windows 粘贴的多行文字。点击卡片上的「加入日历」即可添加日程。

时间可以是本地时间、指定时区的时间或以 `Z` 结尾的 UTC 时间。读取时会跳过带多余字符或数字偏移量的日期。无效的修订时间按缺失处理。`ALTREP` 等参数的引号内可以有标点，读取器不会打开其中的链接。

`RDATE` 可为重复事件增加日期，包括全天日期。同一天重复列出时只显示一次，`EXDATE` 仍可排除某一次。带独立持续时间的 `VALUE=PERIOD` 条目会跳过。全天事件包含 `UNTIL` 指定的截止日，大小写均可。

跨夏令时切换时，有明确结束时间的定时重复事件保持实际时长。`DURATION` 中的天和周按本地日历计算，时、分、秒按实际经过的时间计算。

### 联系人 {#contacts}

智能体联系某个人前会先查通讯录，不猜邮箱地址。邮件审批卡片会显示通讯录中的收件人姓名，查不到时提示你。来源为 `.vcf` 文件，可以指定文件路径、从手机上传到 `<data_dir>/contacts/`，或提供保存在保险库中的链接。Google 通讯录的导出 → vCard、iCloud、Outlook 的人员 → 管理 → 导出、Nextcloud、iPhone 的通讯录 → 全选 → 共享，以及 Android 都能导出此类文件。

程序支持 vCard 2.1、3.0、4.0，包括 Apple 的 `item1.` 标签分组，以及旧手机用 quoted-printable 编码保存的姓名。链接返回的内容缓存在 `<data_dir>/contacts-cache.json`，权限 0600。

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

除这些来源外，程序始终保留「我的联系人」，文件为 `<data_dir>/contacts.vcf`。聊天中告诉智能体的人，例如「房东是 Bob Li，bob@example.com」，会通过 `contacts` 的 action=add 加入这里。这是智能体唯一可以写入和删除联系人的通讯录。

`contacts` 可按姓名、昵称、公司、邮箱或电话搜索，要求每个搜索词都匹配，支持前缀，中文姓名中的单个字也可匹配。查询联系人会读取私密数据，因此将对话标为已污染。CLI 对应命令为 `nanomuse contacts search | list | add | sources | add-source | remove-source`。

### 网页搜索 {#web-search}

此处设置 `web_search` 使用的服务商。默认 DuckDuckGo 无需配置，但通过抓取网页获取结果，可能限流或偶尔失效。需要 API 服务时，可选带 key 的 [Brave Search](https://brave.com/search/api/)、[Tavily](https://app.tavily.com/)、[Serply](https://serply.io/)（Google 结果）、[SpecStream](https://specstream.ai/docs/search-api)、[AI/ML API](https://docs.aimlapi.com/quickstart/toolbox)、[SearchApi](https://www.searchapi.io/docs/google)（Google 结果）；也可选支持无 key 使用的 [You.com](https://you.com/platform/api-keys)、[Parallel](https://docs.parallel.ai/integrations/mcp/search-mcp)、[Keenable](https://docs.keenable.ai/api-reference)；或选不需要 key 的 [WebRouter](https://docs.webrouter.net/)，需另装可选依赖，会依次尝试多家免 key 服务；或自己部署 [SearXNG](https://docs.searxng.org/)，并在 `search.formats` 中启用 `json`。

手机的连接 → 网页搜索提供相同选择，key 以 `SEARCH_API_KEY` 存入保险库，点击「测试」会实际搜索一次。

```toml
[connectors.search]
provider = "duckduckgo"          # duckduckgo | brave | tavily | serply | you | parallel | keenable | specstream | aimlapi | searchapi | webrouter | searxng
api_key  = "{{vault:SEARCH_API_KEY}}"   # brave / tavily / serply / specstream / aimlapi / searchapi，以及有 key 的 you、parallel 或 keenable：nanomuse vault set SEARCH_API_KEY
base_url = ""                    # searxng: your instance, e.g. "http://127.0.0.1:8080"
fallback = true                  # false：搜索失败就失败，不再转去 DuckDuckGo
```

You.com 不带 key 时访问 `api.you.com`，每个地址每天可免费搜索 100 次，无需账号。超限时会说明原因，再由 DuckDuckGo 补查一次。带 key 时访问额度更高的 `ydc-index.io` Search API，哨兵会显示实际访问的地址。按厂商要求，请求的 User-Agent 为 `youdotcom-integration/nano-muse-nanomuse`，用来识别 nanoMuse 流量，不额外发送其他信息，其他服务商也不会收到这个标识。

Parallel 每次搜索调用一次 [Search MCP](https://docs.parallel.ai/integrations/mcp/search-mcp) 的 `web_search`，地址为 `search.parallel.ai`。同一查询同时用作搜索目标和唯一关键词。不带 key 时使用免费 Fast 模式，限流较严格，无需账号；运行时会使用随机会话 id，直到重启都保持相同，供 Parallel 统计免费用量。[platform.parallel.ai](https://platform.parallel.ai/) 提供的 key 以 Bearer token 发送，可提高限额。结果摘要由多段摘录合并为一行。工具错误、限流、key 被拒绝或没有结果时，失败或备用搜索说明会保留相应错误信息。

Keenable 不带 key 时访问 `api.keenable.ai/v1/search/public`，每个地址每小时可搜索 1,000 次，无需账号。超限后会说明原因，由 DuckDuckGo 补查一次。[keenable.ai/console](https://keenable.ai/console) 提供的 key 以 `X-API-Key` 发送到同一主机的 `/v1/search`，解除每小时限制，所以哨兵始终显示 `api.keenable.ai`。每个请求都包含无 key 接口要求的 `X-Keenable-Title: nanoMuse`，用于标识调用应用；除此之外只发送查询和结果数量。摘要取页面正文开头，并整理为一行。

用 `pip install 'nanomuse[webrouter]'` 安装 WebRouter。它不需要 key，也不读取环境变量里的 key。每次搜索依次尝试以下服务，直到有一家返回结果：Nimble（`sdk.nimbleway.com`）、Tavily（`api.tavily.com`）、You.com（`api.you.com`）、Exa（`mcp.exa.ai`）、Parallel（`search.parallel.ai`）、Keenable（`api.keenable.ai`）。每次只发送查询和需要的结果数量，结果上方会注明是哪家服务提供的。

SpecStream 把查询发到 `api.specstream.ai/v1/web-search`，在 [specstream.ai/workspace](https://specstream.ai/workspace) 拿到的 key 以 Bearer token 发送，使用 fast 档并返回页面段落：每条结果的摘要是它页面里最贴近查询的段落，拼成一行；没有段落时用页面摘要。`region` 以 `country` 和 `language` 传入。账号余额不足或达到消费上限时会说明原因。开启回退时，由 DuckDuckGo 补查一次。

AI/ML API 通过 `POST tools.aimlapi.com/v1/tools/run` 运行其 [Toolbox](https://docs.aimlapi.com/quickstart/toolbox) 的 `web/search` 工具，[aimlapi.com/app/keys](https://aimlapi.com/app/keys) 的 key（与自有 key 目录里它的模型用同一把）以 Bearer token 发送。只发送查询、结果数和每次 $0.05 的费用上限；每次搜索计入该 AI/ML API 账户。运行失败、等待结束时仍未完成或余额不足时，会说明原因并由 DuckDuckGo 补查一次。key 只发往 `tools.aimlapi.com`：遇到重定向视为失败，不会跟随。

AI/ML API 的成功响应必须明确表示运行已完成，并包含结果列表。空列表是有效结果；缺少状态或结果格式错误都按失败处理，连接测试也遵循这一规则。关闭回退后，会直接报告失败，不再查询 DuckDuckGo。服务返回明确的 `insufficient_funds` 错误码时，会提示余额不足，不会误报为 key 被拒绝。

选择 SearchApi 后，查询会发到 `www.searchapi.io/api/v1/search`，使用 `engine=google`，并通过 Bearer token 发送你的 [SearchApi key](https://www.searchapi.io/)。工具从 Google 第一页取回最多十条结果。`region` 会转换为 Google 的 `gl` 和 `hl`（例如 `cn-zh` 对应 `gl=cn`、`hl=zh-cn`），不支持的语言会省略。结果包含标题、链接和摘要，有日期时也会附上。遇到 `google.com/goto` 跳转链接时，工具会保留原链接，在摘要中注明目标网站。图标和缩略图不会发给模型。

如果 API 要求重定向、搜索尚未完成或结果列表格式有误，连接测试和网页搜索都会判定为失败。搜索已完成但没有匹配项时，工具返回空结果，不触发回退。

审批卡会列出可能收到查询的所有主机。默认开启回退（`fallback = true`），其他服务搜索失败时，DuckDuckGo 会再查一次，结果上方会注明。如果缺少必要的 key、实例地址，或选了 WebRouter 但没有安装，查询只发给 DuckDuckGo。设置 `fallback = false` 后，遇到上述情况会直接报错。`nanomuse doctor` 会指出缺少的配置。

无论直接选择 DuckDuckGo，还是回退到它，查询都只发往 `html.duckduckgo.com`。如果 DuckDuckGo 引擎不可用，搜索就会停止。工具只向支持地区参数的服务传入 `region`（例如 `cn-zh`、`us-en`）。Tavily、Parallel、Keenable 和 WebRouter 不接受地区参数。

哨兵将已配置的搜索服务视为你选定的目的地。如果服务未配置，[污染追踪](sentinel.md#taint-tracking)会按你的允许列表检查回退地址。使用 `web_fetch` 打开搜索结果页面时，哨兵会另行检查。

## `[triggers]` {#triggers}

触发器是事件发生时自动启动任务的长期指令，例如收到邮件、日程即将开始，或其他程序调用 webhook（向指定接口发送事件通知）。触发器在聊天或「日程」中设置，不在本配置文件中创建，见[应用](app.md#triggers)。本节只调整检查方式。

```toml
[triggers]
mail_poll_minutes = 5    # how often the inbox is looked at while a mail trigger is active
hook_min_seconds  = 10   # deliveries to one webhook closer together than this get HTTP 429
```

邮件触发器需要[邮件连接器](#email)，日程触发器需要[日历](#calendar)，触发器记录保存在 `<data_dir>/triggers.db`。

### 浏览器 {#browser}

```toml
[browser]
enabled    = true      # pip install "nanomuse[browser]" && playwright install chromium
backend    = "auto"    # auto | playwright | device; device: the phone's own WebView when a nanoMuse app is connected, Chromium otherwise
profile    = ""        # mobile | desktop | "" (mobile on the phone, desktop on a computer)
headless   = true      # Playwright only
timeout_ms = 30000
```

Chromium 的登录状态保存在 `<workspace>/browser-profile/`，重启后保留。手机则保存在应用 WebView（嵌入应用的浏览器组件）中。两种后端、用户接管、带登录状态的 `fetch`，以及 WebView 不支持的登录方式，见 [browser.md](browser.md)。

### 操作本机（`[hands]`） {#hands-on-this-computer-hands}

```toml
[hands]
enabled         = false    # the switch is Devices → Hands on this computer in the app
backend         = "auto"   # auto | desktop | pyautogui | xdotool (X11); desktop: the desktop app's own hands (auto takes them when the app set NANOMUSE_OPERATOR_URL)
mode            = "auto"   # auto | screen | window; window: one app's window on macOS, events to its process, your mouse untouched; auto = window on macOS once an app is named
coords          = "pixels" # pixels | norm1000; what the model's x, y mean: pixels of the picture it was shown (default), or a 0–1000 grid over it
max_image_width = 1600
settle_s        = 0.6
```

操作坐标以模型实际看到的图片为准。`computer_screen` 会在第一行及末尾的 *Coordinates:* 行说明图片尺寸；`computer_act` 接受图中的 `x`、`y` 或 `box`。运行时再一次性换算为操作器使用的实际坐标，适配显示缩放。截图先受 `max_image_width` 限制，再对齐 Qwen 缩放使用的 28 像素网格，因此模型指出的位置与图片内容一致，见 [gui.md](gui.md#hands-on-the-computer-the-picture-is-the-unit)。

模型、步数上限和敏感词沿用 `[gui]`。窗口模式、按应用授权的「允许 <Muse> 使用 <App>？」及 `computer_app:<id>` 授权记录，以及 macOS 权限，见 [every-device.md](every-device.md#hands-on-this-computer)。

### 手机（`[gui]`） {#the-phone-gui}

开启后，智能体可以查看已连接手机的屏幕，在应用中点击、输入和滑动。这让它能使用没有 API 的 12306、微信、支付宝等应用。默认关闭，连接页的「手机」卡片控制同一开关。操作流程和哨兵检查见 [gui.md](gui.md)。

```toml
[gui]
enabled          = false
provider         = "openai"          # the operator's own model; openai | openai_responses | chatgpt | a catalogue id
model            = ""                # 留空 = 自动（按下面的顺序：中继的手的模型、聊天服务商自己的、或者聊天模型）；不管是哪个都得能看图，屏幕是一张图
base_url         = "https://dashscope.aliyuncs.com/compatible-mode/v1"
api_key          = "{{vault:GUI_API_KEY}}"
max_steps        = 0                 # 一次 phone_task 最多走多少步；0 = 不设上限
device_timeout_s = 20.0              # how long to wait for the phone to answer
reconnect_grace_s = 30.0             # 手机掉线后，进行中的任务等它回来多久；0 = 立刻放弃
sensitive_words  = ["确认支付", "立即付款", "转账", "提交订单", "发送", "删除", "pay now", "place order", "send", "delete"]  # a tap on these asks first; 这里是节选，默认列表有 22 个词
```

`base_url`、`api_key` 为空时沿用 `[llm]`。`model` 为空时遵循 0.1.41 模型约定：对话使用中继时，选择 `/v1/models` 为 `gui` 推荐的模型，屏幕操作使用 `qwen3.5-397b-a17b`；对话使用自有服务商且目录标有 `vision` 时，使用该服务商的 `defaults.hands`，百炼为 `qwen3.8-27b`，智谱为 `glm-4.6v`，沿用对话 key；对话服务商不能识图，例如按目录 id 或主机判断为本地服务器，而账号已登录，则用账号 key 调用中继的屏幕操作模型，对话模型保持原处；其他情况沿用对话模型，未收录服务地址也如此。

明确填写 `model` 时始终优先。只有操作器的 `base_url` 指向另一项服务时才需单独 key。每次手机任务的轨迹保存在 `<data_dir>/phone-traces/`，保留最近 200 条，可用 `nanomuse phone traces` 查看。

应用通过 `PUT /api/connections/gui` 保存此配置，`provider` 规则与 `PUT /api/connections/llm` 相同：可以填 `openai`、`openai_responses` 协议，`chatgpt`，或 `bailian` 等目录 id。目录 id 自带接口地址，`base_url` 可以留空。不在目录中或运行时不支持其协议的 id 会返回 400，并列出可选项。响应及 `GET /api/connections` 的 `gui` 中，包含原始 `provider`、由协议与 URL 对应到的目录 `provider_id`、`effective_model`，以及 `effective_source`，来源为 `gui`、`chat` 或 `cloud`。

### MCP 服务器 {#mcp-servers}

支持 [Model Context Protocol](https://modelcontextprotocol.io) 的服务可以接入为 `<server>__<tool>` 工具。每次调用都按你指定的风险等级经过哨兵检查。

```toml
[[mcp.servers]]
name    = "filesystem"
command = "npx"
args    = ["-y", "@modelcontextprotocol/server-filesystem", "./workspace"]
risk    = "moderate"             # safe | moderate | sensitive

[[mcp.servers]]
name               = "calendar"
url                = "http://localhost:8000/mcp"   # streamable HTTP; falls back to SSE
headers            = { Authorization = "Bearer {{vault:CALENDAR_KEY}}" }  # 每次请求 `url` 服务器时发送
risk               = "sensitive"
egress             = true         # counts as network egress for taint tracking
reads_private_data = true         # taints the conversation when called
connect_timeout_s  = 30           # 握手（连接、initialize、工具列表）的秒数；超时就跳过这个服务器
call_timeout_s     = 120          # 一次调用的秒数；超时这次调用失败，任务继续

# one tool of a server may differ from the server's defaults
[mcp.servers.tools.list_events]
risk               = "moderate"
[mcp.servers.tools.delete_event]
risk               = "sensitive"
reads_private_data = false
```

不填 `egress` 时，程序根据地址判断是否向外发送数据：`url` 指向其他主机时，每次调用的参数都会发过去，因此算作向该主机外发；如果对话已读取私密数据，污染追踪会要求先审批，除非该主机在 `egress_allowlist` 中。通过 `command` 启动的本地程序或回环地址默认不算外发。你也可以显式设置 `egress` 覆盖判断。审批卡片和审计日志只记录工具名与参数结构，例如字符串长度、列表长度、对象键，不记录参数值。

可选的 `tools` 配置按工具名填写，不含 `<server>__` 前缀，未指定的项沿用服务器默认值。手机内置工具也用这个机制：应用能力无需配置即以 `device` 服务器出现，见 [device.md](device.md)，各工具的默认值来自 `nanomuse/runtime.py`。

`url` 服务器可通过 `headers` 设置固定请求头。无论使用 Streamable HTTP 还是回退到 SSE，只有协议、主机和端口都与配置一致时才会发送这些请求头。`Accept`、`Content-Type`、`Last-Event-ID`、`MCP-Protocol-Version` 和 `MCP-Session-Id` 由传输层设置，不能手动指定。本地命令通过 `env` 获取 key，例如 `env = { AMAP_MAPS_API_KEY = "{{vault:AMAP_KEY}}" }`。两种方式都在连接时解析保险库引用。更改请求头可能会切换账号，修改后请在动态里重新选择要关注的资源。

如果当前安装的 Python `mcp` 包无法限制请求头的发送范围，nanoMuse 会跳过该服务器并提示升级 `mcp`。未配置请求头的服务器仍可使用。`nanomuse config show` 会列出请求头名称，除单独的保险库引用外，所有值都会遮住。移除或替换已保存的服务器时，运行时会关闭旧连接，包括启动时自动恢复的连接。

在「连接」页填写 URL 后，点「添加请求头」。你可以直接填写值，也可以填一个保险库引用，引用前可加 `Bearer`、`Basic` 或 `Token` 和一个空格。应用会把你输入的值存入保险库，请求头存为 `MCP_<SERVER>_HEADER_<KEY>`，环境变量存为 `MCP_<SERVER>_<KEY>`，例如 `MCP_AMAP_AMAP_MAPS_API_KEY`。遇到重名时，应用会在末尾加上编号。`app-settings.json` 只保留引用。移除服务器时，只删除为它创建的条目。你自己填写的引用会原样保留。`config.toml` 中的明文值仍可使用，「连接」页会标出相应名称，提醒你移入保险库。

无法响应的服务器会记录日志并跳过，智能体仍会启动，只是没有该服务的工具。日志会标明服务器名称及传输错误，将所有 URL 查询参数值隐藏为 `?key=***`，并移除保险库敏感值，避免被拒绝的 key 写进 `logs/`。

内置技能使用的三个中国服务通过 MCP 提供，`config/config.example.toml` 含有相应配置：高德地图是托管服务，`AMAP_KEY` 放保险库；12306 使用 `npx -y 12306-mcp`，无需 key，只能查票；快递100 是托管服务，使用 `KUAIDI100_KEY`，按快递单号付费。哪些服务已在手机根文件系统中实际运行，以及其他可选服务，见 [services.md](services.md)。

## `[cost]` {#cost}

要在 Python 运行时估算费用，可以设置月预算，也可以为至少一个模型填写单价。默认两项都没设置，不记账。把 `model-name` 换成模型 ID，按每百万 token 的美元价格填写输入和输出单价。下面的金额仅作示例。

```toml
[cost]
monthly_budget_usd = 10    # 0 disables the monthly budget
mode = "off"               # off | warn | hard
device_id = ""             # defaults to "this-device"

[cost.prices."model-name"]
input_per_million = 0.1
output_per_million = 0.5
```

任务结束时，运行时会把[统计到的用量](runtime-budgets.md)写入 `data_dir` 下的 `cost_ledger.jsonl`，每个有用量的模型记一行。命令行和服务器使用同一数据目录时共用账本，目录不同则各自计费。没填单价的模型按零元计，修改单价不会重算以前的费用。估算结果可能与服务商账单不同。

`off` 只记账。月预算大于零时，`warn` 在费用达到预算后生成一条提醒，每月一次，可通过 `MonthlyBudgetGate.pending_alert()` 读取，任务继续执行。`hard` 按本地时间计算当月已入账的费用，达到预算后拒绝新任务。已经开始的任务仍可能产生费用。读取提醒和临时放行一个任务（`override_once()`）都只提供 Python 接口，App 没有对应的通知或审批入口。

## `[decider]` {#decider}

要了解有多少任务会达到指定的难度阈值，可以设置 `enabled = true`。默认的 `shadow` 模式只记录评分。两种模式都不会改变哨兵的权限判断。默认不发起评分请求，也不写评分日志。

```toml
[decider]
enabled = false
mode = "shadow"
threshold = 0.6
timeout_seconds = 1.5
model = ""
escalated_model = ""
```

开启后，每个通过月预算检查的任务都会先向本轮使用的服务商额外请求一次评分。请求只发送任务开头最多 2,000 个字符，不附带对话历史、附件或工具。`model` 留空时使用本轮模型，也可以指定同一服务商的其他模型。评分可能产生额外费用，也会增加等待时间。运行时最多等待 `timeout_seconds` 秒；请求失败或回复格式不正确时，任务照常继续。

`data_dir` 下的 `decider-log.jsonl` 会记录等待时间、所发文本的哈希值，以及失败类别或 0 到 1 之间的难度分数。分数达到 `threshold` 时，`would_choose` 记为 `escalated`，低于阈值则记为 `default`。评分日志不保存任务原文或模型回复。评分不占用[单次任务预算](runtime-budgets.md)。启用[费用账本](#cost)后，收到回复的评分请求会以 `decider:task_difficulty` 记入当月费用，即使回复格式不正确。超时未收到回复时，账本不会记这笔费用，但服务商仍可能收费。

如需让复杂任务使用更强的模型，将 `mode` 设为 `"active"`，并在 `escalated_model` 填写同一服务商的另一个模型名。对每个任务（包括小组子任务），运行时会把难度达到 `threshold` 的各档概率相加。默认阈值 0.6 对应最高两档。只有当概率之和 `p_escalate` 也达到这个阈值，且新模型客户端可用时，才会为本次任务切换模型。评分和任务都使用本轮选定的服务商，任务结束后恢复原模型。客户端暂时无法创建时，下个任务仍可重试。

`active` 模式的日志里，`acted` 表示实际有没有切换模型。它可能与 `would_choose` 不同，后者比较的是加权分数，而不是 `p_escalate`。`escalated_model` 留空、与当前模型同名或客户端不可用时，任务继续使用原模型。日志会记录所用模型和未切换的原因。可选脚本 `scripts/decider_calibration.py` 可用模拟任务评估阈值，会实际调用模型，可能产生费用。

## `[squad]` {#squad}

Python 程序可以用 `Squad.dispatch` 分派子任务。只改配置不会让服务器自动创建小组。默认情况下，接入存储的小组只把任务记入 `squad.db`，不执行。

```toml
[squad]
execute = false
max_depth = 2
max_per_root = 0
cheap_model = ""
stall_after_errors = 3
max_tool_calls = 0
```

- 根任务深度为 0。`max_per_root` 限制整棵树的任务数，`max_tool_calls` 限制单个子任务调用工具的次数。两项设为 0 时不额外限制，智能体自身的限制仍然生效。如果工具一直没有调用成功，连续出现 `stall_after_errors` 次相同错误就会停止任务。
- `research` 和 `verify` 只读，使用同一服务商的 `cheap_model`，留空则使用 `[llm]` 的模型。`execute` 使用 `[llm]`，默认也只读，只有分派时明确指定 `mode` 为 `work` 才能执行写操作。`notify` 只记录消息。
- `Squad.dispatch` 按角色和父任务中更严格的一方确定风险上限。上限内的操作仍需经过 Sentinel。底层的 `SquadStore.enqueue` 不会应用角色预设。
- 服务器启动时会检查已有记录，保留其他在线服务器正在处理的任务。已经开始后中断的任务不会自动重试，即使没有费用记录，也可能已经执行过操作。

运行示例前请配置 `[llm]`，并设 `execute = true`。示例会拒绝需要审批的操作。接入现有应用时，请把应用的 Sentinel、交互界面和 `cost_recorder` 传给 `build_factory`，沿用审批流程和费用记录。默认模型和低成本模型都在创建客户端时通过 Sentinel 的保险库解析 `llm.api_key`。

```python
import asyncio
from contextlib import closing
from pathlib import Path

from nanomuse.config import load_settings
from nanomuse.sentinel import AuditLog, Sentinel
from nanomuse.team.runner import build_factory
from nanomuse.team.squad import Squad
from nanomuse.team.store import SquadStore
from nanomuse.tools import Files, Terminate, ToolCollection
from nanomuse.ui import HeadlessUI
from nanomuse.vault import CredentialVault


async def main() -> None:
    settings = load_settings()
    settings.ensure_dirs()
    options = settings.squad
    audit = AuditLog(settings.audit_file)
    ui = HeadlessUI(approve=False)
    vault = CredentialVault(settings.vault_file, settings.vault_key_file)
    with closing(SquadStore(
        settings.squad_db,
        max_depth=options.max_depth,
        max_per_root=options.max_per_root,
    )) as store:
        factory = build_factory(
            settings,
            tools=ToolCollection(Terminate(), Files(workspace=Path(settings.agent.workspace))),
            sentinel=Sentinel(settings.sentinel, audit, ui, vault=vault),
            ui=ui,
            audit=audit,
            store=store,
        )
        squad = Squad.form(store=store, execute=options.execute, factory=factory)
        if squad.dispatch("research", "Read the workspace notes and report what they say.", {}):
            await squad.wait_idle()
            for child in store.children(squad.root_assignment_id or ""):
                print(child.status, child.result)


if __name__ == "__main__":
    asyncio.run(main())
```

## `[tool_bridge]` {#tool_bridge}

```toml
[tool_bridge]
enabled = false
```

工具说明占用太多上下文时，可以设置 `enabled = true`，缩短每次发给模型的工具列表。模型可以用 `find_tools` 查找其他工具，最多返回三个匹配工具及其参数说明，再用 `use_tool` 按名称调用。运行中新增或移除的工具也会反映在查询结果里，包括 MCP 工具。

核心工具和 `send_email`、`device_notify`、`delegate`、`peers` 等工具仍然直接列出。查到工具并不表示已获许可。哨兵会分别检查 `use_tool` 和实际调用的工具，因此可能需要两次审批。子任务仍受自身的工具范围和风险上限约束。查找工具本身不会调用模型，但让模型根据查找结果选择工具可能多用一轮。此功能默认关闭。

## `[server]` {#server}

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

`update_check` 每天检查一次最新版本，优先访问下载镜像索引 `nanomuse.cn/dl/index.json`，没有响应时再访问 `api.github.com`。点击「现在检查」可以提前检查；失败时，例如运行时先于网络启动，会在一小时后重试。结果显示在设置 → 关于，包含版本号和发布页链接。检查不会下载安装文件，也不会发送安装信息，请求的 `User-Agent` 只携带运行时版本号。设置 `NANOMUSE_NO_UPDATE_CHECK=1` 也能关闭。通过 `NANOMUSE_CLOUD_KEY` 启动的托管网页会话从不检查，由运营者负责更新。

这些设置仅适用于 Python 运行时。Windows 桌面外壳会在启动后及每六小时独立检查。它默认开启自动下载并保存开关状态，但计费或未知网络需要用户主动下载，见[桌面版](desktop.md#updating-on-windows)。

## 数据保存在哪里 {#where-things-live}

| 路径 | 内容 |
|---|---|
| `~/.nanomuse/`（`data_dir`） | 以下数据的根目录 |
| `memory.db`、`goals.db` | SQLite 数据库 |
| `vault.enc`、`vault.key` | 加密的敏感信息和加密密钥，也可使用 `NANOMUSE_VAULT_KEY` |
| `audit.jsonl` | 只追加、不覆盖的审计日志 |
| `cost_ledger.jsonl` | 可选的模型用量和预估费用记录 |
| `decider-log.jsonl` | 可选的任务难度评分和失败类别记录 |
| `approvals.json` | 已授予 24 小时或永久的权限，包含工具、目标、范围、到期时间 |
| `app-settings.json` | 应用连接页的设置，覆盖 `config.toml`，只有 `{{vault:NAME}}` 引用，没有真实密钥 |
| `chatgpt.json` | ChatGPT 登录 token，权限 0600，`nanomuse chatgpt logout` 可删除 |
| `sessions/` | CLI 对话历史 |
| `skills/<name>/SKILL.md` | Agent Skills 格式的自定义技能，同名时替换内置技能 |
| `threads/`、`profile.json`、`ideas.json`、`server_token`、`logs/` | 应用状态 |
| `./workspace`（`agent.workspace`） | 智能体读写的文件；`screenshots/` 保留手机最近发送的 400 张截图，手机轨迹会引用这些文件 |
