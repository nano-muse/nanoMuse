"""Configuration loading.

Search order for the TOML config file:

1. explicit path (``--config`` / :func:`load_settings(path)`)
2. ``$NANOMUSE_CONFIG``
3. ``./config/config.toml``
4. ``~/.nanomuse/config.toml``

String values may reference environment variables with ``${VAR}`` or
``${VAR:-default}`` so that secrets never have to live in the file itself.
A handful of ``NANOMUSE_*`` environment variables override the most common
settings (see :func:`_apply_env_overrides`). Whatever was changed from the app
(``<data_dir>/app-settings.json``: model, connectors, MCP servers) is layered on
top; secrets it refers to live in the vault as ``{{vault:NAME}}``.
"""

from __future__ import annotations

import codecs
import hashlib
import json
import os
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from types import UnionType
from typing import Any, Literal, Union, get_args, get_origin
from urllib.parse import urlparse, urlsplit

from pydantic import BaseModel, Field, PrivateAttr, field_validator, model_validator

from nanomuse.logger import logger
from nanomuse.private import keep_private
from nanomuse.schema import RiskLevel

DEFAULT_DATA_DIR = Path.home() / ".nanomuse"
_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


# ----------------------------------------------------------------------------- models
#: the wire protocols the runtime speaks, as ``provider`` values; besides these, ``provider``
#: may name a catalogue entry (``nanomuse/llm/providers.json``: ``bailian``, ``openai``,
#: ``openrouter``, …), which fills in the protocol and the endpoint, or ``chatgpt`` — the
#: ChatGPT sign-in (``nanomuse chatgpt login``), which needs no key and no URL
PROTOCOLS: tuple[str, ...] = ("openai", "openai_responses")
CHATGPT_PROVIDER = "chatgpt"
GEMINI_OAUTH_PROVIDER = "gemini_oauth"


def check_provider(value: str) -> str:
    from nanomuse.llm import catalogue

    v = str(value or "").strip()
    if not v:
        return "openai"
    if v in PROTOCOLS or v in (CHATGPT_PROVIDER, GEMINI_OAUTH_PROVIDER):
        return v
    entry = catalogue.load().get(v)
    if entry is None:
        choices = ", ".join(
            (*PROTOCOLS, CHATGPT_PROVIDER, GEMINI_OAUTH_PROVIDER, *catalogue.load().ids())
        )
        raise ValueError(f"unknown provider {v!r}; one of: {choices}")
    if catalogue.protocol_provider(entry.protocol) is None:
        raise ValueError(
            f"provider {v!r} speaks {entry.protocol}, which the runtime does not; "
            "OpenRouter carries the same models in the OpenAI shape"
        )
    return v


def resolve_provider(provider: str, base_url: str | None) -> tuple[str, str | None]:
    """What a ``provider`` setting means on the wire: the protocol (``openai`` /
    ``openai_responses`` / ``chatgpt`` / ``gemini_oauth``) and the base URL — the catalogue's when the slot
    names an entry and leaves ``base_url`` empty."""
    if provider in PROTOCOLS or provider in (CHATGPT_PROVIDER, GEMINI_OAUTH_PROVIDER):
        return provider, base_url
    from nanomuse.llm import catalogue

    entry = catalogue.load().get(provider)
    if entry is None:
        return "openai", base_url
    protocol = catalogue.protocol_provider(entry.protocol) or "openai"
    return protocol, (base_url or entry.base_url or None)


class LLMSettings(BaseModel):
    provider: str = "openai"
    model: str = "deepseek-flash"
    base_url: str | None = "https://api.deepseek.com"
    api_key: str = ""
    max_tokens: int = 4096
    temperature: float = 0.3
    timeout: float = 180.0
    max_retries: int = 5
    stream: bool = True
    # "auto":   the provider's function-calling API; if the endpoint rejects the `tools`
    #           field (Ollama for a model without a tool template, vLLM without a tool
    #           parser) switch to prompt mode for the rest of the run.
    # "native": always the function-calling API.
    # "prompt": describe tools in the prompt and parse <tool_call> blocks — works with
    #           any chat model, including endpoints that silently ignore `tools`.
    tool_mode: Literal["auto", "native", "prompt"] = "auto"
    # Pictures the user attaches in chat go to the model as images.
    # "auto": send them; if the endpoint rejects image content (DeepSeek, most text-only
    #         models) send the text only from then on and tell the user once.
    # "on":   always send them (the call fails when the model cannot take images).
    # "off":  never — the model gets the file names and can read text files with `files`.
    vision: Literal["auto", "on", "off"] = "auto"
    # Send `reasoning_content` back with assistant messages (DeepSeek thinking-mode
    # tool calling wants this on some endpoints).
    pass_reasoning: bool = False
    # The models that draw and animate the agent's face (the avatar studio), on the same
    # host and key as the chat model. Empty: the relay's image model when the account is the
    # provider, qwen-image-3.0 on Alibaba Cloud Model Studio, none elsewhere.
    image_model: str = ""
    video_model: str = ""
    # Where the asynchronous video API (`/api/v1/uploads`, `…/video-synthesis`, `/api/v1/tasks`)
    # lives when it is not at the chat model's host — a relaying host, such as the showcase
    # gateway, tells its runtimes this way. Empty: the chat host's root, on hosts that have it.
    video_base_url: str = ""
    # An HTTP(S) or SOCKS proxy for this slot's requests only (`http://host:port`,
    # `http://user:pass@host:port`, `socks5://host:port`), for a provider that this machine's
    # network cannot reach directly. Empty: the environment's HTTPS_PROXY / NO_PROXY apply as
    # usual. Honoured by the ChatGPT sign-in (`provider = "chatgpt"`): the Codex endpoint, the
    # token refresh and the usage check all go through it; never nanoMuse Cloud.
    proxy: str = ""
    extra_headers: dict[str, str] = Field(default_factory=dict)
    extra_body: dict[str, Any] = Field(default_factory=dict)

    @field_validator("provider")
    @classmethod
    def _known_provider(cls, v: str) -> str:
        return check_provider(v)

    @field_validator("base_url")
    @classmethod
    def _strip_slash(cls, v: str | None) -> str | None:
        return v.rstrip("/") if v else v

    @model_validator(mode="after")
    def _provider_defaults(self) -> LLMSettings:
        """The DeepSeek defaults for ``model`` and ``base_url`` belong to the plain
        ``openai`` protocol; a slot that names the ChatGPT sign-in or a catalogue entry and
        leaves them out gets that provider's own."""
        if self.provider in PROTOCOLS:
            return self
        if "base_url" not in self.model_fields_set:
            self.base_url = None
        if "model" not in self.model_fields_set:
            if self.provider in (CHATGPT_PROVIDER, GEMINI_OAUTH_PROVIDER):
                self.model = ""
            else:
                from nanomuse.llm import catalogue

                entry = catalogue.load().get(self.provider)
                self.model = (entry.defaults.get("chat") if entry else "") or ""
        return self

    @property
    def protocol(self) -> str:
        """``openai`` / ``openai_responses`` / ``chatgpt`` — what ``provider`` speaks."""
        return resolve_provider(self.provider, self.base_url)[0]

    @property
    def endpoint(self) -> str | None:
        """``base_url``, or the catalogue entry's when ``provider`` names one."""
        return resolve_provider(self.provider, self.base_url)[1]


class MediaSettings(BaseModel):
    """One of the ``[image]`` / ``[video]`` slots: where pictures or clips come from when it
    is not the chat model's host. ``provider`` is a catalogue id (``bailian``, ``openai``,
    ``gemini``, …) or empty; ``base_url`` fills in from the catalogue when empty; ``api_key``
    falls back to the chat model's key when the host is the same. All empty (the default):
    pictures and clips come from the chat model's host as before — the account's model, or
    Alibaba Cloud Model Studio's — and ``[llm] image_model`` / ``video_model`` still work."""

    provider: str = ""
    model: str = ""
    base_url: str | None = None
    api_key: str = ""

    @field_validator("provider")
    @classmethod
    def _known_provider(cls, v: str) -> str:
        return check_provider(v) if str(v or "").strip() else ""

    @field_validator("base_url")
    @classmethod
    def _strip_slash(cls, v: str | None) -> str | None:
        return v.rstrip("/") if v else v

    @property
    def configured(self) -> bool:
        return bool(self.provider or self.model or self.base_url)

    @property
    def endpoint(self) -> str | None:
        """``base_url``; or the catalogue's for ``provider`` (the plain protocol names
        ``openai`` / ``openai_responses`` mean OpenAI's own endpoint here)."""
        if self.base_url or not self.provider:
            return self.base_url
        from nanomuse.llm import catalogue

        entry = catalogue.load().get("openai" if self.provider in PROTOCOLS else self.provider)
        return (entry.base_url or None) if entry else None


