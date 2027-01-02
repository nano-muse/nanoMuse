# Sentinel

Meta describes Muse's safety model as a separate *Sentinel* agent that sits between the model and its tools, approves sensitive actions, keeps credentials out of the model's reach and records what happened. nanoMuse implements the same split. The agent never executes a tool itself; it hands the call to `Sentinel.guard()`:

```
agent ──► Sentinel.guard() ──► policy ──► approval (if needed) ──► vault.resolve ──► execute
agent ◄── redact(result)   ◄── taint bookkeeping ◄─────────────────────────────────────┘
```

Code: `nanomuse/sentinel/gate.py` (the gate), `policy.py` (decisions), `audit.py` (log). The vault is `nanomuse/vault/`.

## Risk levels

Every tool declares a static `risk`:

| Level | Meaning | Examples |
|---|---|---|
| `safe` | reversible, local | `files` (inside the workspace), `goals`, `reminders` and `triggers` (list, get, the step-by-step bookkeeping of a goal's plan), `contacts` (search, get, list), `skills` (list, use), `phone_screen`, `computer_screen` |
| `moderate` | reaches outside or changes state | `web_fetch`, `web_search` (the query goes to the search service), `python_execute`, `read_emails`, `browser`, `remember` and `forget` (what is remembered shapes every later turn), `contacts` (add, remove), `phone_act`, `goals`, `reminders` and `triggers` (create: standing work the model takes up later on its own, so `strict` mode asks before it is set up; cancel, and a goal's `set_status` and `update`: the standing work changes or stops) |
| `sensitive` | hard to undo or externally visible | `shell`, `send_email`, `skills` (save, remove; a skill is standing instructions the model will follow later, so writing one always asks), `peers` (note: words for another person's agent, asked about every time; [Peers](peers.md)) |

A tool can raise the level for a particular call in `assess()`: `shell` attaches a warning on patterns such as `rm -rf`, `sudo`, `curl | sh`; `python_execute` is `moderate` for plain computation and files in the workspace (inside a working sandbox; without one, on macOS, Windows or a Linux box without bubblewrap, every script is `sensitive`, since the static check is then the only wall) and `sensitive` with the reason on the card when the code reaches the network, starts other programs, reads environment variables, deletes files or touches paths outside the workspace; `web_fetch` refuses private and loopback addresses outright, on every redirect hop; `phone_act` is `sensitive` with a warning when the `label` of a tap (the operator's words for what is under the finger) contains 确认支付, 转账, 提交订单, 发送, 删除 or another of `[gui] sensitive_words`, or when a step types and submits at once; a tap with no label carries a warning of its own ([gui.md](gui.md)). Tools also declare `reads_private_data` (taints the conversation) and `egress` with an optional `egress_target` (the host a call sends data to; unknown for `shell` and `python_execute`; the app's id for the phone), used by taint tracking.

Subprocesses started by `shell` and `python_execute` get a scrubbed environment: variables whose names look like credentials (`*KEY*`, `*TOKEN*`, `*SECRET*`, `*PASSW*`, `*CREDENTIAL*`, `*AUTH*`, `*COOKIE*`, `*SESSION*`), everything under `NANOMUSE_`, `AWS_`, `AZURE_`, `GOOGLE_`, `GH_`, `GITHUB_`, `NPM_`, plus `SSH_AUTH_SOCK`, are removed before the child starts, so code the model wrote cannot read the model's own API key or the vault key out of `os.environ`. Neither tool takes `{{vault:NAME}}` placeholders: a command that carries one is refused with the reason instead of running with the literal text; the vault's values reach only the connectors configured with them. The coding CLIs (`coding_tool`: Codex, Claude Code, Cursor) get the same scrubbed environment plus their own account variables (`OPENAI_*`/`CODEX_*`, `ANTHROPIC_*`/`CLAUDE_*` with the cloud credentials when `CLAUDE_CODE_USE_BEDROCK`/`_VERTEX` says so, `CURSOR_*`), nothing else of the runtime's.

The recursive deletion warning recognizes combined flags such as `rm -rf` and separate flags such as `rm -r -f` or `rm --recursive --force`. A flag in a later command, a different long option or a filename after `--` does not complete that combination. Before checking dangerous patterns, the scan joins backslash-newline continuations, including those splitting a command name or an option. The command shown for approval and sent to the shell stays unchanged. These checks identify common command patterns, not every possible shell program; quoted literal text can also trigger a warning.
Directory removal through `Path(...).rmdir()` carries the same deletion warning as `Path(...).unlink()` and `os.rmdir()`. Inside a working sandbox, this raises the Python call to `sensitive`; a standing grant does not bypass the warning. The Python scan also checks comma-separated and `from` imports, deletion through a variable such as `path.unlink()`, and workspace-prefixed absolute paths containing `..`. It recognizes common syntax; static checks do not replace the operating-system sandbox.

## The sandbox

Meta Muse gives each user's agent a VM of its own. nanoMuse runs on your machine, so it does the next best thing on Linux: every `shell` and `python_execute` call runs in its own namespace, made with [bubblewrap](https://github.com/containers/bubblewrap) (the tool behind Flatpak; unprivileged, `apt install bubblewrap` / `dnf install bubblewrap`). Inside the box:

- the workspace (and `agent.extra_roots`) are the only writable places: `/usr`, `/etc`, `/opt`, `/var` are read-only, `/tmp` is private to the call, `/proc` and `/dev` are fresh;
- your home directory does not exist, and with it the vault, the data directory, ssh keys, cloud credentials and browser profiles. The only exceptions are the directory the running Python lives in (a venv or a `uv`-managed interpreter is often under home), read-only, so `python_execute` runs with the same interpreter and packages as nanoMuse, even when you start it with `../venv/bin/python`; the skill folders (built-in and yours), read-only, so a skill's scripts and reference files can be run and read from inside; and what you share on purpose: `[sandbox] share_read_only` for programs (`~/.nvm` with node and the Feishu CLI in it), `share` for the state a tool must also write (its login, `~/.lark-cli` and `~/.local/share/lark-cli`). Shared directories under your home are also visible at the same place under the box's own home, so a tool that looks in `$HOME` finds them; the rest of home stays out. A data directory that sits inside the workspace is masked;
- there is **no network** unless the call was assessed as needing it: a `shell` command that runs a network program (`curl`, `wget`, `pip`, `git`, `ssh`, `npm`, `docker` …) or contains a URL or hostname, or says `network=true`; a `python_execute` script that imports a network module (`requests`, `httpx`, `socket`, `urllib` …) or starts other programs. Everything else runs with only the loopback interface. A command that fails for want of the network gets a note in its result saying so, and the model can run it again with `network=true`, which is then an egress call and goes through the same review as any other;
- the process tree, IPC, UTS and cgroup namespaces are separate; `HOME` and `TMPDIR` point into the private `/tmp`; `NANOMUSE_SANDBOX=bwrap` is set so a script can tell.

This changes what *egress* means for `shell` and `python_execute`: without a sandbox, or when the sandbox cannot isolate the network, every call is treated as one that may reach the network. After private data has been read, it asks even in `auto` mode or with `always_allow_tools`, and unknown-destination code cannot receive a lasting grant. With working network isolation, only calls that are given network access count as egress. A boxed `ls` after reading mail cannot send anything anywhere, so it does not ask on that ground; it is still `sensitive` and still asks in `ask` mode, as every shell command does.

`[sandbox] mode` is `auto` (the default: use bubblewrap when it is installed and can create a namespace here), `bwrap` (insist: `nanomuse doctor` fails and the log says why when it cannot) or `off`. Where it does not work, on macOS, Windows and most Docker containers (the default seccomp profile blocks unprivileged user namespaces, which is fine: the container is the box), commands run as before, with the scrubbed environment and the workspace as working directory, and *Settings → Safety* says so. `nanomuse doctor` prints the sandbox line; the settings API has it under `sandbox`.

**Ubuntu 24.04 and its derivatives** restrict unprivileged user namespaces with AppArmor: `kernel.apparmor_restrict_unprivileged_userns=1` leaves a namespace made by a program with no AppArmor profile of its own without capabilities. Depending on the machine, bubblewrap then fails outright (`bwrap: setting up uid map: Permission denied`) or makes the box but cannot set up its network namespace (`bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted`). In the second case nanoMuse keeps the box for the file system and gives up on the network: the status line says *the network is not blocked*, and `shell` and `python_execute` calls are judged as they are without network isolation: every one may reach out. In both cases the fix is the stock profile for `/usr/bin/bwrap`, which Ubuntu 25.04 ships in `apparmor` and 24.04 has in `apparmor-profiles` (it was pulled from the default set after a Flatpak regression):

```bash
sudo apt install apparmor-profiles
sudo install -m 0644 /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/
sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
```

`nanomuse doctor` says when this is the situation. Turning the restriction off (`sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`) also works but weakens the whole machine, not just the box.

## Decision order

For each call, the first of steps 1 to 4 that matches sets the decision; steps 5 and 6 then run on every decision and can only turn it into an ask (one that a mode which skips questions does not wave through):

1. **`deny_tools`** → deny.
2. **`[[sentinel.rules]]`**: `tool` (glob, `*` for any) plus `match`, a map of argument name → glob pattern matched against `str(value)`. The first rule that matches wins and yields its `action`.
3. **`always_allow_tools` / `always_ask_tools`**.
4. **Risk × mode**, when none of the above matched:

| mode | `safe` | `moderate` | `sensitive` |
|---|---|---|---|
| `ask` (default) | allow | allow | ask |
| `strict` | allow | ask | ask |
| `auto` | allow | allow | allow |
| `unattended_local` | allow | allow | skip routine approval for a locally requested task |
| `unattended` (previous setting) | allow | allow | stop if a new approval is needed |

5. **Taint**: the conversation is tainted **and** the call has egress to a host not in `egress_allowlist` (or to an unknown destination) → ask, whatever steps 1–4 said (the mode, `always_allow_tools`, `always_ask_tools` or a rule). The approval card shows the destination when it is known.
6. **Warnings**: a call that carries a warning (`rm -rf`, `sudo`, `curl | sh`, code that reads the environment or deletes files) is never waved through by the mode or by `always_allow_tools`; it asks. Only an explicit `allow` rule can override this, and not for a note to [another person's agent](peers.md), which asks every time.

An identical sensitive call that already succeeded in this conversation carries a warning.
It asks even in `auto` mode, and a standing grant cannot cover it. An explicit `allow`
rule can still override the warning. The check lasts while the runtime holds the conversation.
Concurrent identical sensitive calls wait for the first execution to finish before this
check runs. Cancellation after execution starts leaves an unknown outcome, so a retry
also asks rather than assuming the action did not happen. A reported failure does not
count as a successful action; this is an approval safeguard, not an exactly-once guarantee.
Repeated-call fingerprints and cancelled outcomes are held in memory and reset when the
runtime restarts. Saved successful-result markers can rebuild the model's action note
after loading a conversation, but do not restore these approval fingerprints.

`auto` still honours `deny_tools`, deny rules, step 5 and step 6. The taint rule holds in every mode: once a conversation has read mail, a calendar, contacts or another private source, a call that would send data to a host outside `egress_allowlist` asks, and `auto` does not turn that question into an allow. It is what `nanomuse daemon`, `--auto` and the app's "Hands-off" setting use, and background goal passes too, which is why a dangerous command or a tainted send in an unattended run turns into a card in the Feed instead of just running. `nanomuse daemon` has nobody at the keyboard: a step that still asks there is declined with a note, and the model goes on with what it can.

### Unattended mode

In the web app, open **Settings → Safety · Sentinel** and choose **Unattended**.
A task you start here can use eligible tools for the first time and perform
ordinary input in a verified app window. Permission and question cards stay off.
The agent chooses routine details, continues authorized work and reports any
steps it skipped. A blocked action never gains permission from this setting.

Only a local chat can ask you to take over for a required sign-in or
verification code. Enter this information directly in the target window.
Background, scheduled and remote tasks cannot interrupt you, even for login.

If you enabled Unattended in an earlier build, select it again to enable
first-use actions. Switching modes closes pending approval cards.

## Bounded workspace write retries

The Python runtime retries a failed `files.write` at most twice (after short pauses of
200 ms and 500 ms) when its target is an ordinary file inside the workspace, or is still
absent. Every attempt passes through Sentinel and the current task budget. The tool
result and reply report the retry count and outcome. This does not add retries to the
phones' native agent loops.

Append operations, links in the target or its workspace parents, hardlinked files,
special files, outward actions and sensitive calls are excluded. The target and parent
directory identities and the target's file metadata must still match before a retry and
after any approval wait. If a failed attempt created a previously absent file or changed
an existing file, automatic retry stops. A denied call is never retried. These are filesystem
checks, not isolation from another process changing the workspace during a write.

## Approvals

When you decline an approval, you can add a short reason. The agent gets that
reason with the failed step. With memory enabled, the runtime saves it under
**Memory → Approval notes** and brings it back for a later matching request.
You can remove it from Memory. The note supplies context to a future decision.
Automatically skipped approvals create no notes.

When the decision is *ask*, the UI (console, or an approval card in the app) shows the tool, the summarised call, what you asked for that led to it (the *purpose*), the exact arguments, the risk level and the reasons. You can deny, or allow with a scope:

| Answer | Effect |
|---|---|
| Deny | the tool is not run; the model gets a "Sentinel blocked" result and is told not to retry the same call |
| Once | this call only; nothing is remembered |
| For this conversation | as long as the chat the call came from exists (every later turn of it is covered; deleting or clearing the chat ends it; nothing persists across a restart), the same middle scope the phone app has always had; for `shell` this covers the tool, not just the programs in the current command. A run outside any chat (`nanomuse run`, a scheduled job) stands in for a conversation of its own |
| Until restart | until the process exits |
| For 24 hours | persisted in `<data_dir>/approvals.json` with an expiry |
| Always | persisted until you revoke it |

An approval is a capability, not a mood. It is bound to a **grant key**: the tool plus what the call touches: `web_fetch:example.com`, `send_email:alice@example.com`, `shell:git`, `browser:booking.com`. Allowing `git` commands for the session says nothing about `curl`; a pipeline such as `git status | head` needs every program covered (approving it grants each program separately), and an email to two people needs both recipients. The one deliberate exception is *for this conversation* on `shell`: a job that needs `git` now will need `ls` and `wc` a moment later, so that answer covers the shell for the rest of the conversation, while destinations (recipients, hosts) stay bound even within it. Tools without a meaningful target (`python_execute`, an MCP tool) are granted as a whole, and the Sentinel only offers *once* and *for this conversation* for arbitrary code with network access. A call that carries a warning (`rm -rf`, `sudo`, `curl | sh`) is approved one at a time; standing permissions never cover it. A call the taint rule marked, because the conversation read private data and the call can send data to a destination outside the allowlist, is approved the same way: standing permissions do not cover it either.

Everything you granted is listed under the avatar in the app (Permissions), each with its own revoke button; `DELETE /api/approvals/grants/{key}` and `DELETE /api/approvals` do the same from the API, and `nanomuse chat`'s `/forget-approvals` clears them in the console.

Concurrent calls to the same tool in one conversation wait for the pending approval, then check policy and saved permissions again. Choosing a reusable scope avoids a second card for calls it covers; choosing *once* still asks for each call. Another conversation does not wait for that card, and approving the same tool there preserves both conversations' permissions. Warnings, different destinations and explicit denials still apply separately.

Recurring reminders and triggers attached to a saved chat reuse that chat's permissions. Each standalone run still has its own conversation scope. Replacing a persisted permission with an until-restart permission removes the old disk record too, so it cannot return after restarting.

The Python runtime records a fingerprint of the approval policy with each permission.
Changing the mode, tool lists, egress allowlist, rules or taint tracking pauses permissions
issued under the previous policy. Reordering lists has no effect, but rule order matters.
The fingerprint does not track model changes, tool implementations or the audit path.

After an upgrade, older permissions without a recorded policy start paused. Review them
in **Permissions** or `/permissions` and grant access again when prompted. Schedules,
reminders and triggers still run, but unattended steps that require approval may be
skipped. Restoring the previous policy reactivates unexpired permissions recorded under
that policy. Revoking a paused permission removes it permanently.

In the app an unanswered card times out after `server.approval_timeout` seconds (default one hour) and counts as deny. The agent keeps accepting new messages while a card is waiting. Cards that were still pending when the server stopped are marked expired on restart; the run behind them is gone.

## Optional model observations

The Python runtime can ask a model to observe tool permission decisions. Open
**Permissions → Model review (observe only)** in the web app, or set
`[sentinel.review] mode = "observe"` in `config.toml`. The default is `off`.
This setting is separate from Sentinel's `ask`, `strict` and `auto` policies.
It applies to the Python runtime, not the phones' native permission gates or DSH's
own approval system.

An observation is an additional, isolated model request. Empty model settings reuse
the active execution model, including a model selected for one turn. To use another
model, configure `provider`, `model`, `base_url` and its optional `api_key` under
`[sentinel.review]`, or use the form in Permissions. A model-only override can use
the current provider's credentials. Changing provider or endpoint does not carry
the previous endpoint's key to the new destination. Keys entered in the web app
go into the vault; an empty key input keeps the saved key, and the explicit clear
control removes it. A separate key in `config.toml` must name an explicit provider
or address, so it cannot follow a chat model to a different endpoint. A failed
settings save preserves the active endpoint and its original key.

The reviewer receives a bounded task-purpose excerpt, risk flags and a snapshot
of the actual tool arguments before vault substitution. Known credentials and
common credential fields are redacted. It does not receive the full conversation,
tool outputs, or additional file contents. Script dependencies and remote MCP
implementations are not available to it. Missing or truncated context is marked;
an `allow` suggestion with incomplete input becomes `ask`. Enabling observation
shares this limited input with the selected provider and uses additional model
calls. Redaction is not a guarantee that arbitrary task text contains no private
information.

Suggestions never grant permission, reject an operation, or answer an approval
card. Reviews run in the background with a five-second timeout by default, a
6,000-character input limit and a requested 1,024-token output budget. Some
provider adapters, including ChatGPT sign-in, do not enforce that token budget;
the review deadline and the accepted response limit of 256 characters still apply.
At most four reviews
run at once; excess work is recorded as skipped. Provider errors, timeouts and
invalid responses are recorded without changing the normal decision.

**Activity** and `audit.jsonl` show `sentinel_review` records with the suggestion,
actual permission decision, decision source, model, status and a hash of the
full call snapshot. Reported token usage is recorded when available. The hash
identifies the reviewed arguments; it does not certify script dependencies or
remote code. Raw reviewer reasoning, responses and provider errors are not
stored in these records. This first mode gathers evidence for evaluating a
reviewer; it does not offer automatic model approval.

## Taint tracking

Reading private data (`read_emails`, `recall`, `contacts`, files outside the workspace, MCP servers marked `reads_private_data`) marks the conversation as tainted. From then on, any call in that conversation that sends data to a host outside `egress_allowlist` needs approval, whatever its risk level and whatever the mode, `auto` included. Taint is kept per conversation: a side chat that read your mail does not make the chat next to it ask, and clearing or deleting a conversation drops only its own taint. It is kept in memory only, so it does not outlive a restart, and it does not follow data that crosses conversations through a memory or a workspace file. This is the practical defence against prompt injection: a web page cannot instruct the agent to post your inbox somewhere without you seeing the destination first.

`nanomuse chat` shows the state with `/tainted`; `/reset` clears it with the conversation and leaves other conversations as they were. The default allowlist covers search, Wikipedia, GitHub and PyPI; edit `egress_allowlist` to fit your own connectors. A destination you set yourself in the settings (the search provider under `[connectors.search]`, whichever it is) counts like the allowlist: the model cannot redirect it, so a search after private data was read goes through as it does with DuckDuckGo.

## Credential vault

```bash
nanomuse vault set EMAIL_PASSWORD        # prompted; stored Fernet-encrypted in <data_dir>/vault.enc
nanomuse vault list                      # names only
nanomuse vault delete EMAIL_PASSWORD
```

Config values (the model's key, mail, calendar and contact links, the search key) reference secrets as `{{vault:NAME}}`; the placeholder is what the model sees, and the connector is built with the real value. Tool arguments do **not** carry secrets: no production tool opts in (`accepts_secrets`), so a `{{vault:NAME}}` in a `shell` or `python_execute` call is refused with the reason rather than run with the literal text (a tool of your own may opt in; Sentinel then substitutes immediately before execution). If a secret shows up in any tool's output it is replaced with `[REDACTED:NAME]` before the model reads it. The key is `<data_dir>/vault.key` (created on first use, mode 600) or `NANOMUSE_VAULT_KEY`.

## Audit log

Every user message, model turn, decision, approval, tool call and result is appended to `<data_dir>/audit.jsonl` with a UTC timestamp:

```bash
nanomuse audit -n 50          # table
nanomuse audit --json         # raw lines
nanomuse audit --verify       # check the hash chain
```

Signing is off by default. To sign new entries, set `audit_signing = true` under
`[sentinel]`. Signed entries include a sequence number, the preceding signed entry's hash
and an HMAC-SHA256 signature. Signing does not encrypt the log. Turning it off stops new
signatures without preventing checks of older entries.

`nanomuse audit --verify` checks the log one line at a time. It reports signed entries
(`checked`), unsigned entries (`unsigned`), unreadable lines (`corrupt`), signature or
sequence errors (`broken`) and the last signed sequence number (`last_seq`). It keeps
checking after a damaged line. A successful check exits with 0. Corruption or a broken
chain gives 1. A missing log, an unavailable key or another error that prevents a check
gives 2. To check a specific log, run `python -m nanomuse.sentinel.audit --verify <path>`.

Each log records where it gets its key. An explicit `NANOMUSE_AUDIT_KEY` (64 hex
characters) takes precedence. Otherwise, an existing log uses its recorded `audit.key`
file or OS keychain entry. Logs without a recorded source look beside the log for
`audit.key` first, then in their own keychain entry. Older signed logs can also use
the legacy shared entry. A new log creates a per-log keychain entry when available or
uses a private `audit.key` file beside the log (mode 600 on POSIX, restricted access on
Windows). Verification never creates a key. If the key is missing, restore the original
before appending signed entries or checking the log.

Writers lock `audit.jsonl.lock` while appending. The chain detects changes within the
signed history. To notice missing entries at the end, compare `last_seq` to a previously
recorded value. The check cannot establish who wrote an entry if others have the key.

The app's activity sheet (tap the avatar) reads the same file.

## Gatekeeper (opt-in)

`nanomuse/sentinel/gatekeeper.py` separates the grant signing key from
the runtime process. It is off by default; `[sentinel] gatekeeper = true` puts it
in the loop, and the in-process Sentinel stays in charge of everything else
(prompts, execution, the audit log) either way.

When it is on, the app spawns the gatekeeper as a child process at startup
and stops it at shutdown. In the packaged desktop runtime the child is the
same executable re-entered through a hidden `gatekeeper-serve` subcommand,
since the frozen executable is the CLI and has no `-m` option; a Python
interpreter runs the module directly. An app that asked for it does not start without
it: no key, a platform that cannot name its peer, or a child that will not
start all stop startup rather than letting the agent run ungated. The web
server follows the same rule: it refuses to open when the gatekeeper cannot
start, and if the failure only lands after the server has opened its socket,
`/api/health` reports `ok: false` with the reason instead of reporting
healthy. The key is handed over on a file descriptor at spawn on Linux and
macOS; on Windows,
and in production generally, the child reads it from the OS keychain
instead (service nanomuse-gatekeeper, account audit-signing, provisioned
by `nanomuse gatekeeper-keygen`; on Windows that is Credential Manager,
whose stored secrets Windows protects per user). There is no file fallback.

The channel follows the platform. On Linux and macOS it is a Unix socket
the child creates with mode 600, and every connection is checked against
the peer's user id (`SO_PEERCRED` on Linux, `LOCAL_PEERCRED` on macOS). On
Windows it is a named pipe whose access list grants only the owner's SID,
and the client's SID is read from its process token before anything is
served. A peer running as another user gets no answer on any platform. On
macOS a socket path is limited to about 100 characters, so a deep data
directory needs `[sentinel] gatekeeper_socket` set to a shorter path; on
Windows the configured path names the pipe instead (one pipe per data
directory).

Every tool call is consulted before anything runs, and the answers fold in
conservatively:

- Its deny is final. No local permission or prompt settles it.
- A standing permission it holds settles a call the local policy would have
  asked about, unless the call carries a warning or the taint rule marked
  it: those ask again, on both sides. Both sides read the same approvals
  file, and when the person gives a standing permission at the prompt, the
  Sentinel mirrors it to the gatekeeper (a new `grant` request) so its store
  can settle the next call. Taking a permission back is mirrored the same
  way: revoking one, clearing them all, and deleting or clearing a
  conversation all reach the running gatekeeper, so a permission the
  person revoked stops settling calls without a restart. A revocation
  that cannot be delivered is retried before the next call, and that call
  is refused while it is still outstanding rather than run on a permission
  that no longer exists. Its store is bound to the approval policy the
  same way the local one is: a permission given under one policy pauses
  when the policy changes, on both sides.
- Its ask makes the call ask even where the local policy would not; the
  local flow then runs, prompt included.
- It never loosens a local deny, and a bare agreement from its own policy
  copy does not settle a local ask: only its permissions do.
- A gatekeeper that cannot be reached refuses the call. There is no silent
  fallback to the local policy.

The gatekeeper holds a snapshot of the rules the supervisor writes for it
at start. When the live policy changes while the app runs (the safety
level on the settings screen, for example), the supervisor rewrites the
snapshot and the gatekeeper re-reads its own snapshot before answering, so
permissions given under the old policy pause there too, without a
restart. The policy never arrives inside a request: a fingerprint or a
rule sent by the agent process would be the agent grading its own
homework. Editing the config file still means restarting the app before
either side sees the change, and a snapshot that cannot be read or parsed
refuses requests instead of deciding under the old rules. The gatekeeper
re-evaluates each call with its own copy instead of trusting the advice
the agent computed, and signs its decision into its own audit log
(`gatekeeper-audit.jsonl` in the data directory, a separate chain from
the app's execution log). The request carries the call's arguments so the
rules see them, but its audit entry records only their shapes, never
their values, and the key never crosses the channel in either direction.

What is not covered yet: the per-app permission prompt for the hands
(`allow_app`) still settles locally, and running the gatekeeper as a
different OS user.

## What this does and does not protect against

Meta Muse runs each user's agent in its own cloud VM with the Sentinel outside it. nanoMuse runs on your machine, as your user, and its Sentinel is a module in the same process. That changes what the safeguards can promise. Honest summary:

**Covered**

- *The model acting beyond what you asked.* Every tool call goes through the policy; sensitive and dangerous calls stop for a decision; permissions are scoped to a tool and a target and can be revoked.
- *Prompt injection that tries to exfiltrate.* Once private data has been read, egress to any host not on the allowlist asks first, with the destination on the card. `web_fetch` cannot be pointed at loopback, link-local, private, carrier-grade NAT (100.64.0.0/10, a Tailscale network) or cloud-metadata addresses, in IPv4 or IPv6, including through redirects.
- *The model seeing your secrets.* Keys and passwords live in the encrypted vault and enter tool calls as placeholders; they are substituted after approval and redacted from results. Subprocesses do not inherit credential-looking environment variables, and in the sandbox cannot read the vault, the data directory or anything else under your home. The model never sees the access token of the app.
- *Not knowing what happened.* Everything is in `audit.jsonl` and the Activity view.

**Not covered: know this before you run it**

- *OS-level isolation, where the sandbox does not run.* On Linux with bubblewrap a boxed command sees only the workspace, cannot reach your home directory and has no network unless the call says so (see [The sandbox](#the-sandbox)); a bubblewrap namespace is not a VM, and a kernel vulnerability or a `network=true` call you approve is still what it is. Everywhere else `shell` and `python_execute` run as you: a command you approve can do anything you can, and the pattern checks are a tripwire an adversarial script can evade. Run nanoMuse in a container or a dedicated user account there if the workspace touches anything you would miss (the Docker image is one such setup).
- *The vault key on disk.* By default the Fernet key sits next to the vault (`vault.key`, mode 600). Anyone who can read your data directory can decrypt the vault. Set `NANOMUSE_VAULT_KEY` from a secret manager if that matters to you.
- *DNS rebinding.* `web_fetch` checks the resolved address before the request; a hostile DNS server answering differently a moment later can still point the request at an internal address. The taint rule and the allowlist limit what such a fetch could be combined with.
- *Bad grants.* "Always allow `shell:curl`" is exactly as strong as it sounds. Warnings still ask, but the destination of a `curl` is not inspected.
- *The network the app is on.* The API is protected by a bearer token over plain HTTP by default. Do not expose the port to the internet; use Tailscale or a TLS reverse proxy. Secrets typed into the Connections screen travel over that connection.
- *What the model providers see.* Every memory goes to the chat model in the system prompt; that is what memory is for. A picture attached in chat goes to the chat model as image content when it takes images (`llm.vision`); a document does not go anywhere until the agent reads it with `files`, and then its text goes the way every tool result does. With recall by meaning, the text of every memory also goes to the embedding endpoint, once each, and each message once. When that is the model's own endpoint nothing new is shared; when it is another service (`memory.embedding_base_url`), that service sees your memories and messages too; a local Ollama is the choice that shares them with nobody. Embedding calls are not tool calls, so they are outside the taint rule; they never carry vault values.
- *Approval fatigue.* If cards are approved without reading them, none of this helps.

Report anything that contradicts the "covered" list; see [SECURITY.md](../SECURITY.md).

## Writing a safe tool

- Set an honest `risk`; when in doubt, `moderate`.
- Set `reads_private_data = True` if the output can contain the user's private data, and `egress = True` (with `egress_target` from `assess()` when the host is known) if the call sends data anywhere.
- Override `assess()` to raise the level for dangerous argument patterns and to produce a short human-readable `summary`; it is what the approval card shows.
- Never read secrets yourself. A tool that genuinely needs one opts in with `accepts_secrets = True` and lets Sentinel resolve `{{vault:NAME}}` placeholders; the built-in tools do not.
- Return errors as `ToolResult(error=...)` rather than raising; `safe_execute` catches the rest.