class TaskBudgetSettings(BaseModel):
    """Per-task limits shared with nested screen operators. Zero disables a limit.

    Prices are user-supplied upper rates across every model the task may use.
    """

    max_total_tokens: int = Field(default=0, ge=0)
    max_cost_usd: float = Field(default=0, ge=0, allow_inf_nan=False)
    max_seconds: float = Field(default=0, ge=0, allow_inf_nan=False)
    input_usd_per_million: float = Field(default=0, ge=0, allow_inf_nan=False)
    output_usd_per_million: float = Field(default=0, ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _priced_limit(self) -> TaskBudgetSettings:
        if self.max_cost_usd and not (self.input_usd_per_million or self.output_usd_per_million):
            raise ValueError("a cost budget needs input or output USD rates per million tokens")
        return self


class AgentSettings(BaseModel):
    name: str = "nanoMuse"
    max_steps: int = 30
    # Where the agent's files live. A relative path is relative to the current directory, which is
    # what a terminal user expects. When nothing is configured, Settings resolves it: a `workspace/`
    # in the current directory when there is one, otherwise `<data_dir>/workspace` — so a runtime
    # started from a read-only place (the desktop shell from /Applications or Program Files, whose
    # working directory may even be /) never tries to create a folder where it cannot.
    workspace: Path = Path("./workspace")
    # Directories outside the workspace the files tool may read and write (e.g. "~/Documents").
    extra_roots: list[Path] = Field(default_factory=list)
    # "auto" → answer in the user's language; or force e.g. "zh" / "en".
    language: str = "auto"
    max_context_messages: int = 80
    # Approximate input tokens (4 UTF-8 bytes per text token, a CJK character at 1.5), with tools and images. 0 = no cap.
    max_context_tokens: int = Field(default=0, ge=0)
    budget: TaskBudgetSettings = Field(default_factory=TaskBudgetSettings)
    # How many of the newest image-bearing messages keep their pictures in a model request.
    # A computer- or phone-hands session adds a screenshot or two per step, and the whole
    # conversation goes up again on every step: a dozen 4K screenshots passed the relay's
    # body limit (0.1.37, 413 too_large). Older ones are replaced by a short note so the
    # model still knows a screenshot was there. 0 = keep every picture.
    max_context_images: int = 4
    show_thinking: bool = False
    # Opt-in read-only shadow goal evaluation (records to <data_dir>/goal-shadow.db).
    goal_shadow_eval: bool = False
    # Optional free-text profile injected into the system prompt.
    user_profile: str = ""
    # Extra instructions appended to the system prompt.
    instructions: str = ""


class SentinelRule(BaseModel):
    tool: str = "*"
    # argument name -> glob pattern matched against str(value)
    match: dict[str, str] = Field(default_factory=dict)
    action: Literal["allow", "ask", "deny"] = "ask"
    reason: str = ""


class ReviewSettings(MediaSettings):
    """An optional observation-only reviewer, with bounded requests and no policy authority."""

    mode: Literal["off", "observe"] = "off"
    base_url: str = ""
    timeout: float = Field(default=5.0, ge=0.1, le=30.0, allow_inf_nan=False)
    max_input_chars: int = Field(default=6000, ge=1000, le=16000)
    max_output_tokens: int = Field(default=1024, ge=64, le=4096)

    @field_validator("base_url")
    @classmethod
    def _review_address(cls, value: str) -> str:
        if value:
            parts = urlsplit(value)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise ValueError("The review model address must use HTTP or HTTPS.")
            if parts.username is not None or parts.password is not None:
                raise ValueError("Keep credentials in the review API key field.")
            if parts.query or parts.fragment:
                raise ValueError("The review model address cannot contain a query or fragment.")
            _ = parts.port
        return value

    @model_validator(mode="after")
    def _bind_separate_key(self) -> ReviewSettings:
        # A TOML key must not follow a one-turn provider or a later chat endpoint.
        # An explicit catalogue provider has a stable endpoint; otherwise require a URL.
        if self.api_key and not self.base_url:
            endpoint = self.endpoint
            if not endpoint:
                raise ValueError("Set a review provider or address before a separate API key.")
            self.base_url = endpoint
        return self


# Keep the original value readable without expanding an existing user's grants.
UNATTENDED_MODES = ("unattended", "unattended_local")
SENTINEL_MODES = ("ask", "strict", "auto", *UNATTENDED_MODES)


class SentinelSettings(BaseModel):
    # ask    : safe/moderate run freely, sensitive actions need approval (default)
    # strict : moderate *and* sensitive actions need approval
    # auto   : existing CLI policy, with warnings and private-data checks
    # unattended_local : skip discretionary approvals for work requested locally
    mode: Literal["ask", "strict", "auto", "unattended", "unattended_local"] = "ask"
    always_ask_tools: list[str] = Field(default_factory=lambda: ["send_email", "shell"])
    always_allow_tools: list[str] = Field(default_factory=list)
    deny_tools: list[str] = Field(default_factory=list)
    # Domains the agent may reach *without* approval even after it has read private
    # data (mirrors Muse's "short list of pre-approved destinations").
    egress_allowlist: list[str] = Field(
        default_factory=lambda: [
            "duckduckgo.com",
            "*.duckduckgo.com",
            "wikipedia.org",
            "*.wikipedia.org",
            "github.com",
            "*.github.com",
            "*.githubusercontent.com",
            "pypi.org",
            "*.pypi.org",
        ]
    )
    rules: list[SentinelRule] = Field(default_factory=list)
    audit_file: Path | None = None
    # Sign each audit entry with a hash chain (docs/sentinel.md). Opt-in:
    # off by default, entries stay plain and no signing key is read or made.
    # Turning it off again does not orphan a signed log: verification checks
    # signed entries either way.
    audit_signing: bool = False
    # Enable taint tracking: once the agent has read private data, network egress to
    # non-allowlisted destinations requires approval.
    taint_tracking: bool = True
    # Put the gatekeeper process (nanomuse/sentinel/gatekeeper.py) in the loop: it
    # holds the audit signing key and its own copy of the standing permissions, is
    # consulted on every tool call, can veto any of them, and settles calls its
    # permissions cover. Off by default. When on, a gatekeeper that cannot start
    # or cannot be reached refuses calls rather than letting them through
    # undecided, and the app itself does not start without one. The key comes
    # from the OS keychain (service nanomuse-gatekeeper, account audit-signing);
    # provision it with `nanomuse gatekeeper-keygen`.
    gatekeeper: bool = False
    # Where the gatekeeper listens; the default is gatekeeper.sock in the data
    # directory. On macOS a socket path is limited to about 100 characters, so a
    # deep data directory needs a shorter explicit path.
    gatekeeper_socket: Path | None = None
    review: ReviewSettings = Field(default_factory=ReviewSettings)


class MemorySettings(BaseModel):
    enabled: bool = True
    max_inject: int = 20
    # Recall by meaning. Memories are embedded once and a message finds the ones that mean
    # the same thing, in any language ("写邮件给房东" finds "the landlord is Bob Li"); the
    # keyword recall stays and the two rankings are fused.
    #   auto: use the endpoint's /embeddings when it has one (OpenAI, Ollama, most gateways;
    #         DeepSeek has none) and fall back to keyword recall when it does not
    #   on:   insist — recall stays by keyword when the call fails, and `doctor` says so
    #   off:  keyword recall only
    embeddings: Literal["auto", "on", "off"] = "auto"
    # Empty → a default for the endpoint: text-embedding-3-small on OpenAI and most
    # gateways, qwen3-embedding:0.6b on Ollama.
    embedding_model: str = ""
    # Empty → the model's endpoint and key (llm.base_url / llm.api_key). Set these to use a
    # different service for embeddings than for chat — Ollama next to DeepSeek, say.
    embedding_base_url: str = ""
    embedding_api_key: str = ""

    @field_validator("embedding_base_url")
    @classmethod
    def _strip_slash(cls, v: str) -> str:
        return v.rstrip("/")


def _email_vault_key(name: str) -> str:
    """The vault key stem for a named email account: the name uppercased, with every run
    of characters that are not letters or digits turned into one underscore, so the
    account ``work`` reads EMAIL_WORK_ADDRESS and EMAIL_WORK_PASSWORD.

    A name with characters outside that set (a Chinese name, say) loses them in the
    slug -- a name written only in such characters slugs to nothing at all -- so two
    different names could land on the same entries. Those names get a short hash of
    the name itself appended, which keeps every name on its own entries; plain ASCII
    names keep the entries they have always used."""
    slug = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_").upper()
    if re.search(r"[^A-Za-z0-9 _.\-]", name):
        digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:8].upper()
        slug = f"{slug}_{digest}" if slug else f"ACCOUNT_{digest}"
    return slug or "ACCOUNT"


class EmailAccountSettings(BaseModel):
    """One extra mailbox of the email connector, from a ``[[connectors.email.accounts]]``
    block. The ``[connectors.email]`` fields themselves are the first mailbox; each of
    these adds one more under its ``name``. An empty ``address`` or ``password`` means
    the vault entries EMAIL_<NAME>_ADDRESS and EMAIL_<NAME>_PASSWORD (see
    :func:`_email_vault_key`); set them here, as vault placeholders, to use other names."""

    name: str
    imap_host: str = ""
    imap_port: int = 993
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_starttls: bool = True
    address: str = ""
    password: str = ""
    # Strip one-time passcodes / password-reset links before the model reads a mail.
    scrub_secrets: bool = True

    @field_validator("name")
    @classmethod
    def _nonempty_name(cls, name: str) -> str:
        if not name.strip():
            raise ValueError("every connectors.email.accounts entry needs a name")
        return name


class EmailSettings(BaseModel):
    enabled: bool = False
    imap_host: str = ""
    imap_port: int = 993
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_starttls: bool = True
    # Values may be vault placeholders such as "{{vault:EMAIL_PASSWORD}}" — the model
    # never sees them; the Sentinel resolves them right before the connector runs.
    address: str = "{{vault:EMAIL_ADDRESS}}"
    password: str = "{{vault:EMAIL_PASSWORD}}"
    # Strip one-time passcodes / password-reset links before the model reads a mail.
    scrub_secrets: bool = True
    # Further mailboxes, each with its own servers and credentials. Empty (the default)
    # is the single-mailbox setup this connector has always had.
    accounts: list[EmailAccountSettings] = Field(default_factory=list)
    # The name of the account a call uses when it names none; "" is the mailbox the
    # fields above describe.
    default_account: str = ""

    @model_validator(mode="after")
    def _check_accounts(self) -> EmailSettings:
        names = [account.name for account in self.accounts]
        if len(set(names)) != len(names):
            raise ValueError("connectors.email.accounts names must be unique")
        stems: dict[str, str] = {}
        for name in names:
            stem = _email_vault_key(name)
            if stem in stems:
                raise ValueError(
                    f"connectors.email.accounts names {stems[stem]!r} and {name!r} would "
                    f"both read the vault entries EMAIL_{stem}_ADDRESS and "
                    f"EMAIL_{stem}_PASSWORD; rename one of them"
                )
            stems[stem] = name
        if self.default_account and self.default_account not in names:
            raise ValueError(
                f"connectors.email.default_account {self.default_account!r} is not one of "
                "connectors.email.accounts"
            )
        return self

    def account_names(self) -> list[str]:
        """The names of the extra mailboxes, in configuration order."""
        return [account.name for account in self.accounts]

    def resolve(self, name: str | None = None) -> EmailSettings:
        """The settings of one mailbox: the one called ``name``, or the default account
        when ``name`` is None. The result is flat (its own ``accounts`` is empty) and
        carries the connector's ``enabled``. Raises ``ValueError`` for a name that is
        not configured."""
        if name is None:
            name = self.default_account
        if not name:
            return self.model_copy(update={"accounts": [], "default_account": ""})
        for account in self.accounts:
            if account.name == name:
                key = _email_vault_key(name)
                values = account.model_dump(exclude={"name"})
                if not values["address"]:
                    values["address"] = "{{vault:EMAIL_" + key + "_ADDRESS}}"
                if not values["password"]:
                    values["password"] = "{{vault:EMAIL_" + key + "_PASSWORD}}"
                return EmailSettings(enabled=self.enabled, **values)
        known = ", ".join(["(the main mailbox)", *self.account_names()])
        raise ValueError(f"no email account named {name!r}; configured accounts: {known}")

    def named_mailboxes(self) -> list[tuple[str, EmailSettings]]:
        """Every mailbox as ``(name, settings)``: ``""`` for the one the fields above
        describe, then each extra account in configuration order."""
        return [("", self.resolve(""))] + [
            (account.name, self.resolve(account.name)) for account in self.accounts
        ]

    def mailboxes(self) -> list[EmailSettings]:
        """Every mailbox's settings, the main one first."""
        return [settings for _name, settings in self.named_mailboxes()]


class CalendarFeedSettings(BaseModel):
    name: str
    # A private .ics link (Google, Outlook, iCloud, Fastmail, Nextcloud all have one) or a
    # local file. The link is usually the secret, so "{{vault:CALENDAR_WORK}}" works here.
    url: str


class CalendarSettings(BaseModel):
    enabled: bool = False
    feeds: list[CalendarFeedSettings] = Field(default_factory=list)
    refresh_minutes: int = 30
    # Working hours, for "when am I free" — local time.
    day_start: str = "09:00"
    day_end: str = "18:00"


class ContactSourceSettings(BaseModel):
    """A ``.vcf`` export or link: Google Contacts, iCloud, Outlook, Nextcloud … all export one."""

    name: str
    # a path, or a URL — a "{{vault:NAME}}" placeholder when the link is a secret
    url: str


class ContactsSettings(BaseModel):
    # On by default: even without a source the agent keeps its own book of the people
    # you tell it about ("Alice's address is …"), in <data_dir>/contacts.vcf.
    enabled: bool = True
    sources: list[ContactSourceSettings] = Field(default_factory=list)


class SearchSettings(BaseModel):
    """Who answers ``web_search``. DuckDuckGo needs nothing and is the default; Brave,
    Tavily, Serply, SpecStream, AI/ML API and SearchApi want a key, You.com, Parallel and Keenable take one or go without,
    WebRouter wants its extra installed and no key, SearXNG wants the URL of an instance. A failed search falls back to DuckDuckGo once,
    with a note, so a lapsed key does not stop a task."""

    provider: Literal[
        "duckduckgo",
        "brave",
        "tavily",
        "serply",
        "you",
        "parallel",
        "keenable",
        "specstream",
        "aimlapi",
        "searchapi",
        "webrouter",
        "searxng",
    ] = "duckduckgo"
    # Brave / Tavily / Serply / SpecStream / AI/ML API / SearchApi, You.com, Parallel and Keenable
    # optionally.
    # May be a vault placeholder: the app stores it as {{vault:SEARCH_API_KEY}}.
    api_key: str = ""
    # SearXNG: your instance, e.g. "http://127.0.0.1:8080".
    base_url: str = ""
    # False: a failed search fails, instead of going to DuckDuckGo's host as well.
    fallback: bool = True


class ConnectorSettings(BaseModel):
    email: EmailSettings = Field(default_factory=EmailSettings)
    calendar: CalendarSettings = Field(default_factory=CalendarSettings)
    contacts: ContactsSettings = Field(default_factory=ContactsSettings)
    search: SearchSettings = Field(default_factory=SearchSettings)


class SkillsSettings(BaseModel):
    """Skills: recipes for jobs, as ``SKILL.md`` folders (the Agent Skills format)."""

    enabled: bool = True
    # Where your own skills live; one folder per skill with a SKILL.md inside. Empty →
    # <data_dir>/skills. A skill here with the same name as a built-in one replaces it.
    dir: Path | None = None
    # Built-in skills to leave out (by name).
    disabled: list[str] = Field(default_factory=list)

    @field_validator("dir", mode="before")
    @classmethod
    def _empty_is_unset(cls, v: Any) -> Any:
        return None if isinstance(v, str) and not v.strip() else v


class SandboxSettings(BaseModel):
    """Each ``shell`` / ``python_execute`` call in its own bubblewrap namespace (Linux)."""

    # "auto": bubblewrap when it is installed and works here; "bwrap": insist (a startup
    # error otherwise); "off": commands run unboxed, with the scrubbed environment only.
    mode: Literal["auto", "bwrap", "off"] = "auto"
    # Directories from outside the box that commands may use — the home directory as a
    # whole stays out. `share_read_only` for the programs (a CLI under ~/.nvm), `share`
    # for state a tool must also write (its login, a token it refreshes). Both are bound
    # where they are and, when under the home directory, at the same place under the
    # box's own home, so a tool that looks in $HOME finds them.
    share: list[Path] = Field(default_factory=list)
    share_read_only: list[Path] = Field(default_factory=list)


class TriggerSettings(BaseModel):
    """Triggers start work from the world: new mail, an event about to start, a webhook."""

    # How often the inbox is looked at while a mail trigger is active.
    mail_poll_minutes: int = 5
    # Deliveries to one webhook closer together than this are refused (HTTP 429).
    hook_min_seconds: int = 10


class BrowserSettings(BaseModel):
    """The browser tool. On the phone (the app's local runtime) it is on by default and uses
    the app's own WebView; elsewhere it needs Playwright and is off until turned on."""

    enabled: bool = False
    headless: bool = True
    timeout_ms: int = 30_000
    # "auto": Playwright when installed, else the phone's WebView; or "playwright" / "device"
    backend: Literal["auto", "playwright", "device"] = "auto"
    # the starting user agent + viewport: "desktop", "mobile", or "" for the backend's own
    profile: Literal["", "desktop", "mobile"] = ""


class GUISettings(BaseModel):
    """Operating the apps on the user's phone through their screens (the GUI agent).

    Off by default. When on, and a phone (the Android app with its accessibility service,
    or the MobileGym module) is connected, the agent gets the ``phone_screen``,
    ``phone_act`` and ``phone_task`` tools. ``phone_task`` runs a step loop with its own
    model — a smaller, faster one that takes images is the usual choice (``model``); when
    left empty the main model does it. ``base_url`` / ``api_key`` default to the main
    model's, so one provider (e.g. 阿里云百炼) can serve both.
    """

    enabled: bool = False
    # Standalone operators use this; inside an Agent turn the parent's budget wins.
    budget: TaskBudgetSettings = Field(default_factory=TaskBudgetSettings)
    provider: str = "openai"
    model: str = ""
    base_url: str | None = None
    api_key: str = ""

    @field_validator("provider")
    @classmethod
    def _known_provider(cls, v: str) -> str:
        return check_provider(v)

    @property
    def endpoint(self) -> str | None:
        """``base_url``, or the catalogue entry's when ``provider`` names one and ``model``
        is set (an unset model means the main model's settings do the hands)."""
        if not self.model:
            return self.base_url
        return resolve_provider(self.provider, self.base_url)[1]

    # Steps one ``phone_task`` may take on the screen before it has to report back;
    # 0 (the default) is no cap — the task ends when it is done, asks, or is stopped.
    max_steps: int = 0
    # How long to wait for the phone to answer one request (screen or action).
    device_timeout_s: float = 20.0
    # How long a running task waits for a phone whose connection dropped to come back
    # (the Android app and the phone module reconnect within seconds; a page in a browser
    # that was switched away may take longer) before the task is given up. 0 = not at all.
    reconnect_grace_s: float = 30.0
    # Words on a screen (or a target element) that make an action *sensitive*: paying,
    # transferring money, sending, deleting, placing an order. Approval is asked every
    # time; no standing grant covers them. Kept specific on purpose — "支付" alone would
    # match the app name 支付宝 — and an element that is an app's name never counts.
    sensitive_words: list[str] = Field(
        default_factory=lambda: [
            "确认支付",
            "立即支付",
            "确认付款",
            "立即付款",
            "去付款",
            "付款",
            "免密支付",
            "极速支付",
            "先用后付",
            "一键购",
            "转账",
            "确认订单",
            "提交订单",
            "立即购买",
            "现在买",
            "立即抢",
            "马上抢",
            "抢购",
            "去结算",
            "立即结算",
            "拼单",
            "发起拼单",
            "去拼单",
            "立即拼单",
            "立即开团",
            "参团",
            "确认下单",
            "发送",
            "删除",
            "注销",
            "解绑",
            "pay now",
            "confirm payment",
            "purchase",
            "transfer",
            "send",
            "delete",
            "confirm order",
            "place order",
        ]
    )


class MCPToolPolicy(BaseModel):
    """What the Sentinel assumes about one tool of an MCP server, when the server's own
    defaults are too coarse::

        [mcp.servers.tools.delete_file]
        risk = "sensitive"

    A field left out keeps the server's value.
    """

    risk: RiskLevel | None = None
    egress: bool | None = None
    reads_private_data: bool | None = None


class MCPServerSettings(BaseModel):
    name: str
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str | None = None  # Streamable-HTTP / SSE endpoint
    # request headers for a `url` server, sent on both HTTP transports; a value may be a
    # vault placeholder (``Authorization = "Bearer {{vault:BOX_KEY}}"``), resolved when
    # the server is connected, like ``env``
    headers: dict[str, str] = Field(default_factory=dict, repr=False)
    risk: RiskLevel = RiskLevel.MODERATE
    # Whether a call sends data off this machine. Unset, it is read from the address: a
    # `url` on another host does (every argument travels there), a command or a loopback
    # address does not. Set it to say otherwise.
    egress: bool | None = None
    reads_private_data: bool = False
    # per-tool overrides, by the tool's own name on the server
    tools: dict[str, MCPToolPolicy] = Field(default_factory=dict)
    # seconds the handshake (connect, initialize, the tool list) and one call may take; a
    # server that stops answering is skipped at start, or its call fails, instead of
    # holding the runtime
    connect_timeout_s: float = 30.0
    call_timeout_s: float = 120.0

    def check_headers(self) -> None:
        """Check both submitted and vault-resolved headers without quoting their values."""
        if not self.headers:
            return
        url = urlsplit(self.url or "")
        if url.scheme not in ("http", "https") or not url.hostname or url.username is not None:
            raise ValueError("request headers need an HTTP or HTTPS URL without user info")
        reserved = {
            "host",
            "connection",
            "transfer-encoding",
            "content-length",
            "proxy-authorization",
            # The transport supplies these per request, including on reconnect.
            "accept",
            "content-type",
            "last-event-id",
            "mcp-protocol-version",
            "mcp-session-id",
        }
        seen: set[str] = set()
        for name, value in self.headers.items():
            if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name) or name.lower() in reserved:
                raise ValueError("invalid or reserved request header name")
            if name.lower() in seen:
                raise ValueError("request header names must be unique")
            seen.add(name.lower())
            if not re.fullmatch(r"[ -~]+", value) or value != value.strip():
                raise ValueError("invalid request header value")

    @property
    def remote_host(self) -> str | None:
        """The host a `url` points at when it is not this machine, else None."""
        if not self.url:
            return None
        from urllib.parse import urlsplit

        host = (urlsplit(self.url).hostname or "").lower()
        if (
            not host
            or host in ("localhost", "127.0.0.1", "::1", "0.0.0.0")
            or host.startswith("127.")
        ):
            return None
        return host

    @property
    def sends_out(self) -> bool:
        """`egress` as set, else whether the address is on another host."""
        return self.egress if self.egress is not None else self.remote_host is not None


class MCPSettings(BaseModel):
    servers: list[MCPServerSettings] = Field(default_factory=list)


class HandsSettings(BaseModel):
    """Hands on *this* computer's screen — the GUI operator with the machine it runs on
    under it (``computer_screen``, ``computer_act``, ``computer_task``). Off by default;
    the switch is Settings → Hands in the app. The model, the step cap and the sensitive
    words are shared with ``[gui]`` — one vision model serves the phone and the computer.
    """

    enabled: bool = False
    # "auto": the desktop app's operator when it started this runtime, else pyautogui when
    # installed, else xdotool on X11; or "desktop" / "pyautogui" / "xdotool"
    backend: Literal["auto", "desktop", "pyautogui", "xdotool"] = "auto"
    # How the model gives points: "pixels" of the picture it was shown (Qwen2.5-VL and the
    # computer_use dialect), or "norm1000" — a 0–1000 grid over the picture (Qwen3-VL's
    # default, UI-TARS). Boxes ([x1, y1, x2, y2]) are taken either way; their centre counts.
    coords: Literal["pixels", "norm1000"] = "pixels"
    # Where the hands work: "screen" — the whole screen and the system mouse; "window" —
    # one application's window on macOS, events delivered to that process, the person's
    # cursor untouched (nanomuse.computer.mac_window); "auto" — window on macOS as soon as
    # a target application is known, screen everywhere else.
    mode: Literal["auto", "screen", "window"] = "auto"
    # Widest picture handed to the model (the screen itself is operated at full size).
    max_image_width: int = 1600
    # A pause after each action before the next screenshot, so the screen has settled.
    settle_s: float = 0.6


class CloudSettings(BaseModel):
    """nanoMuse Cloud: the relay the phone signs in to with a phone-number or e-mail code. The
    account key lives in the vault (``NANOMUSE_CLOUD_KEY``); ``base_url`` is the relay.
    Signed in, the relay can be the model provider and the hub is reachable."""

    base_url: str = "https://cloud.nanomuse.cn"
    # Sign-in is part of setting up: the first-run flow does not finish without
    # an account (with it, the relay can be the model and the devices meet).
    # Self-hosters who run without a relay set this to false.
    required: bool = True
    # The account's models as a source (the apps' *Use nanoMuse Cloud models* switch). Off,
    # the relay leaves the automatic order of the hands, pictures and clips, and the hub's
    # listing; the sign-in itself stays (sync, the devices). Only the explicit "use nanoMuse
    # Cloud this time" button reaches it then.
    models: bool = True
    # Conversations synced between the account's devices (docs/every-device.md): the text
    # of the chats on the relay, so every device shows the same ones. The person's switch
    # in Settings → Data controls is what counts once set; this is the default for it.
    sync: bool = True


class SyncSettings(BaseModel):
    """Conversation sync, what this device sends and takes (contract C9). The account-wide
    switch is ``[cloud] sync``; these are per device."""

    # Main and side chats sync by default. A saved choice in sync.json takes
    # precedence over this setting. Set it to false for main-only sync.
    side_chats: bool = True


class HubSettings(BaseModel):
    """The hub: this computer as one of the account's devices (see docs/hub.md).

    ``enabled`` joins the hub whenever the Cloud account is signed in. ``remote_control``
    off answers other devices with ``info`` and nothing else. ``name`` is what the other
    devices call this one (empty: the host name). ``device_id`` is per installation and
    normally left to the app.
    """

    enabled: bool = True
    remote_control: bool = True
    name: str = ""
    device_id: str = ""


class PeersSettings(BaseModel):
    """Other people's agents (see docs/peers.md). Off until the owner turns it on: nothing
    listens and the agent has no tool for it."""

    enabled: bool = False
    # What the other person sees; empty: "nanoMuse".
    name: str = ""
    # The address the other person's nanoMuse reaches this one at; empty: this computer only.
    url: str = ""


class ServerSettings(BaseModel):
    """``nanomuse serve`` — the always-on agent behind the mobile-first web app."""

    host: str = "127.0.0.1"  # use 0.0.0.0 to reach it from your phone on the same network
    port: int = 8787
    # Require an access token (printed with a QR code on start). Never disable on a shared network.
    auth: bool = True
    token: str = ""  # empty → generated once and stored in <data_dir>/server_token
    # How long an approval card / question may wait for you before it is treated as "deny".
    approval_timeout: float = 3600.0
    # Extra origins allowed to call the API (only needed for the Vite dev server).
    cors_origins: list[str] = Field(default_factory=list)
    # Largest file the app may attach to a message (photos from a phone run 3–12 MB).
    max_upload_mb: int = 25
    # Ask the download mirror's index, then GitHub Releases (once a day, or on "Check now")
    # whether a newer nanoMuse is out, and say so under Settings → About. Nothing is downloaded
    # or reported. NANOMUSE_NO_UPDATE_CHECK=1 also turns it off.
    update_check: bool = True
    # How long the services (tools, MCP servers, the cloud account) may take before the
    # socket opens anyway; past it the app answers and /api/health names the step still running.
    start_grace: float = 4.0

    @property
    def local_url(self) -> str:
        """This server as this computer reaches it."""
        host = "127.0.0.1" if self.host in ("", "0.0.0.0", "::") else self.host
        return f"http://{f'[{host}]' if ':' in host else host}:{self.port}"


class PriceSettings(BaseModel):
    """Per-million-token rates for one model, in USD (the cost ledger's table)."""

    input_per_million: float = Field(default=0, ge=0, allow_inf_nan=False)
    output_per_million: float = Field(default=0, ge=0, allow_inf_nan=False)


class CostSettings(BaseModel):
    """The cost ledger over real runs, and the monthly budget gate.

    Recording is on only when a monthly budget or at least one price is
    set; with neither, no ledger is kept and nothing changes.  ``mode``
    is the gate: ``off`` records only, ``warn`` exposes the alert via
    the Python API, ``hard`` refuses new tasks once the month's
    recorded spend reaches the budget.
    """

    monthly_budget_usd: float = Field(default=0, ge=0, allow_inf_nan=False)
    mode: Literal["off", "warn", "hard"] = "off"
    device_id: str = ""  # empty: the ledger calls this device "this-device"
    prices: dict[str, PriceSettings] = Field(default_factory=dict)


class DeciderSettings(BaseModel):
    """Optional difficulty scoring. Shadow mode only logs the score; active mode
    can use a stronger model on the selected provider for a single task."""

    enabled: bool = False
    mode: Literal["shadow", "active"] = "shadow"
    threshold: float = Field(default=0.6, ge=0, le=1)
    timeout_seconds: float = Field(default=1.5, gt=0, allow_inf_nan=False)
    model: str = ""
    escalated_model: str = ""


class SquadSettings(BaseModel):
    """The squad task ledger and its execution switch (experimental).

    When a squad is formed with a store, its dispatches are written
    to ``squad.db`` in the data directory as assignments, past the
    ledger's enqueue guards.  ``max_depth`` caps how deep one task
    tree may go (a root is depth 0).  ``max_per_root`` caps how many
    assignments one root's tree may hold; 0 means no cap at this
    level.  The cap counts assignments only: real spend stays with
    the cost ledger and its monthly budget gate, which is the second
    of the two levels and the one that refuses on money.

    ``execute`` is the second step's switch: a squad formed with a
    store, an agent factory and this on also runs its dispatches, one
    fresh agent per assignment, under the role presets
    (``nanomuse.team.presets``).  It defaults off, and nothing in the
    server forms an executing squad yet, so the setting alone changes
    nothing until a caller wires one up with
    ``nanomuse.team.runner.build_factory``.  ``cheap_model`` names
    the model the cheap tier (research, verify) runs on; empty means
    the ``[llm]`` slot as configured, the decider's rule for its
    cheap slot.  ``stall_after_errors`` is how many identical errors
    in a row, with no successful tool call yet, mark a subtask as
    stalled; ``max_tool_calls`` caps a subtask's tool calls (0 means
    no cap of the watch's own; the agent's own step limit still
    applies).
    """

    max_depth: int = Field(default=2, ge=0)
    max_per_root: int = Field(default=0, ge=0)
    execute: bool = False
    cheap_model: str = ""
    stall_after_errors: int = Field(default=3, ge=1)
    max_tool_calls: int = Field(default=0, ge=0)


class ToolBridgeSettings(BaseModel):
    """The tool bridge (experimental): fewer tools per call, the rest by name.

    Off by default, and off means the model's tool list is exactly
    what it was: every tool, in full.  With it on, the list the model
    is given each call keeps a small direct core (the conversation
    controls and the everyday workspace, command and web tools) plus
    two meta tools, ``find_tools`` and ``use_tool``; the remaining
    tools are reached through them.  A call made through ``use_tool``
    goes through the same Sentinel guard as a direct call, so
    approvals, grants and the audit record work exactly as before.
    Sending tools (mail, notifications, a task handed to another
    device) and anything named like the approval machinery itself
    never travel the bridge: they stay direct, always.  The point is
    room in the context window for small or cheap models, not money:
    a bridged call costs the same as a direct one, plus one short
    listing of a schema when the model looks a tool up first.

    ``enabled`` is the only switch, and it is set by hand: there is
    no mode that turns the bridge on by itself.
    """

    enabled: bool = False


class Settings(BaseModel):
    data_dir: Path = DEFAULT_DATA_DIR
    log_level: str = "INFO"
    llm: LLMSettings = Field(default_factory=LLMSettings)
    agent: AgentSettings = Field(default_factory=AgentSettings)
    sentinel: SentinelSettings = Field(default_factory=SentinelSettings)
    memory: MemorySettings = Field(default_factory=MemorySettings)
    connectors: ConnectorSettings = Field(default_factory=ConnectorSettings)
    triggers: TriggerSettings = Field(default_factory=TriggerSettings)
    skills: SkillsSettings = Field(default_factory=SkillsSettings)
    sandbox: SandboxSettings = Field(default_factory=SandboxSettings)
    browser: BrowserSettings = Field(default_factory=BrowserSettings)
    gui: GUISettings = Field(default_factory=GUISettings)
    image: MediaSettings = Field(default_factory=MediaSettings)
    video: MediaSettings = Field(default_factory=MediaSettings)
    hands: HandsSettings = Field(default_factory=HandsSettings)
    cloud: CloudSettings = Field(default_factory=CloudSettings)
    sync: SyncSettings = Field(default_factory=SyncSettings)
    hub: HubSettings = Field(default_factory=HubSettings)
    peers: PeersSettings = Field(default_factory=PeersSettings)
    mcp: MCPSettings = Field(default_factory=MCPSettings)
    server: ServerSettings = Field(default_factory=ServerSettings)
    cost: CostSettings = Field(default_factory=CostSettings)
    decider: DeciderSettings = Field(default_factory=DeciderSettings)
    squad: SquadSettings = Field(default_factory=SquadSettings)
    tool_bridge: ToolBridgeSettings = Field(default_factory=ToolBridgeSettings)
    # Where the settings came from (informational).
    source: str | None = None
    # Calendar feeds explicitly present in the TOML file before app-settings.json was
    # layered on top. Kept so a same-name app feed can be removed without losing the
    # shadowed TOML entry from the running server.
    _toml_calendar_feeds: list[CalendarFeedSettings] | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def _default_workspace(self) -> Settings:
        """No ``agent.workspace`` configured: ``./workspace`` when the current directory has one
        (the terminal user's convention), otherwise ``<data_dir>/workspace``."""
        if "workspace" not in self.agent.model_fields_set and not Path("./workspace").is_dir():
            self.agent.workspace = self.data_dir.expanduser() / "workspace"
        return self

    @property
    def audit_file(self) -> Path:
        return self.sentinel.audit_file or (self.data_dir / "audit.jsonl")

    @property
    def memory_db(self) -> Path:
        return self.data_dir / "memory.db"

    @property
    def goals_db(self) -> Path:
        return self.data_dir / "goals.db"

    @property
    def goal_shadow_db(self) -> Path:
        return self.data_dir / "goal-shadow.db"

    @property
    def cost_ledger_file(self) -> Path:
        return self.data_dir / "cost_ledger.jsonl"

    @property
    def decider_log_file(self) -> Path:
        return self.data_dir / "decider-log.jsonl"

    @property
    def squad_db(self) -> Path:
        return self.data_dir / "squad.db"

    @property
    def reminders_db(self) -> Path:
        return self.data_dir / "reminders.db"

    @property
    def triggers_db(self) -> Path:
        return self.data_dir / "triggers.db"

    @property
    def calendar_cache(self) -> Path:
        return self.data_dir / "calendar-cache.json"

    @property
    def contacts_file(self) -> Path:
        """The agent's own address book (the only contacts source it writes to)."""
        return self.data_dir / "contacts.vcf"

    @property
    def contacts_cache(self) -> Path:
        return self.data_dir / "contacts-cache.json"

    @property
    def contacts_dir(self) -> Path:
        """Where ``.vcf`` files uploaded in the app are kept."""
        return self.data_dir / "contacts"

    @property
    def skills_dir(self) -> Path:
        """Your own skills, one folder each."""
        return (self.skills.dir or (self.data_dir / "skills")).expanduser()

    @property
    def vault_file(self) -> Path:
        return self.data_dir / "vault.enc"

    @property
    def vault_key_file(self) -> Path:
        return self.data_dir / "vault.key"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.agent.workspace.mkdir(parents=True, exist_ok=True)


# ----------------------------------------------------------------------------- loading
def _expand_env(value: Any) -> Any:
    if isinstance(value, str):

        def repl(m: re.Match[str]) -> str:
            var, default = m.group(1), m.group(2)
            return os.environ.get(var, default if default is not None else "")

        return _ENV_PATTERN.sub(repl, value)
    if isinstance(value, dict):
        return {k: _expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env(v) for v in value]
    return value


def find_config_file(explicit: str | Path | None = None) -> Path | None:
    candidates: list[Path] = []
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"config file not found: {explicit}")
        return path
    if env_path := os.environ.get("NANOMUSE_CONFIG"):
        candidates.append(Path(env_path).expanduser())
    candidates.append(Path("config/config.toml"))
    candidates.append(DEFAULT_DATA_DIR / "config.toml")
    for path in candidates:
        if path.is_file():
            return path
    return None


_EXPLICIT_KEY_HOSTS = {"api.aiapi.network", "api.quicksilverpro.io", "aigrow.gg"}


def _provider_host(base_url: str | None) -> str:
    return (urlparse(base_url or "").hostname or "").lower().rstrip(".")


def _key_boundary(before: str, after: str) -> bool:
    return before != after and (before in _EXPLICIT_KEY_HOSTS or after in _EXPLICIT_KEY_HOSTS)


def _slot_host(provider: str, base_url: str | None) -> str:
    provider = provider.strip()
    if provider in PROTOCOLS:
        return _provider_host(base_url or LLMSettings.model_fields["base_url"].default)
    return _provider_host(resolve_provider(provider, base_url)[1])


def _provider_key_vars(host: str) -> tuple[str, ...]:
    """The environment variables that may stand in for a missing ``llm.api_key``.

    DeepSeek and generic OpenAI-compatible endpoints use different variables.
    The gateways that require an explicit key use neither.
    """
    if host == "deepseek.com" or host.endswith(".deepseek.com"):
        return ("DEEPSEEK_API_KEY",)
    if host in _EXPLICIT_KEY_HOSTS:
        return ()
    return ("OPENAI_API_KEY",)


def _apply_env_overrides(raw: dict[str, Any]) -> None:
    llm = raw.setdefault("llm", {})
    previous = str(llm.get("provider") or LLMSettings.model_fields["provider"].default)
    before = _slot_host(previous, llm.get("base_url"))
    mapping = {
        "NANOMUSE_LLM_PROVIDER": "provider",
        "NANOMUSE_LLM_MODEL": "model",
        "NANOMUSE_LLM_BASE_URL": "base_url",
        "NANOMUSE_LLM_API_KEY": "api_key",
        "NANOMUSE_LLM_TOOL_MODE": "tool_mode",
        "NANOMUSE_LLM_VISION": "vision",
        # the avatar studio's models on the chat model's host (docs/avatar.md); a hosted
        # runtime is told them this way, the showcase gateway for one
        "NANOMUSE_LLM_IMAGE_MODEL": "image_model",
        "NANOMUSE_LLM_VIDEO_MODEL": "video_model",
        "NANOMUSE_LLM_VIDEO_BASE_URL": "video_base_url",
    }
    for env, key in mapping.items():
        if (val := os.environ.get(env)) not in (None, ""):
            llm[key] = val
    provider = str(llm.get("provider") or LLMSettings.model_fields["provider"].default)
    if (
        provider != previous
        and not os.environ.get("NANOMUSE_LLM_BASE_URL")
        and _key_boundary(before, _slot_host(provider, None))
    ):
        llm.pop("base_url", None)
    host = _slot_host(provider, llm.get("base_url"))
    if _key_boundary(before, host) and not os.environ.get("NANOMUSE_LLM_API_KEY"):
        llm.pop("api_key", None)
    if not llm.get("api_key"):
        for env in _provider_key_vars(host):
            if val := os.environ.get(env):
                llm["api_key"] = val
                break
    if val := os.environ.get("NANOMUSE_DATA_DIR"):
        raw["data_dir"] = val
    if val := os.environ.get("NANOMUSE_WORKSPACE"):
        raw.setdefault("agent", {})["workspace"] = val
    if val := os.environ.get("NANOMUSE_SENTINEL_MODE"):
        raw.setdefault("sentinel", {})["mode"] = val
    if val := os.environ.get("NANOMUSE_LOG_LEVEL"):
        raw["log_level"] = val
    for env, key in (
        ("NANOMUSE_SEARCH_PROVIDER", "provider"),
        ("NANOMUSE_SEARCH_API_KEY", "api_key"),
        ("NANOMUSE_SEARCH_BASE_URL", "base_url"),
    ):
        if val := os.environ.get(env):
            search = raw.setdefault("connectors", {}).setdefault("search", {})
            if key == "provider" and val != search.get("provider", "duckduckgo"):
                search.pop("api_key", None)
            search[key] = val
    server = raw.setdefault("server", {})
    if val := os.environ.get("NANOMUSE_SERVER_HOST"):
        server["host"] = val
    if val := os.environ.get("NANOMUSE_SERVER_PORT"):
        if val.strip().isdigit():
            server["port"] = int(val)
        else:
            logger.warning("NANOMUSE_SERVER_PORT={!r} is not a port number; ignored", val)
    if val := os.environ.get("NANOMUSE_SERVER_TOKEN"):
        server["token"] = val
    # turns the browser tool on (the browser Docker image sets it); it never turns it off, so a
    # mounted config.toml keeps the last word otherwise
    if os.environ.get("NANOMUSE_BROWSER_ENABLED", "").strip().lower() in ("1", "true", "yes", "on"):
        raw.setdefault("browser", {})["enabled"] = True
    # on the phone the app's WebView is always there: the browser is on unless turned off
    if os.environ.get("NANOMUSE_DEVICE", "").strip().lower() == "android":
        raw.setdefault("browser", {}).setdefault("enabled", True)
    if val := os.environ.get("NANOMUSE_BROWSER_BACKEND"):
        raw.setdefault("browser", {})["backend"] = val
    # a hosted runtime (nanoMuse Web) is told where its relay is and what to call itself
    if val := os.environ.get("NANOMUSE_CLOUD_BASE_URL"):
        raw.setdefault("cloud", {})["base_url"] = val.rstrip("/")
    if val := os.environ.get("NANOMUSE_CLOUD_REQUIRED"):
        raw.setdefault("cloud", {})["required"] = val.strip().lower() in ("1", "true", "yes", "on")
    if val := os.environ.get("NANOMUSE_CLOUD_SYNC"):
        raw.setdefault("cloud", {})["sync"] = val.strip().lower() in ("1", "true", "yes", "on")
    if val := os.environ.get("NANOMUSE_HUB_NAME"):
        raw.setdefault("hub", {})["name"] = val[:60]
    gui = raw.setdefault("gui", {})
    if os.environ.get("NANOMUSE_GUI_ENABLED", "").strip().lower() in ("1", "true", "yes", "on"):
        gui["enabled"] = True
    for env, key in (
        ("NANOMUSE_GUI_PROVIDER", "provider"),
        ("NANOMUSE_GUI_MODEL", "model"),
        ("NANOMUSE_GUI_BASE_URL", "base_url"),
        ("NANOMUSE_GUI_API_KEY", "api_key"),
    ):
        if (val := os.environ.get(env)) not in (None, ""):
            gui[key] = val
    # the picture and clip slots (docs/configuration.md)
    for slot in ("image", "video"):
        for key in ("provider", "model", "base_url", "api_key"):
            if (val := os.environ.get(f"NANOMUSE_{slot.upper()}_{key.upper()}")) not in (None, ""):
                raw.setdefault(slot, {})[key] = val


APP_SETTINGS_FILE = "app-settings.json"


def load_app_settings(data_dir: Path) -> dict[str, Any]:
    """Settings changed from the app (model, connectors, MCP servers, onboarding state).

    They live in ``<data_dir>/app-settings.json`` and are layered over ``config.toml`` so a
    phone-only setup works without ever editing a file. Secrets are not in here: the app
    stores them in the vault and this file only holds ``{{vault:NAME}}`` references.
    """
    path = data_dir / APP_SETTINGS_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        # a file that cannot be read is not silently a first start: say so in the log, the
        # defaults apply until the next save rewrites it
        logger.warning("{} could not be read ({}); the app's settings are ignored", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def save_app_settings(data_dir: Path, data: dict[str, Any]) -> None:
    """Write the file whole or not at all: a temporary file next to it, mode 0600 before any
    content is in it, then renamed over the old one, so a crash mid-write cannot leave a
    truncated file that the next start reads as a first start."""
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / APP_SETTINGS_FILE
    tmp = path.with_suffix(".tmp")
    tmp.touch(mode=0o600, exist_ok=True)
    tmp.write_text(json.dumps({"version": 1, **data}, ensure_ascii=False, indent=1), "utf-8")
    try:
        keep_private(tmp)
    except OSError:  # pragma: no cover
        pass
    tmp.replace(path)


def apply_app_settings(settings: Settings, data: dict[str, Any]) -> None:
    """Layer app-managed settings over ``settings`` in place."""
    if (mode := data.get("sentinel_mode")) in SENTINEL_MODES:
        settings.sentinel.mode = mode
    if isinstance(review := data.get("sentinel_review"), dict):
        # Empty slot fields deliberately restore the active execution model. Validate the
        # whole slot so malformed persisted limits cannot create an unbounded observer.
        values = settings.sentinel.review.model_dump()
        values.update({k: v for k, v in review.items() if k in values and v is not None})
        try:
            settings.sentinel.review = ReviewSettings.model_validate(values)
        except ValueError:
            logger.warning("Invalid sentinel_review app settings ignored")
    if llm := data.get("llm"):
        previous = settings.llm.provider
        before = _provider_host(settings.llm.endpoint)
        for key in ("provider", "model", "base_url", "api_key", "tool_mode", "vision"):
            if key in llm and llm[key] not in (None, ""):
                if key == "provider":
                    try:
                        settings.llm.provider = check_provider(str(llm[key]))
                    except ValueError:
                        pass
                    continue
                if key == "tool_mode" and llm[key] not in ("auto", "native", "prompt"):
                    continue  # a value the app never writes; the config's stays
                if key == "vision" and llm[key] not in ("auto", "on", "off"):
                    continue
                setattr(settings.llm, key, llm[key])
        if (
            settings.llm.provider != previous
            and not llm.get("base_url")
            and _key_boundary(before, _slot_host(settings.llm.provider, None))
        ):
            settings.llm.base_url = (
                LLMSettings.model_fields["base_url"].default
                if settings.llm.provider in PROTOCOLS
                else None
            )
        if settings.llm.provider == CHATGPT_PROVIDER:
            # the sign-in has no endpoint of its own; an empty model there means Codex's default
            if not llm.get("base_url"):
                settings.llm.base_url = None
            if "model" in llm and not llm.get("model"):
                from nanomuse.llm.chatgpt import DEFAULT_MODEL

                settings.llm.model = DEFAULT_MODEL
        for key in ("image_model", "video_model", "proxy"):
            # "" is meaningful here: back to the automatic choice (the models), no proxy
            if key in llm and llm[key] is not None:
                setattr(settings.llm, key, str(llm[key]).strip())
        if settings.llm.base_url:
            settings.llm.base_url = settings.llm.base_url.rstrip("/")
        if _key_boundary(before, _provider_host(settings.llm.endpoint)) and not llm.get("api_key"):
            settings.llm.api_key = ""
    if emb := data.get("embeddings"):
        m = settings.memory
        if emb.get("mode") in ("auto", "on", "off"):
            m.embeddings = emb["mode"]
        for key in ("model", "base_url", "api_key"):
            # "" is meaningful here: back to the default (the model's endpoint and key)
            if key in emb and emb[key] is not None:
                setattr(m, f"embedding_{key}", str(emb[key]).strip().rstrip("/"))
    if search := data.get("search"):
        web = settings.connectors.search
        if search.get("provider") in (
            "duckduckgo",
            "brave",
            "tavily",
            "serply",
            "you",
            "parallel",
            "keenable",
            "specstream",
            "aimlapi",
            "searchapi",
            "webrouter",
            "searxng",
        ):
            if web.provider != search["provider"]:
                web.api_key = ""
            web.provider = search["provider"]
        for key in ("api_key", "base_url"):
            if key in search and search[key] is not None:
                setattr(web, key, str(search[key]).strip().rstrip("/"))
    if email := data.get("email"):
        for key in ("enabled", "imap_host", "imap_port", "smtp_host", "smtp_port", "smtp_starttls"):
            if key in email and email[key] is not None:
                setattr(settings.connectors.email, key, email[key])
        if isinstance(email.get("accounts"), list):
            by_name: dict[str, EmailAccountSettings] = {}
            for raw_account in email["accounts"]:
                try:
                    account = EmailAccountSettings.model_validate(raw_account)
                except ValueError:
                    continue
                # the same name twice in the app settings: the later entry wins
                by_name[account.name] = account
            accounts = list(by_name.values())
            # accounts set in the app come after the ones in config.toml; same name → app wins
            names = {a.name for a in accounts}
            merged = [
                a for a in settings.connectors.email.accounts if a.name not in names
            ] + accounts
            # two different names can still land on the same vault entries (see
            # _email_vault_key); the later one would silently share the earlier one's
            # credentials, so it is dropped and the clash is logged instead
            seen: dict[str, str] = {}
            kept: list[EmailAccountSettings] = []
            for account in merged:
                stem = _email_vault_key(account.name)
                if stem in seen:
                    logger.warning(
                        "connectors.email.accounts entry {!r} is ignored: it would read "
                        "the same vault entries as {!r} (EMAIL_{}_ADDRESS and "
                        "EMAIL_{}_PASSWORD)",
                        account.name,
                        seen[stem],
                        stem,
                        stem,
                    )
                    continue
                seen[stem] = account.name
                kept.append(account)
            settings.connectors.email.accounts = kept
        default = email.get("default_account")
        if default is not None and (
            not default or default in settings.connectors.email.account_names()
        ):
            settings.connectors.email.default_account = str(default)
    if calendar := data.get("calendar"):
        cal = settings.connectors.calendar
        if "enabled" in calendar and calendar["enabled"] is not None:
            cal.enabled = bool(calendar["enabled"])
        for key in ("refresh_minutes", "day_start", "day_end"):
            if calendar.get(key) not in (None, ""):
                setattr(cal, key, calendar[key])
        if isinstance(calendar.get("feeds"), list):
            feeds = []
            for raw_feed in calendar["feeds"]:
                try:
                    feeds.append(CalendarFeedSettings.model_validate(raw_feed))
                except ValueError:
                    continue
            # feeds added in the app come after the ones in config.toml; same name → app wins
            names = {f.name for f in feeds}
            cal.feeds = [f for f in cal.feeds if f.name not in names] + feeds
    if contacts := data.get("contacts"):
        book = settings.connectors.contacts
        if "enabled" in contacts and contacts["enabled"] is not None:
            book.enabled = bool(contacts["enabled"])
        if isinstance(contacts.get("sources"), list):
            sources = []
            for raw_source in contacts["sources"]:
                try:
                    sources.append(ContactSourceSettings.model_validate(raw_source))
                except ValueError:
                    continue
            names = {c.name for c in sources}
            book.sources = [c for c in book.sources if c.name not in names] + sources
    if skills := data.get("skills"):
        if isinstance(skills.get("disabled"), list):
            off = {str(n) for n in skills["disabled"]}
            settings.skills.disabled = sorted(set(settings.skills.disabled) | off)
    if browser := data.get("browser"):
        if "enabled" in browser:
            settings.browser.enabled = bool(browser["enabled"])
    if gui := data.get("gui"):
        if "enabled" in gui:
            settings.gui.enabled = bool(gui["enabled"])
        if gui.get("provider"):
            try:
                settings.gui.provider = check_provider(str(gui["provider"]))
            except ValueError:
                pass
        for key in ("model", "base_url", "api_key"):
            # "" is meaningful: back to the main model's endpoint and key
            if key in gui and gui[key] is not None:
                value = str(gui[key]).strip().rstrip("/")
                setattr(settings.gui, key, value if value or key != "base_url" else None)
    for slot in ("image", "video"):
        if media := data.get(slot):
            target: MediaSettings = getattr(settings, slot)
            for key in ("provider", "model", "base_url", "api_key"):
                # "" is meaningful: back to the chat model's host
                if key in media and media[key] is not None:
                    value = str(media[key]).strip().rstrip("/")
                    if key == "provider" and value:
                        try:
                            value = check_provider(value)
                        except ValueError:
                            continue
                    setattr(target, key, value if value or key != "base_url" else None)
    if hands := data.get("hands"):
        if "enabled" in hands:
            settings.hands.enabled = bool(hands["enabled"])
        if hands.get("backend") in ("auto", "desktop", "pyautogui", "xdotool"):
            settings.hands.backend = hands["backend"]
        if hands.get("coords") in ("pixels", "norm1000"):
            settings.hands.coords = hands["coords"]
        if hands.get("mode") in ("auto", "screen", "window"):
            settings.hands.mode = hands["mode"]
    if cloud := data.get("cloud"):
        if cloud.get("base_url"):
            settings.cloud.base_url = str(cloud["base_url"]).strip().rstrip("/")
        if "required" in cloud and cloud["required"] is not None:
            settings.cloud.required = bool(cloud["required"])
        if "models" in cloud and cloud["models"] is not None:
            settings.cloud.models = bool(cloud["models"])
    if hub := data.get("hub"):
        for key in ("enabled", "remote_control"):
            if key in hub and hub[key] is not None:
                setattr(settings.hub, key, bool(hub[key]))
        for key in ("name", "device_id"):
            if hub.get(key):
                setattr(settings.hub, key, str(hub[key]).strip()[:60])
    for raw_server in (data.get("mcp") or {}).get("servers") or []:
        try:
            server = MCPServerSettings.model_validate(raw_server)
        except ValueError:
            continue
        settings.mcp.servers = [s for s in settings.mcp.servers if s.name != server.name]
        settings.mcp.servers.append(server)


# top-level tables of config.toml that are not settings fields: ``nanomuse.channels.store``
# reads ``[channels.<name>]`` itself (docs/channels.md)
_TABLES_READ_ELSEWHERE = frozenset({"channels"})


def _field_models(annotation: Any) -> tuple[type[BaseModel] | None, str]:
    """The settings model a field's values are validated as, and how it holds them: ``"one"``,
    ``"list"`` (``list[Model]``) or ``"dict"`` (``dict[str, Model]``). ``None`` for a scalar, a
    free-form ``dict`` or a list of scalars."""
    origin = get_origin(annotation)
    if origin is Union or origin is UnionType:
        for arg in get_args(annotation):
            if arg is not type(None):
                found = _field_models(arg)
                if found[0] is not None:
                    return found
        return None, "one"
    if origin is list:
        (item,) = get_args(annotation) or (Any,)
        return _field_models(item)[0], "list"
    if origin is dict:
        args = get_args(annotation)
        return (_field_models(args[1])[0] if len(args) == 2 else None), "dict"
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation, "one"
    return None, "one"


def unknown_keys(
    raw: Mapping[str, Any], model: type[BaseModel] = Settings, prefix: str = ""
) -> list[str]:
    """Dotted paths of the keys in ``raw`` that no settings model has a field for.

    Pydantic drops unknown keys without a word, so a misspelt ``[llm] modle`` or a key from
    another version is read as "not set" and the default applies. Free-form tables
    (``llm.extra_headers``, an MCP server's ``env`` and ``headers``) take any key, and so do the top-level
    tables other modules read from the same file (``[channels.<name>]``).
    """
    fields = model.model_fields
    by_alias = {f.alias: name for name, f in fields.items() if isinstance(f.alias, str)}
    out: list[str] = []
    for key, value in raw.items():
        if not prefix and key in _TABLES_READ_ELSEWHERE:
            continue
        path = f"{prefix}{key}"
        name = key if key in fields else by_alias.get(key)
        if name is None:
            out.append(path)
            continue
        sub_model, shape = _field_models(fields[name].annotation)
        if sub_model is None:
            continue
        if shape == "list" and isinstance(value, list):
            for i, item in enumerate(value):
                if isinstance(item, Mapping):
                    out.extend(unknown_keys(item, sub_model, f"{path}[{i}]."))
        elif shape == "dict" and isinstance(value, Mapping):
            for sub_key, item in value.items():
                if isinstance(item, Mapping):
                    out.extend(unknown_keys(item, sub_model, f"{path}.{sub_key}."))
        elif shape == "one" and isinstance(value, Mapping):
            out.extend(unknown_keys(value, sub_model, f"{path}."))
    return out


#: the byte-order marks a text editor or a Windows shell may put in front of a config file,
#: and the encoding each one names
_BYTE_ORDER_MARKS = (
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)


def read_toml(path: Path) -> dict[str, Any]:
    """A TOML file's tables, whichever program wrote it.

    TOML reads neither of the two ways Windows writes a text file: Notepad offers *UTF-8 with
    a BOM*, and PowerShell's ``>`` and ``Out-File`` write UTF-16LE. A ``config.toml`` saved
    either way was "not valid TOML" at its first byte (and the UTF-16 one raised a bare
    ``UnicodeDecodeError`` out of the console). The mark names the encoding; a file without
    one is read exactly as before.
    """
    data = path.read_bytes()
    for bom, encoding in _BYTE_ORDER_MARKS:
        if data.startswith(bom):
            return tomllib.loads(data[len(bom) :].decode(encoding))
    return tomllib.loads(data.decode("utf-8"))


def load_settings(path: str | Path | None = None) -> Settings:
    """Load settings from TOML (if found) + environment + what was changed in the app."""
    config_file = find_config_file(path)
    raw: dict[str, Any] = {}
    if config_file is not None:
        raw = read_toml(config_file)
        for key in unknown_keys(raw):
            logger.warning("{}: unknown key {} is ignored (a typo?)", config_file, key)
    raw = _expand_env(raw)
    _apply_env_overrides(raw)
    settings = Settings.model_validate(raw)
    settings.source = str(config_file) if config_file else "defaults+env"
    settings.data_dir = settings.data_dir.expanduser()
    settings.agent.workspace = settings.agent.workspace.expanduser()
    settings.agent.extra_roots = [p.expanduser() for p in settings.agent.extra_roots]
    settings.sandbox.share = [p.expanduser() for p in settings.sandbox.share]
    settings.sandbox.share_read_only = [p.expanduser() for p in settings.sandbox.share_read_only]
    settings._toml_calendar_feeds = list(settings.connectors.calendar.feeds)
    apply_app_settings(settings, load_app_settings(settings.data_dir))
    return settings


__all__ = [
    "APP_SETTINGS_FILE",
    "AgentSettings",
    "BrowserSettings",
    "CalendarFeedSettings",
    "CalendarSettings",
    "CloudSettings",
    "ContactSourceSettings",
    "ContactsSettings",
    "ConnectorSettings",
    "DEFAULT_DATA_DIR",
    "EmailAccountSettings",
    "EmailSettings",
    "HandsSettings",
    "HubSettings",
    "LLMSettings",
    "MCPServerSettings",
    "MCPSettings",
    "MemorySettings",
    "PeersSettings",
    "ReviewSettings",
    "SandboxSettings",
    "SentinelRule",
    "SentinelSettings",
    "ServerSettings",
    "Settings",
    "SkillsSettings",
    "TriggerSettings",
    "apply_app_settings",
    "find_config_file",
    "load_app_settings",
    "load_settings",
    "read_toml",
    "save_app_settings",
    "unknown_keys",
]
