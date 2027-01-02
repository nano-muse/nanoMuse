# nanoMuse Desktop

The computer's Muse, in a window: nanoMuse built on
[DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) (`dsh`), laid out
screen by screen in [desktop-muse.md](desktop-muse.md), with the account, the face,
Hands on this computer's screen and Reach to every other device of the account as
plugins ([harness.md](harness.md)). Windows 10+, macOS 12+, and Linux (x64 and arm64); one
installer each, nothing to install first: the harness, the nanoMuse bundle and the
runtime for the hands are inside.

Chat paragraphs follow the first letter with a clear writing direction. Persian and Arabic paragraphs can sit alongside English ones. Code blocks stay left to right.

When you send an image attachment in chat, nanoMuse checks the file contents
to identify PNG, JPEG, GIF and WebP images. For example, it sends a PNG named
`photo.jpg` as a PNG and leaves the original file unchanged. If nanoMuse
cannot read the image, save a copy as JPG or PNG and try again.

If the system reports no image type, nanoMuse also checks common image file extensions when you pick or drop a file. With media sync on, it checks the format again before uploading an older attachment.

You can open the first setup screen and load the local chat list while offline.
If this computer loses its connection to the relay, device chats keep drafts and
pause sending. The other device's status stays unknown until this computer
reconnects. A failed usage refresh does not stop the device list from loading.

Click **+** beside **Side chats** to start a separate conversation, even if you
have only received messages on this computer. A side chat with a text draft
stays in the list when you switch chats.

Device authorization cards follow the selected light or dark appearance. In the
chat, each user message keeps its timestamp and Copy button below its text and
attachments, aligned to the right. Hover over the message or focus its controls
with the keyboard to reveal Copy.

Service announcements appear above the chat composer. Open a card to read it or
dismiss its prompt. **Settings → Announcements** lists current notices, including
ones you dismissed. Dismissals are saved for this relay and account; a revised
notice can appear again. The app checks at launch and while in the foreground,
at most once every 15 minutes unless you press Refresh. Failed checks do not block
chat. Notices contain plain text, and a linked HTTPS page opens only when clicked.

**Settings → Permissions → Safety level** offers Cautious, Balanced and
Unattended. In a task you start here, Unattended can open a new app and use
ordinary screen input in a verified application window. The harness, system
and remote device permission rules still apply. With the standard Linux and
Windows screen backends, it can open an app and inspect the screen. Input stops
when the runtime cannot verify the window. If you enabled Unattended in an
earlier build, enable first-use actions under Safety level.

In Unattended mode, approval and question cards stay off. Only a missing
login or verification code can prompt you to take over in a local chat.
The agent can use non-payment login details already provided for this task.
If a step needs new permission or the target cannot be verified, the agent skips
it, continues authorized work and reports the limitation. See
[Unattended screen input](gui.md#unattended-screen-input).

| | |
| --- | --- |
| Windows | `nanoMuse-Desktop-<version>-win-x64.exe` (NSIS; no certificate, so SmartScreen asks for *Run anyway*) |
| macOS | `nanoMuse-Desktop-<version>-mac-arm64.dmg` / `-mac-x64.dmg` (and `.zip`); ad-hoc signed unless a release was signed and notarized, then *Open Anyway* once in System Settings → Privacy & Security |
| Linux | `nanoMuse-Desktop-<version>-linux-x64.deb` / `-linux-arm64.deb` (preferred), plus x64 `.AppImage` / `.tar.gz`; see [Linux notes](#linux-notes) |

Every release carries them (`.github/workflows/desktop-app.yml`; `SHA256SUMS-desktop.txt`
beside them). Windows releases also carry the update metadata electron-updater reads: `latest.yml`,
which names the installer and its SHA-512, and the installer's `.exe.blockmap`. CI checks the set with electron-updater itself before
anything is attached: it must find the candidate version in `latest.yml`, download the
installer from a test feed and verify it, and refuse one whose bytes do not match
(`harness/desktop/scripts/update-feed-check.mjs`). The feed the metadata is built for is the
download mirror's [nanomuse.cn/dl/win/](https://nanomuse.cn/dl/win/), which moves to a new
release only once its `latest.yml`, installer and `.blockmap` are all there and the installer's
bytes match; until then it serves the previous release. The code is under
[`harness/`](../harness/): the bundle of plugins in
`harness/dsh-nanomuse`, the Electron shell in `harness/desktop`; how to build it yourself is
in [harness/README.md](../harness/README.md). Up to 0.1.29 the same installers wrapped the
Python runtime and the web app in an Electron shell of their own (`desktop/app`) and the
harness build shipped beside them as *nanoMuse Harness*; from 0.1.30 there is the one
desktop, and it installs over the old one (same application id).


Levea is listed under **Design** in Connectors. Connect with its OAuth sign-in to edit videos, add captions and export MP4 files. Its tools follow the same approval rules as other MCP connectors.

AI/ML API is listed under **Search** in Connectors, at `https://mcp.aimlapi.com/mcp`. Connect with its OAuth sign-in to give the agent web search, pages as Markdown, document parsing, social media data and AI models (chat, images, speech, embeddings) through one account. Runs of tools and models are billed to that AI/ML API account; finding tools and models and checking the balance are free. It is off until you connect it, and its tools follow the same approval rules as other MCP connectors ([docs](https://docs.aimlapi.com/quickstart/mcp)).

MCP connectors accept tool lists in JSON or server-sent events (SSE), including CRLF event separators and JSON split across multiple data lines. Disabled tools are removed from the list advertised to the agent in either format.

On Linux and macOS, **Settings → General → About** shows the installed version and the latest published release. A local test build can be newer than the published release.

If the desktop host exits after startup, the app tries to restart it once. After ten minutes of running, the host can restart automatically again. Two exits in quick succession open the recovery dialog. Timeout errors from sync, account and model refresh requests include the operation name and wait time.

## Following public sources

In Feed settings, *Public sources* lists accounts, projects, researchers, topics and websites nanoMuse can check for you. For example, mentioning a repository you maintain can start a watch for issues there. Repeated references can suggest a source for confirmation. A site can advertise its own RSS or Atom feed. You can follow, pause or dismiss individual sources. The first read establishes a baseline. With desktop running, daily preparation and chat check-ins enabled, a relevant new item can start a conversation in your main chat. Read the [source coverage](app.md#following-public-sources-over-time) for the research identifiers, polling intervals and limits.

To see new public updates in your main chat on your phone, turn on conversation sync for both devices. **Sync public source updates to my other devices** in Feed settings is on by default unless you turned it off. It applies only to new chat messages based entirely on public sources. Sharing Feed entries has a separate switch.

## Sharing the Feed and goals

Sign in to the same account on each device and turn on **Settings → Data controls → Sync conversations between my devices**. A compatible relay adds two switches here. Both start off.

- **Show the Feed on all my devices** applies to the whole account. Each device shares only new text posts and finished background results, including quiet ones. Older posts, prepared drafts, files and images stay on the original device. The desktop groups incoming entries by device and day. They do not start a chat, notify you or go into a model prompt.
- **Share this computer’s goals** shares existing and new goal titles, status, steps and proposed plans. The computer still runs its own schedules. Leave this switch off if you only want to see goals shared by other devices.

In **Goals → Goals on other devices**, open a goal to compare its current steps with the proposed plan. Choose **Accept new plan** or **Keep current plan**. The original device applies your decision when it next syncs, only if the plan and proposal still match. This does not start a task or grant tool permissions.

**Delete on all devices** removes a shared Feed entry, including the original. An offline deletion waits for the connection to return. Deleting a synced chat also removes entries linked to it. Turning off Feed sharing removes only the shared copies. Turning off goal sharing removes this computer’s shared plans. If you turn either switch off while offline, this computer stops sharing immediately and requests removal when it reconnects. Turning off conversation sync or deleting synced data clears both sets of shared copies and pending decisions. Local originals stay on their devices.

## Updating on Windows

The Windows x64 app checks for a newer stable release after starting and every six
hours. Settings shows the running app's version and the same update state as the
corner menu, with **Check now** to refresh immediately.

If you open nanoMuse during installation, it waits while setup copies and checks the
files. Setup retries once if a file is missing. A missing uninstaller no longer prevents
nanoMuse from opening. If setup was interrupted or a startup file is missing, quit
nanoMuse from the tray and run the Windows installer again in the same folder.
You can keep your chats and settings. A replacement
installer with the same version number does not trigger an automatic update.

Updates download in the background by default when Windows reports an unmetered
internet connection. **Download updates automatically** in Settings saves your choice
across restarts. Switching it off stops new automatic downloads, while a download
already running can finish. Checks continue on metered or unknown networks; the menu
explains the pause and **Download** overrides it for that request without changing the switch.
The menu shows download progress and verification, then **Restart to update** once
electron-updater has verified the complete installer. A dot means an action is
waiting: download, retry or restart. Downloading has no update dot, and completion
does not open a dialog. Failed checks and downloads can be retried from the menu.
After a failed download, automatic retries wait one minute, then five minutes, with
at most two retries. Each one rechecks your switch and Windows' network cost. After
that, the app waits for a manual retry or the next six-hour check; turning automatic
downloads off also prevents those later checks from starting a download.
The download mirror is tried first, then GitHub for the same version and checksum.
An already downloaded installer is verified again before reuse.

Restarting for an update uses the installed app's normal user-level NSIS upgrade.
It keeps conversations, settings and account data outside the application files,
then opens the app again. If replies, computer operations, remote tasks or approvals
are pending, the app lists them and defaults to keeping them running. Only an
explicit confirmation ends the work; installation waits until it has ended and
blocks new work during handoff. A cancelled or failed handoff lets work continue.

On the next normal quit, an already verified update is installed with the same
work protection, then the app stays closed. Without a ready update, quit follows
the normal protected exit. Closing to the tray, leaving the app idle, a crash or
system shutdown does not request installation. Other platforms, older shells and
the standalone harness retain the external download flow. A version that has no
in-app updater must first be upgraded with the downloaded installer. Development
builds do not run an installer. This uses the existing installation behaviour;
mixed copies or stale installation registration need to be sorted out separately.

## Checking whether a device is online

**Settings → Account** lists signed-in devices. **Devices** shows which ones can
receive tasks right now. To check conversation sync, open **Settings → Data controls**.
Version 1.0.12 fixes an error that could stop the desktop app from reading
a successful sync response even when the device appeared online.
If this computer loses its connection to the relay, the other devices’ status
is unavailable until it reconnects. If only a phone is offline, open nanoMuse
on that phone and check the first switch under **Devices**. Remote control can
stay off.

## Using your own relay on Windows

If you run a relay, Desktop can use its address. Follow [Running your own](cloud.md#running-your-own)
to set up the server first. The example below needs your relay's HTTPS origin and the path
to the installed `nanomuse-desktop.exe`; `relay.example` and the installation path are placeholders.
Accounts, devices and server-side conversation history belong to each relay separately.
An account on the hosted service does not become an account on a new relay.

1. Choose **Quit** in nanoMuse, including its tray menu, and let it finish quitting.
   Closing the window can leave the app running. A second launch would then reuse that
   process, including its previous environment.
2. Open PowerShell and start the app with your relay and a separate data directory:

   ```powershell
   $env:NANOMUSE_CLOUD_URL = 'https://relay.example'
   $env:NANOMUSE_DESKTOP_HOME = Join-Path $env:LOCALAPPDATA 'nanoMuse-self-hosted'
   Start-Process -FilePath 'C:\Path\To\nanomuse-desktop.exe'
   ```

3. Sign in or register on that relay. Keep the same data directory when launching it
   again; your existing desktop data stays in its original directory. These variables
   affect this PowerShell session and programs it starts, not the permanent Windows
   environment. A later launch from the Start menu does not inherit this example's
   variables; use the same commands for subsequent launches of this relay profile.

The bundled profile uses `NANOMUSE_CLOUD_URL` as the `nanomuse-cloud` plugin's
`config.baseURL`. A saved override for that plugin in
`<desktop-home>/profiles/nanomuse/cordis.patch.yml` is applied after the bundled profile
and takes priority. If reusing a customised profile, remove that specific override or
set it to the same relay address. The separate home above starts with its own profile
and credentials. Changing an own-key model provider's base URL does not change the
account relay.

The app's **Network** proxy setting bypasses nanoMuse Cloud, including the relay's
sign-in, Hub and sync traffic. `DEFAULT_RELAY_HOST` in the shell's `proxy.ts` contributes
to `NO_PROXY`; it does not select another relay. This launch option points Desktop at
your server. It does not repair a connection reset on the hosted relay's network path.

## Using your own relay on Linux

Fully quit nanoMuse, including its tray process, before launching the AppImage with your relay and a separate data directory:

```sh
env NANOMUSE_CLOUD_URL='https://relay.example' \
  NANOMUSE_DESKTOP_HOME="$HOME/.nanomuse/desktop-self-hosted" \
  /path/to/nanoMuse.AppImage
```

Replace the relay address and AppImage path, then register or sign in on that relay. Use the same command and data directory on later launches; a normal AppImage launch does not inherit these variables. The separate-account and profile-override rules above also apply.

## What it is

The desktop window keeps navigation within the local Host and bundled pages. Web links outside the Host open in your browser. Local file URLs outside the shell's resources directory are blocked, including encoded paths that lead to a parent directory.

Copy buttons can put text on the clipboard. Right-click selected text to copy it, or
right-click an editable field to cut, copy, paste or select all. The Edit menu and the
usual keyboard shortcuts also work. Page scripts cannot read the clipboard; pasting
through the native menu or a keyboard shortcut is your explicit editing action.

On first start, choose an example task, connect a model or skip that step, and start the conversation. The example appears as a draft in the main chat. You can edit it before sending. If the main chat already has a draft, nanoMuse keeps it. Other chats are unaffected. You can sign in to nanoMuse Cloud, sign in with ChatGPT, or add a provider key on the model page. A new Cloud account is offered a password, and macOS asks for the permissions the hands need.

On Windows, ChatGPT sign-in and its status check can start a runtime through a recognized Node `.cmd` launcher, including the supported npm form. Other batch programs are refused; use the runtime executable or a supported Node launcher.

A dsh Host started by the shell as a child process, showing the harness's web app in a
window of ours: the rail (Chats, Search, Feed, Ideas, Goals, Library, Devices, the
hamburger), the chats column with the main chat and the side chats, the face and name
pinned over the conversation with a live status line and *Stop*, the permission card
over the harness's approvals, the trajectory of a hands run in the chat (each step's
screenshot with the action drawn on it and the agent's words, to look back at during
and after the run), the profile panel with memory,
the Settings pages (Connectors, Computer use, File system access, Dictation,
Permissions, Data controls with export and reset), a search box in the nav to
find a setting by the words on it, the full-window first run. The agent
is dsh's (its agent loop, tools, skills, goals, plan mode, compaction, sub-agents, MCP),
speaking as nanoMuse through the `nanomuse` preset, with:

- **the account**: a phone number or an e-mail and a code (or a password, with a friend's
  invite code) against [nanoMuse Cloud](cloud.md); the key in dsh's credential store; the
  account's models as the *nanoMuse Cloud* provider of the harness's own OpenAI-compatible
  adapter (nothing of ours sits in the model path); Settings → Account is the whole account
  as the phone has it (the pool in yuan with the ways on when it runs low, the invite code,
  usage by kind and by model, the password, the devices holding a key, the timeline, deletion),
  read through the host's pass-through routes (`/nanomuse/cloud/me`, `/sessions`,
  `/account-events`, `/password`, `/sign-out-all`, `/delete-account`, `/config`);
- **a clip of your own as the face**: *Your own clip…* under the pen on the agent's page
  and in the avatar studio takes an MP4 or MOV of up to 15 seconds and 30 MB, with H.264
  video, or HEVC when this computer can decode it (Windows and macOS have the decoder, most
  Linux builds do not; a clip the preview cannot play is refused there), previews it in the
  face's round frame, and plays it muted in a loop for every mood;
  it stays on this computer as `$DSH_HOME/nanomuse/avatar/own-clip.mp4`, is never sent to
  nanoMuse Cloud, and *Default face* removes it (the fallback rule is in
  [avatar.md](avatar.md));
- **Hands** on this computer: `nanomuse mcp` from the bundled runtime over stdio, the
  runtime's `computer_screen` and `computer_act` tools with their approvals, so "what is
  on my screen?" and "open the settings and turn the volume down" work out of the box.
  The mouse, the keyboard and the screenshot are the app's own (`src/operator.ts`, a
  port of UI-TARS-desktop's operator on `@computer-use/nut-js`), answered to the runtime
  over a loopback HTTP server with a per-launch token (`NANOMUSE_OPERATOR_URL` /
  `NANOMUSE_OPERATOR_TOKEN` in the runtime's environment; `GET /info`, `POST
  /screenshot`, `POST /execute`): one capture path and one pointer space on every
  platform, no `xdotool` or `pyautogui` needed, and coordinates that are pixels of the
  picture the model saw ([gui.md](gui.md#hands-on-the-computer-the-picture-is-the-unit)).
  The runtime's own backends remain the fallback when the app is not the one running it.
  If a Computer use check times out, or its runtime has not exited two seconds after the
  check finishes, the app asks the system to stop the runtime and its child processes.
  The connectors the runtime's `config.toml` turns on (mailbox, calendar, address book)
  arrive over the same server, and Settings → Connectors shows how to set each one up;
- **the rooms**: local Feed, Ideas, Goals and Library entries, kept by the host in
  `nanomuse/rooms.json` and written by the agent in hidden chats (feed and ideas) or
  chats of their own (goals, with the harness's schedule plugin for their automations;
  Library creations under `~/nanoMuse/Library`; every chat the plugin opens, for the person,
  for a batch of its own or for a task another device sent, starts in the `~/nanoMuse`
  workspace, never in the bare home folder — on Windows a workspace that is the whole profile
  folder cannot run a `workspace-write` command at all, since the sandbox's temp root lies
  inside it, [#705](https://github.com/nano-muse/nanoMuse/issues/705)), plus memory: what it remembers about
  you, read into every chat ([desktop-muse.md](desktop-muse.md#rail-rooms));
- **Reach**: this computer on the account's device list over the [hub](hub.md); the
  tools `devices`, `device_screen`, `device_shell`, `device_files`, `device_open`,
  `device_notify` and `delegate` for the phone and the other computers; the phone's
  `delegate` landing here as a dsh session "From <device>" with its approvals relayed
  back, and its text sent while the model writes it when the asker asks (`stream`); a
  task for a conversation whose chat was archived since the last one brings the chat back,
  as opening it and typing does; remote control (`shell`, `files`, `open`, `screen`) behind a switch;
- **Coding agents**: *Settings → Coding agents*, with this computer's Cursor, Codex,
  Claude Code and DeepSeek Harness chats (read from disk, a message starts the agent's own
  CLI, the run streams in with its tools, *Stop* ends it) and then the account's other computers',
  over the `coding.*` hub actions this computer announces too; a device card's *Coding
  agents* chip opens the page on that computer ([coding-agents.md](coding-agents.md)).
- **Network** (Settings → nanoMuse Cloud → Network): one proxy for what the app sends out
  (`http://host:port`, `https://`, `socks5://` or `socks5h://`, a `user:pass@` allowed and
  shown masked). Everything the dsh Host sends goes through it: your own keys, the ChatGPT
  sign-in's calls, *List models*, the pages the tools read, connectors, the update check,
  and the hands' runtime (`nanomuse mcp` inherits the same variables). nanoMuse Cloud (the relay, the hub's WebSocket, the sync) and loopback never
  do. The shell keeps it in `desktop.json` (mode 0600, since the address may carry a
  password) next to *open at login* and puts it on the dsh
  Host's environment at start (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` for SOCKS, `NO_PROXY`
  with `localhost,127.0.0.1,::1`, `cloud.nanomuse.cn` and the relay named by the trusted
  `NANOMUSE_CLOUD_URL` launch setting, and
  `NODE_USE_ENV_PROXY=1`, which is what makes Node's fetch read them), so it takes effect
  after a restart; *Restart now* under the row restarts the Host with the window up, and
  asks first when a reply, the hands, a task from another device or an approval is under
  way, as quitting does (two bullets down). A self-hosted relay is on
  `NO_PROXY` when the shell was started with `NANOMUSE_CLOUD_URL`, the setting the plugin
  reads too. The
  phones have the same setting in the provider form, the web app in the own-key form, the
  runtime in `[llm] proxy` ([own-key.md](own-key.md#when-the-provider-cannot-be-reached));
- **Standing grants** (Settings → Permissions): every permission this computer remembers,
  in one list, grouped under the three tiers the phone's Permissions page uses: *Runs
  without asking* (the remote-control switch: every device of the account may run things
  here), *Remembered from the card* (a device allowed with *always* on a remote-control
  card; the hands in an app, from *Always in <app>*, *Always in this chat* or *Always in
  this task* on a permission card), *Runs, then tells you* (nothing of the desktop's lands
  there today). Each row says what was allowed, for whom or where, when, and has *Revoke*;
  a grant in one chat says *Only in the chat “…”* and names the scheduled tasks in that
  chat, which it covers too, and a grant in one task says *Only in the scheduled task “…”*,
  names its chat, and says so once the task was deleted. The empty state says that *always*
  on a card is what puts a row here. The Computer use page and the profile drawer keep their
  own shorter lists, whose rows say the same; this one is the complete one. The host answers `GET /nanomuse/cloud/grants` with
  the list and `POST /grants/revoke {id}` for any row of it.
- **A real quit protects the work in progress.** Quit (the menu's Quit, Ctrl+Q, the tray's
  Quit, or closing the last window when there is no tray) first asks the Host what is still
  on: a reply being written, the hands on the screen, a task another device asked for, an
  approval waiting on you. The question names that work and *Keep running* is the default;
  only an explicit confirmation ends it, and the quit waits for the work to end before it
  stops the Host. A task that arrives while the quit hands over is refused with the usual
  busy answer, so the asking device can send it again. Closing the window with the menu-bar
  switch on stays in the tray and has never been a quit. The routes are the plugin's
  `GET /nanomuse/cloud/work` (the aggregate), `POST /work/gate {open}` (the hand-over) and
  `POST /work/stop` (the confirmed end). *Restart now* under the proxy row and the restart
  macOS asks for after a Screen Recording grant go through the same question; the restart
  of the helper alone does not touch the Host's work. If a confirmed stop or the restart
  fails, the restart is cancelled and the work gate is opened again.
- **Each model call tells the account's record where it sat** (relay 0.31). The harness's
  model adapter sends a provider's headers the same on every request, and a call's
  provenance changes with each, so the `nanoMuse Cloud` provider row points at a loopback
  door of the plugin's own (`http://127.0.0.1:<port>/v1`). The door asks for the port it had
  at the last start (kept in the plugin's state as `doorPort`), so the row is right as it is;
  when that port is taken, or the row was written by 1.0.7 and names the relay itself, the row
  is pointed at today's door once the Host is up — not while the plugins are still starting,
  where waiting for the write held the Host before it announced its address (1.0.8, #701).
  The door sends a request on only when it carries the
  account's own key (anything else is a 401 here, as it would be at the relay), with the
  device, the platform (`X-NanoMuse-Platform: desktop`) and what the `llm/stream` hook
  announced for that call: who started the turn (`X-NanoMuse-Run`: `person`, `schedule`,
  `goal`, or `hub` for a task another device asked for), the turn's number and the step's
  within the conversation, and the hands' run and step while this computer's screen is being
  operated. The relay's reply streams back as it came, and the id the relay gave the turn is
  kept for the session. A turn run on a key of your own goes up afterwards with the same
  fields ([cloud.md](cloud.md#provenance)). Around a turn the plugin sends the record codes,
  never words (`POST /v1/events`): what was decided about each tool call and by whom (the
  policy, a standing grant, the person on the card or the stage, another device, or nobody
  in time) and whether the tool then ran; how long an approval waited; each step of the
  hands (the action's kind, how it went, how long it took) and how the run closed; a turn
  stopped by hand or ended in an error; and the thumb or the stop reason the browser half
  sends through `POST /nanomuse/cloud/feedback` (`{session, vote: up | down | "", reason?,
  turn_no?}` or `{session, stop_reason, turn_no?}`, the relay's words only, 400 for any
  other). Notes go up in batches a few seconds apart while an account is signed in; signing
  out empties the queue ([cloud.md](cloud.md#client-events)).
- **A thumb beside each reply, and one question after a Stop.** While signed in, every
  reply's tail carries a thumb up and a thumb down beside the quote button. A thumb down
  opens five one-word reasons (*Wrong*, *Not helpful*, *Should not have done that*, *Too
  slow*, *Something else*) and *Skip*; a second click on the same thumb takes the mark
  back; a mark on an earlier reply names that reply's turn, counted from your messages
  above it. Right after Stop, one line above the composer asks *Why did you stop it?* with
  *It was going wrong*, *Too slow*, *Changed my mind*, *It was already done*, *Something
  else* and *Skip*; the line goes with the answer, with Skip, with the next turn, or on
  its own after a minute and a half (`live.stopped` carries the sessions still asked).
  Each answer reaches the account's record as one word (`turn.feedback`, `turn.stopped`)
  and nothing else; nothing is shown while signed out.

In the Muse look, wide reply tables scroll inside the agent bubble instead of extending into the rest of the chat pane.

The capsule and screen glow display their status text without allowing text selection. Their approval and Stop buttons still respond to clicks.

## When the allowance is used up, and the relay's other answers

The account's free allowance gates the model, not the sign-in: when the relay answers a
turn with `allowance_exhausted`, the desktop shows the card the phones and the web app
show, under the turn that did not run, in the chat:

- one sentence (*The free allowance is used up.*) and that your sign-in and your devices
  keep working whichever way you pick;
- **your own model key**: the provider rows for where you are (the same rows as Settings →
  nanoMuse Cloud, with *Add key* and *Get a key* inline), *Other providers and what each key
  covers* folded under them, the list the relay sends with the refusal and with `/v1/me`
  (`spend.guidance`, [cloud.md](cloud.md#allowance)), not one written into the app, and
  the *Step-by-step guide* ([own-key.md](own-key.md));
- **a plan you already pay for**: the ChatGPT sign-in, right there, with the relay's caveat
  about it;
- **invite a friend**: the bonus for each of you, paid after the friend's first request, and *Copy the link*;
- a star on GitHub, once, when the nudge policy allows it: the card's title and buttons are
  the app's; its sentence is the app's too unless the relay's policy carries one (`star.text`,
  `star.text_zh`, up to 200 characters; a Chinese UI takes `text_zh`, else `text`;
  [cloud.md](cloud.md));
- *Open Settings → nanoMuse Cloud* and *Try again* (the same words are sent again once a
  way on is set up).

The relay's other refusals are one plain sentence each, in the app's language, never the
status code or the JSON body:

| The relay said | The card says | Button |
| --- | --- | --- |
| `413` (the request is too big for the relay or the model's window) | *That message is too large for the model's window. Shorten it, leave out some attachments, or start a new chat.* | *New chat* |
| `400 content_rejected` (the provider's content check declined the words; a provider's own `DataInspectionFailed` on your own key reads the same) | *The model provider's content check declined this request. Try different words, or start a new chat if it keeps happening: the words it objects to can be earlier in the conversation.* | *New chat*, *Try again* |
| `401` (the key was retired elsewhere: a sign-out of every device, a deleted account) | *This sign-in is no longer valid. Sign in again under Settings → nanoMuse Cloud.* The desktop signs itself out at the same time, as it does when `/v1/me` answers 401. | *Sign in* |
| `403` (the account is disabled, or the relay does not take it) | *This account cannot use nanoMuse Cloud right now.*, with the relay's own words under it | *Open Settings → nanoMuse Cloud* |
| `429` without the allowance code (too many requests at once, the provider busy) | *Too many requests at once. Wait a moment and try again.*, with the relay's `retry_after` when it sent one | *Try again* |
| `429 daily_cap` (a relay that sets a daily share) | *Today's share of the allowance is used up. It resets tomorrow.*, with the relay's own words under it | *Try again* |
| `404 model_not_offered` | *nanoMuse Cloud does not offer that model any more.* | *Open Settings → nanoMuse Cloud* |
| `5xx`, or no answer at all (connection refused, timeout) | *nanoMuse Cloud did not answer.* / *Could not reach nanoMuse Cloud. Check the connection and try again.* | *Try again* |
| `429 allowance_exhausted` with `paused: true` (relay 0.22: the operator paused the free allowance, [cloud.md](cloud.md#controls)) | the same allowance card, led by *The free allowance is paused on this relay for now, not used up. Your sign-in, your devices and what is left stay as they are.* | the ways on, *Try again* |
| `503 service_paused` | *nanoMuse Cloud is paused by its operator for now; your sign-in and your data are kept. Try again later.* | *Try again* |
| `503 sync_paused` | *Conversation sync is paused on this relay for now; what is stored is kept and your devices keep working on their own.* | *Try again* |
| `503 hub_paused` | *The device hub is paused on this relay for now; each device keeps working on its own.* | *Try again* |
| `403 signup_closed` (at sign-in only) | the relay's own sentence: *New sign-ups are paused on this relay for now; existing accounts keep working.* | *Open Settings → nanoMuse Cloud* |

A refusal is not retried: before 0.1.40 the harness took the relay's `429` for a rate
limit and tried five more times (about twenty seconds) before the raw reply appeared; now
the card is there at once. A turn on your own key that a provider refused gets the same
shape: one sentence by the kind of failure, what came back folded under *What came back*.
The pieces are `src/refusals.ts` (the host reads the relay's reply on the `llm/stream`
waterfall and rewrites the failure to `nanomuse/<kind>`) and the chat's `turn-error` seat in
`src/client/RefusalCard.tsx`.

The pages outside the chat that talk to the relay (sign-in, the models list, the account
sheet, the avatar studio, the connectors, the devices) follow the same rule for the common
cases: the relay out of reach says *nanoMuse Cloud could not be reached. Check the connection
and try again.*, a deadline passed *nanoMuse Cloud did not answer in time. Try again in a
moment.*, a `429` *Too many requests just now. Wait a moment and try again.*, a `401` *Not
signed in to nanoMuse Cloud, or the sign-in has expired. Sign in again.*, a `5xx` *nanoMuse
Cloud ran into a problem (503). Try again in a minute.* with the status; and when the
desktop's own host on loopback does not answer at all, *This computer's nanoMuse is not
answering. Restart the app and try again.* Anything else reads *That did not work:* with the
message as it came (`failureText` in `src/client/api.ts`; the host turns a `fetch failed` or
a timeout on its side into the codes `unreachable` 503 and `timeout` 504).

**The 80 % heads-up.** After a turn on the account's model the host re-reads the account
(once a minute at most); when the relay says the pool is at 80 %, one dismissible line
shows above the composer (what is left, the invite bonus, *See the ways*) once per pool
size, as the phones show it in the chat and the web app above its composer.

**The wait above the composer (1.0.8).** While a chat's turn on the account's model has no
first token, the host lists the call in `live.waiting` (its session and when it began;
`watchRelayStream` drops it at the first chunk, the end, or a stream that breaks) and
`WaitLine` in that chat's input dock says nothing for ten seconds, then *Waiting for the model,
15 s so far* with *Cancel*, the header's stop. The phones draw the same line under their
typing dots and add *3 ahead of you* from the relay's status chunks (relay 0.31,
[cloud.md](cloud.md#protocol)); the harness's parser does not hand those on, so the desktop
says how long and nothing more.

### Checking a packaged runtime

After building the bundled runtime, `python scripts/desktop-app/build-runtime.py --check-only`
starts it in an empty working directory and checks its health, web page and workspace location.
The check chooses a free loopback port and captures startup logs in a temporary file. If the
runtime is still not ready after 60 seconds, it reports the end of the log and stops the child
process before removing the check's data directories.

## Config and data

When you open a chat synced from your phone or another device, assistant replies display Markdown headings, lists, tables and code blocks. Completed replies in device-bound chats use the same formatting. Your own messages appear as typed. Replies already on this computer show the formatting when you reopen the chat, without syncing again.

If you clear the synced copy or restart conversation sync on another device, the computer sends pending and new messages without restoring previous messages or titles. You can still rename a chat. If another device starts a new main chat, reconnecting the computer keeps that chat's title. After a main chat is deleted, its empty replacement stays on the computer until you send a message.

Turning sync back on from this computer also uploads eligible local history for the current account. The computer's side chat setting applies in both cases.

Conversation sync pauses before sign-in or sign-out changes the account credentials. Responses from the previous account cannot update the new account's conversations, main chat or sync position, or add context to its model. A local chat created by an earlier sync request remains assigned to that request's account, even if creation finishes during an account switch. Requests already sent to the relay may still finish there.

If sign-in or sign-out stops partway through, sync stays paused after a restart. Sign in again successfully to resume it.

When this desktop receives an explicit conversation-clear notification from sync, it remembers the cleared session IDs across restarts and account changes. Task Records, chat search, history, duplicate and resume operations cannot reopen those sessions. Automatic subagent conversations are included; a separately saved duplicate and an ordinary archived chat remain available. Clearing an active main chat starts a fresh main chat.

If you use **Clear** on Android, you can keep chatting in the same conversation. Once the desktop confirms that sync removed every previous message, it blocks the old Task Record and starts a fresh history for new messages. Editing the first prompt can also replace the entire history. If an edit leaves any earlier messages in place, or the computer has an unsent message, the desktop keeps the Task Record.

To remove a side chat, choose **More → Delete** beside its name, or **Delete** in **Archived chats**. This removes the chat from the app and deletes its synced copy. If the relay is offline, the desktop queues the synced deletion for later. If the app cannot confirm the deletion, it shows an error instead of silently archiving the chat. The main chat has no Delete button.

These actions control access in the app. The underlying dsh JSONL logs remain on this computer and may still be read through separately authorized file access or included in a full data backup. Older versions discarded some cleared-session mappings after archiving, so this protection covers newly received clear notifications and older notifications still pending acknowledgement; it cannot reliably identify every conversation cleared before the update.

In the chat column, **More → Archived chats** opens the archive in that column. Search the archived chats or choose **Restore** to bring a chat back and open it. **Back to chats** returns to the normal list. Archiving keeps a chat on this computer; it does not delete its history.

The desktop keeps one previous log as `desktop.log.1`. When `desktop.log` reaches 10 MiB, the next entry starts a new log and replaces the older backup. If rotation fails, logging still attempts to append the entry and retries rotation later.

If the saved desktop port is occupied, that launch uses a temporary fallback without replacing the saved port. Once the original port is free, the next launch returns to it and its browser settings. Settings changed while using the fallback belong to that temporary origin.

If the window cannot reach its local service (`ERR_ADDRESS_UNREACHABLE`), nanoMuse retries once. If it still fails, check whether a proxy, VPN or firewall blocks direct connections to `127.0.0.1` and `localhost`, then reopen nanoMuse. On Windows the desktop runtime (`nanomuse mcp`) also checks local connections before starting its event loop. Startup logs and copied error details mask the launch token.

Staging the desktop harness on Windows accepts checkout and temporary-directory paths containing spaces. The staging script keeps each npm and pnpm argument intact when calling their command shims.

If two problem reports produce screenshots within the same second, the later screenshot receives a numbered filename instead of replacing the earlier one.

When a conversation upload reaches the relay but its response is lost, a retry keeps the same message IDs so other devices do not receive duplicate messages. The conversation mapping is saved before upload so this also works after a restart; if that local save fails, the upload waits for a later attempt.

On Windows, stopping a coding run also asks the system to terminate its child processes, including detached helpers.

On Windows, coding-agent `.cmd` launchers must use a supported npm shim or a plain Node invocation. The app starts the referenced script directly, keeping prompt characters intact. Other batch programs are refused instead of guessing which quoted script to run. Use the agent's executable or reinstall its npm launcher if it is refused.

A device finishing a turn clears only its own working indicator. An older stop notification does not clear a newer indicator from that device.

Account-state saves are queued in snapshot order. Each private temporary file is flushed before replacing `cloud.json`, and the previous complete state is kept as `cloud.json.bak` with 0600 permissions. The containing directory is flushed where the platform supports it. On startup, a missing or damaged `cloud.json` is restored only from a backup that parses and passes the same state cleaning as the primary file; otherwise startup stops instead of discarding the account or saved permissions.

The desktop keeps at most 64 conversation logs in its sync cache. Older cached entries are read again from disk when needed; saved conversations remain available.

Dates beside entries in `MEMORY.md` use the computer's local calendar day.

Duplicate memories are compared without regard to case or repeated spaces, but punctuation is preserved. For example, `-40` differs from `40`, and `1.23` differs from `123`. This applies when the agent remembers a fact, when you import memories, and when you edit `MEMORY.md`.

The document editor displays HTML comments as notes and saves them back as comments
after an edit. Comments inside inline code or fenced code stay source text. Fenced
code keeps its line breaks, including multiline comments.

The development desktop smoke test imports Electron through a file URL on Windows and other platforms. Checkout paths may contain spaces, Unicode, `#` or `%`.

Closing the window while its page loads no longer reports a startup failure or quits the app. A page load that fails while the window remains open still reports its error.

`~/.nanomuse/desktop` (`NANOMUSE_DESKTOP_HOME` moves it) is the app's dsh home: the
profile under `profiles/nanomuse` (the bundle list, the person's own `cordis.patch.yml`
where Settings and the sign-in write the `nanoMuse Cloud` provider), dsh's credential
store with the account key, the sessions, `desktop.log` with the shell's and the Host's
lines, and `port`, the loopback port the Host had last time, tried first on the next
launch (then 38421, then any free one) so the window's origin, and with it everything
the browser side keeps in that origin's storage, stays the same from launch to launch. A
home kept by nanoMuse Harness 0.1.28–0.1.29 under `~/.nanomuse/harness`
is taken over once. `NANOMUSE_CLOUD_URL` points the account at another relay;
`NANOMUSE_PY` points the preset at another runtime for the hands. The CLI's own `~/.dsh`
is not touched. `nanomuse/hands.json` under the home (mode 0600) is the hands model as
Settings → Models resolves it (provider, model, base URL and the key), the same values
the plugin hands the runtime as its `NANOMUSE_GUI_*` environment. Since 0.1.41 the hands'
MCP client is mounted by the plugin itself (`dsh-nanomuse/hands-tools`) rather than by a
fixed preset row: a change under *Operating the screen* disposes the client and starts
`nanomuse mcp` again with the new environment, so it takes effect without a restart (a
hands call in flight finishes first). The file is removed when nothing is configured;
`nanomuse/rooms.json` keeps local posts, goals with their steps, proposals and progress,
which ideas were tried, the library index, memory, sharing settings and pending Feed deletions.
The desktop keeps other devices’ shared posts and plans in memory for the current account.

On Windows, the Computer use checks in Settings can start a runtime through a recognized Node `.cmd` launcher, including the supported npm form. Arbitrary batch programs, including wrappers that invoke Python directly, are refused; use the runtime executable or a supported Node launcher.

`desktop.json` is written to a temporary file beside it and swapped in, and the previous
copy is kept as `desktop.json.bak`: a save that fails (a full disk, a crash) leaves the
last good settings, and a damaged file is replaced from the copy at the next start. Both
are readable by the owner alone, as the proxy address may carry a password. *Download your
agent data* writes its zip one file at a time, leaves out links, anything over 64 MB,
and credential stores (`nanomuse/hands.json`, `nanomuse/connectors.json`, backup copies,
and unknown files under `nanomuse/`), and removes a password from the proxy address in
the `desktop.json` it packs. It stops instead of producing an invalid zip if the export
exceeds 65,000 files or 3 GiB.

Settings → Plugins saves the selected bundles in `profiles/nanomuse/package.json`.
Startup preserves that list and its order, including plugins you enabled and those you
turned off. Defaults are written only when no bundle selection has been saved: Schedule
starts enabled, while agent teams and automatic authorization review remain optional.
If an earlier version already reset your choices, enable the plugins you want again;
the lost selection cannot be recovered automatically. Your existing `cordis.yml` and
`cordis.patch.yml` are kept.

Conversation sync checks for changes every minute and when the hub reconnects. If a
sync notification arrives during a pull that then times out or loses its connection,
the failed pull and its follow-up stay handled, without stopping the Host. The next
successful pull continues from the saved cursor.

## The agent's desktop guide

The preset also includes `skill-creator`, a guide for writing and checking reusable skills. Its model-neutral instructions are shared with Android and the Python runtime. Both bundled guides load only when requested and do not change approval permissions.

The nanoMuse preset includes a `nanomuse-desktop` skill. Its description appears in the
native DeepSeek Harness skill catalog; the `skill` tool loads its full guide only when
needed. Ask how to connect a second-brain folder or configure a desktop capability, and
the agent has local instructions for the current desktop instead of searching app source.
The guide covers settings, workspaces, permissions, connectors and MCP, skills, memory,
and rooms, with the current workspace and harness-home paths supplied by the host.

For a folder you want every chat to find, the guide explains how to keep a pointer in
the workspace's `AGENTS.md`, or in `$DSH_HOME/AGENTS.md` across workspaces. It does not
copy the folder or grant access: writes outside a chat's workspace still need approval,
including when reached through a Windows junction or a symlink. Credential entry and
settings without an agent-facing tool stay in their existing settings pages.

## Models

Settings → Models, right after General, is one row per thing a model does: *Chat*,
*Operating the screen*, *Making pictures*, *Making clips*. Each picker lists nanoMuse Cloud
first while you are signed in only when the relay's live menu covers that row, its
lane-specific recommendation marked, then one group per provider
you added under Settings → nanoMuse Cloud, each group holding only the models that can do
that row's job (the screen needs a model that sees images; the hands speak OpenAI's shape,
so an Anthropic or native Gemini key is named under the row but not listed). A row nothing
can do shows one sentence naming who could and *Add a provider*.

The picker is a button reading `provider · model` that opens a panel. A provider with a
long list (OpenRouter, SiliconFlow) shows eight models at first, its catalogue default for
that row and your current choice first, with *Show {n} more* at the foot of the group; once
the lists hold more than eight models in all, a *Search models* field at the top filters
every group by model id or name as you type (*No model matches* when nothing does). Esc
or a click outside closes the panel; the same picker serves Settings → Media. The folding
and the search live in `harness/dsh-nanomuse/src/client/model-list.ts`, checked by
`tests/model-list.test.mjs`. If you trim a provider's `models` catalog in the `llm-pi-ai`
settings (or pass `catalogOnly: true` to `POST /nanomuse/cloud/providers/save`), the
desktop keeps that trimmed chat model list in `cloud.json`, the model pickers, across
restarts and across later key updates instead of merging the full `/models` list back in.

What a row uses when you have not chosen: the provider new chats answer through, when it
is one of your own and has a model for the job (its catalogue default); else nanoMuse
Cloud while signed in only when its live menu offers the job; else the first of your
providers that can. Version 1.0.10 uses the [Cloud web tools](cloud.md) for hosted pictures and character video. The three rows that
follow this order have *Automatic* as their first entry, with the row saying what it gives
right now (*Currently nanoMuse Cloud · qwen3.5-397b-a17b* for screen operation, say); pick it to drop a choice you
made and let the row follow the order again. A chat pick is the default for new chats and
moves the main chat with it (*Applies to the main chat and to new chats; a side chat keeps
its model.*); a side chat keeps the model it was given, and the same pick twice writes
nothing. The phones follow the same rule. When the provider new chats answer through goes
away (its key removed, or the account signed out), the chat slot moves with it: to the
account while signed in, else to another key of yours, else to the stock default; it is
never left on a route no adapter serves, which showed as *no adapter registered for
provider "custom"* on every new chat in 0.1.41. Pictures through your own key go straight to that provider (Model Studio's
native image API, OpenRouter's image API, or the OpenAI shape for the rest) and nothing
is billed to the account; the avatar studio says so in place of the cost line. Clips come
from Model Studio through your own Bailian key (or a self-hosted relay whose operator
explicitly enabled its legacy DashScope media proxy). Hosted character video takes a separate portrait and reference audio on the [Cloud web page](cloud.md).

After you save a key, a small card asks *Use it for* with a toggle per thing the key can
handle, all on; *Use it* switches those rows to that provider, *Not now* changes nothing.
When a model of your own fails under a turn, the card offers *Use nanoMuse Cloud this
time* while signed in: that one message is sent again through the account and the chat
goes back to its model when the turn ends; the Models page stays as it was. *Use it* with
chat ticked moves the main chat too. Nothing falls
back on its own. A failed studio round or clip set asks you to fix or choose a provider of
your own; there is no hosted Cloud media retry.

If the provider rejects the output token limit, the error card says the turn stopped
because of that setting and keeps the original error under *What came back*. Retry
after the model configuration is corrected, or open Settings → Models to choose
another model. Starting a new chat does not correct an invalid output setting.

While signed in, the page starts with one switch, *Use nanoMuse Cloud models*. Off, the
account's models leave every picker and the automatic order, the harness's side calls (a
chat's title, a compaction) run on the chat row's own model instead, and a chat that still
sits on a Cloud model is not sent: a card says so and offers another model, a new chat, or
*Use nanoMuse Cloud this time*, the only thing that spends the allowance while the switch
is off. You stay signed in; sync, your devices and Settings → nanoMuse Cloud keep working.
Switching off while the chat row is the account's moves that row to your own chat model
when you have one; when you have none, the switch is refused with one sentence under it and
stays on, since nothing else could answer (the same rule on every client). The rule holds the
other way round too: removing the last own key while the switch is off puts the account's
models back on and the chat row on the account's chat model, and the key's row says so in one
sentence; before 1.0.1 the chat fell onto dsh's stock default, which no key served.

The profile's `node_modules/dsh-nanomuse` is a link (a junction on Windows) to the plugin
inside the installed app, rewritten at every launch whose install folder differs from the
link's target: an update that moved the app, say from `Programs\nanoMuse\nanomuse-desktop`
to `Programs\nanomuse-desktop`, leaves a link pointing nowhere, and 0.1.39 could not start
over it (`EEXIST: file already exists, symlink …` in `desktop.log`). Since 0.1.40 the stale
link is removed as a link and remade; should that still fail, the message names the path to
remove by hand. An entry the file system reports as busy, as the installer still holds it
just after an in-app update, is tried again for about a second before the start is reported
as failed.

On Windows, read-only and workspace-write PowerShell commands run through DSH's restricted-token
ACL sandbox. Because the Electron-hosted process has no console of its own, nanoMuse puts a
short-lived Node-mode trampoline in front of that exact runner and gives it a windowless (or
hidden fallback) console before the token is restricted. The PowerShell child inherits the
console instead of failing during DLL initialization with `0xC0000142`, including after a
temporary sandbox directory has been cleaned and recreated. The trampoline does not weaken the
ACL policy and is not used for full-access commands.

Before starting the Windows host, nanoMuse checks whether a fresh child of the inherited
temporary directory accepts the sandbox's Low integrity label. If that fails, it tries an
app-specific directory under local app data, then the desktop's user-data directory. Only
the host's `TEMP`, `TMP` and `TMPDIR` change; Windows account settings, existing files and
sandbox restrictions stay unchanged. `desktop.log` records each rejected path, the failed
stage and error code. If no candidate works, sandbox commands remain blocked: choose a
writable Windows temporary directory that supports Low integrity labels, fully quit
nanoMuse, then restart it. Closing the window alone can leave the host running.

A first start can be slow, on Windows in particular. The Host prints its address only once
every plugin of the profile has been loaded, and a fresh install has some 20 000 files under
`resources/dsh/node_modules` that the system reads for the first time; Windows Defender's
real-time protection checks each of them on that first read, and a slow or external disk
adds to it, so the first start can take several minutes. Up to 0.1.41 the shell gave up
after 120 seconds with "the host did not announce its address within 120 s" while the Host
was still loading (in one report it printed its address six seconds later). The shell now
waits as long as the Host process runs: after two minutes the loading page says *Still
starting*, with one sentence on why and the Host's last lines; after ten minutes a dialog
asks whether to keep waiting or quit, and quitting is the only thing that stops a Host that
is still starting. `desktop.log` carries `host: ready after N min` when a start took longer
than half a minute. A second start is quicker, since the files have been checked once;
should every start stay slow, excluding the install folder from real-time scanning helps.

Edits to an own-key provider in Advanced model settings survive app restarts. Removing its provider row removes the saved nanoMuse source and moves the chat selection to another available source; saved keys stay in the credential vault. A chat-model list loaded empty from configuration disables that source instead of restoring the default catalog, while image and video entries remain. The host can refuse deletion of a custom source's last model; remove the provider row to disable that source. To remove a source and its key together, use Settings → Account. Use Settings → Models to choose another source or switch nanoMuse Cloud models off.

## macOS permissions

The hands need two things from macOS: *Screen Recording* for the screenshots and
*Accessibility* for the mouse and the keyboard. Since 0.1.38 both belong to a small app of
their own, **nanoMuse Computer Use** (bundle id `io.github.nanomuse.desktop.computer-use`).
The desktop copies the bundled helper from `Contents/Helpers` to
`~/.nanomuse/computer-use/nanoMuse Computer Use.app` and launches that copy independently.
Enable **nanoMuse Computer Use** in System Settings → Privacy & Security under both Screen
Recording and Accessibility. If you need to locate the running copy, use the Finder button
in Settings → Computer use.

Why a second app. macOS attributes a permission request to the *responsible process*, the
one LaunchServices started, together with everything it spawned. A child process of the
app is the app, as far as the panes are concerned, which is why the bundled runtime never
appeared in them; an app bundle started through `open` is responsible for itself and gets
its own row, named for what it does (Qt's write-up *The Curious Case of the Responsible
Process* walks through the attribution; Codex's *Codex Computer Use.app* is the same
arrangement). The helper is a few hundred lines of Swift (`harness/desktop/mac/computer-use/`)
on a loopback HTTP server with a per-launch token: it reports its two grants, asks for them
with the system's own dialogs (`CGRequestScreenCaptureAccess`,
`AXIsProcessTrustedWithOptions`), takes the picture, with **ScreenCaptureKit** on macOS 14
and later (`SCShareableContent` → the main display → `SCContentFilter` →
`SCScreenshotManager.captureImage`, at the display's pixel size with the cursor in it), with
`CGDisplayCreateImage` on 12 and 13 (not Chromium's `desktopCapturer`, whose black and
absent frames were the 0.1.36 trouble), and moves the mouse and types with `CGEvent` (text
of any script goes in as the characters themselves, so 中文 types without the clipboard).
Why ScreenCaptureKit: on macOS 26 and 27 `CGDisplayCreateImage` returns nothing even with
Screen Recording granted, which 0.1.39 logged as `helper screenshot failed (no screenshot:
noImage)` and then covered with a `desktopCapturer` frame that was black or stale. The app
starts the helper at launch (to read the grants and to ask for the missing ones) and
quits it when it quits; the helper also leaves on its own when the app is gone. It has no
window and no Dock icon; Activity Monitor lists it as *nanoMuse Computer Use*.

If the helper quits during a click or drag, its next launch checks the recorded mouse button. It releases the button if it is still down. If Accessibility permission was removed, restore it so the next action can finish the release.

What you do, once, on a Mac that has not granted anything yet (checked on macOS 27.0.1,
Apple silicon):

1. Open nanoMuse from the Applications folder (drag it there from the disk image first; see
   *The quarantine flag* below). Settings → Computer use → Permissions, or the first time the
   hands are about to be used: a short dialog of ours says what is being asked and why.
2. **Screen Recording.** The system's dialog appears (*"nanoMuse Computer Use" would like to
   record this computer's screen and audio*) with *Open System Settings*. The pane (called
   *Screen & System Audio Recording* on macOS 15 and later) lists **nanoMuse Computer Use**;
   switch it on. macOS may offer to *Quit & Reopen* the helper: either answer is fine, the
   app starts the helper again by itself and the next screenshot is the real screen. Nothing
   of nanoMuse itself restarts; the conversation goes on.
3. **Accessibility.** The system's dialog again, then the switch next to **nanoMuse Computer
   Use** in the Accessibility pane; macOS asks for your password or Touch ID to flip it. It
   may take a few seconds for the helper to restart and pick up the change.

The first status check waits for the helper to start. A failed launch leaves its permissions
undetermined. Restart the helper from Settings → Computer use and check the displayed error
if it still fails. Screen Recording alone allows a screenshot. Mouse and keyboard actions
also require Accessibility. The two *Try* buttons test each through the bundled runtime.

After a new grant the app can restart the helper once for that permission. If the
Accessibility switch is on but mouse and keyboard input still fails, request Accessibility
again in *Settings → Computer use*. If capture fails, check the **nanoMuse Computer Use**
entry under Screen Recording and restart the helper. You can fix either permission
without resetting the other one.

A Mac chat that has the screen tool checks the local operator when assembling its context.
When capture is ready, the chat receives a short readiness note that supersedes permission
errors in older turns. This check requests no picture and includes no application names,
window titles or credentials. It neither resumes old tasks nor approves new actions.

If a switch is already on and the running helper still reports access denied, use the reset
button for that permission in Settings → Computer use. Enable **nanoMuse Computer Use**
again in the macOS prompt. The desktop checks the live grant before clearing the selected
record and keeps working permissions. A temporary screen check failure can clear on retry.

When you take over the pointer, the operator drops the old foreground action. The agent
must take a fresh screenshot before acting again. A change of primary display or resolution
also requires a new screenshot so the coordinates match. Stopping a task or disconnecting
its request cancels queued input. An event already sent to the operating system cannot be
recalled.

**How the Screen Recording check works.** The helper's `/status` says `granted`, `denied` or
`unknown`. `CGPreflightScreenCaptureAccess` is asked first (TCC's own answer, no prompt),
and a *no* is `denied`. On macOS 14 and later a *yes* is confirmed with ScreenCaptureKit
(`SCShareableContent`): when that throws `userDeclined` or `noDisplayList` the grant is not
really there and the status is `denied` with the reason; another error is `unknown` with the
reason, and the next screenshot tries anyway and reports what ScreenCaptureKit said. So
`granted` means a picture will come back, not just that a switch is on. Requesting stays the
system's own dialog (`CGRequestScreenCaptureAccess`) plus the deep link to the pane.

**When the picture fails, you are told.** With the helper bundle in the app, the operator
never takes a `desktopCapturer` frame in the helper's place, since a black or stale picture would
reach the model as if it were the screen. What the chat and `computer_screen` say instead:

- Screen Recording missing for the helper: *macOS: switch on nanoMuse Computer Use under
  System Settings → Privacy & Security → Screen Recording. The helper restarts by itself; the
  app does not need to.* (the `403`; Settings → Computer use says the same).
- ScreenCaptureKit failed with the grant in place: *no screenshot: nanoMuse Computer Use
  could not take the picture: ScreenCaptureKit userDeclined (-3801): …*, the
  SCK error by name and code, followed by the system's text (`noDisplayList`,
  `failedToStart`, `internalError`, …; a reader can look the code up).
- The helper did not start (quarantine kept, no port, App Translocation): *no screenshot:
  nanoMuse Computer Use did not start (…)* with the reason the `helper:` log lines give;
  Settings → Computer use shows the same reason as *not available*.

The pre-0.1.38 `desktopCapturer` path remains only for a build without the helper bundle
(below).

**Checking it on a Mac.** `~/.nanomuse/desktop/desktop.log` has the chain:

- `helper: nanoMuse Computer Use <version> (pid …) at http://127.0.0.1:… — screen granted,
  accessibility true, capture ScreenCaptureKit`: the helper is up and, on macOS 14+, says
  which path takes the picture (`CoreGraphics` on 12 and 13).
- `permissions: accessibility=granted screen=granted (nanoMuse Computer Use <version>,
  capture ScreenCaptureKit)`: the grants as the app read them at launch; a `screen=denied`
  here with the switch on in the pane carries ScreenCaptureKit's reason after the version.
- `operator: helper screenshot failed (…) — not falling back to desktopCapturer`: the
  picture failed, the line says why, and the chat got the same words. There is no `using the
  Electron path` any more.

Then choose *Try* next to *Take a test screenshot* in Settings → Computer use. The test screenshot is the helper's picture, or the
error above.

**The quarantine flag.** The disk image you download carries macOS's quarantine flag, and so
does every file copied out of it, the helper included. Opening nanoMuse settles the flag for
nanoMuse (Gatekeeper's dialog, *Open Anyway*) but not for the helper, which LaunchServices
starts as an app of its own. A quarantined, unapproved helper is started from a *translocated*
copy (a read-only mount under `/private/var/folders/…/AppTranslocation/<random>/d/` whose
name changes on every launch), and Gatekeeper's own *could not verify* dialog can come up
for it as well, with the helper never answering. That is what 0.1.38 did: the helper ran (Activity Monitor showed it),
Accessibility could be granted, and no *nanoMuse Computer Use* row ever appeared in the
Screen Recording pane, because tccd had recorded a path that no longer existed. Since 0.1.39
the app removes the flag from the helper before the first launch (`xattr -dr
com.apple.quarantine` on `Contents/Helpers/nanoMuse Computer Use.app`; the log says
`helper: removed the quarantine flag…`), after which the helper starts in place and its rows
stay. This needs the bundle to be writable; your own copy in Applications is. Run from the
disk image or straight from Downloads, nanoMuse itself is translocated, the helper cannot be
fixed and is not started; the log says *move it to the Applications folder and open it
again*, and the hands use the app's own path meanwhile (below).

More to know:

- Screen Recording reaches freshly started processes only; that process is the helper. When
  the switch flips while the app runs, the app restarts the helper by itself (the log says
  `restarting the helper for the new grant`); the *Restart* button on the Permissions page
  restarts the helper too, never the app, and two clicks are one restart. If the helper is
  still starting, the restart waits for that process and replaces it. The button shows
  *Restarting…* until the replacement answers, reports a failed restart, and clears the
  old black-screen notice only after success. A fresh test screenshot checks the grant.
- The picture is the main display, at most 2 Mpx (a 3456×2234 Retina panel comes down to
  1758×1137), coordinates in points. Only the main display is captured and driven. Holding a
  key across actions (`press` / `release`, UI-TARS's names) works since 0.1.39.
- *Window mode* (the hands working inside one application's window) lists the windows
  and takes the window's picture through the helper too (`GET /windows`, `POST /window`;
  ScreenCaptureKit's `SCContentFilter(desktopIndependentWindow:)` on macOS 14+), so the
  helper's Screen Recording row covers it. The events are still posted from the runtime
  (`CGEventPostToPid`), which macOS attributes to **nanoMuse** itself: window mode needs
  the *nanoMuse* row in the Accessibility pane on top of the helper's two, and falls back to
  the whole screen with a notice when it is missing. Without the helper bundle the runtime
  captures windows itself (`CGWindowListCreateImage`; the runtime's log says `window mode:
  the runtime captures windows itself …`) and needs the *nanoMuse* Screen Recording row as
  well. Settings → Computer use says whether window mode is available.
- macOS 15 and later asks again from time to time whether an app that captures the screen
  without the system's picker may go on; answer *Allow* for nanoMuse Computer Use.
- To start the permission flow over: `tccutil reset ScreenCapture
  io.github.nanomuse.desktop.computer-use; tccutil reset Accessibility
  io.github.nanomuse.desktop.computer-use`, then Settings → Computer use → Permissions again.
  A grant left on *nanoMuse Desktop* / *nanoMuse* from an earlier version is used by window
  mode only (above) and can otherwise be switched off.

Without the helper bundle (a build without it, a development run before `build.sh`) the
app works as before 0.1.38: the grants are nanoMuse Desktop's own
(`io.github.nanomuse.desktop`), read through `@computer-use/node-mac-permissions` and
`@computer-use/mac-screen-capture-permissions`, the picture comes from `desktopCapturer`
and the input from `@computer-use/nut-js`, and a Screen Recording grant needs the app
restarted (*Restart now*). A bundle that is there but did not start (the log's `helper:`
lines say why) is not that case: the hands refuse with the reason until it starts, rather
than moving to the app's own grants that nobody switched on. The Permissions page names
whichever is in use.

macOS checks a grant against the helper’s code signature. For distribution, use a stable
Developer ID and bundle identifier. For local ad-hoc builds, the code hash matters.
The helper has its own version (`COMPUTER_USE_VERSION`) and a checked-in icon. Generating
an icon for every package can change embedded timestamps and invalidate an otherwise
unchanged grant. Run `bash harness/desktop/mac/computer-use/Tests/BuildIdentity.sh` on a
Mac to compare two builds from the same checkout across desktop version changes.
Changing Swift code, source paths, architecture, toolchain, icon or the helper version can
still require fresh consent.

## macOS signing

`scripts/desktop-app/package-mac.sh x64` packages `dist/mac`, and `arm64` packages
`dist/mac-arm64`, even when both builds are present. A missing or ambiguous bundle,
a failed inner Mach-O signature, or a failed app, helper or disk-image verification
stops packaging with an error.

The runtime staging step preserves PyInstaller's relative framework and library links.
This keeps the framework layout intact when the app is copied and signed.

Without an Apple developer certificate the bundle is ad-hoc signed and macOS asks once.
With the repository secrets `MAC_CERT_P12_BASE64`, `MAC_CERT_PASSWORD`,
`APP_STORE_CONNECT_KEY_ID`, `APP_STORE_CONNECT_ISSUER_ID`, `APP_STORE_CONNECT_KEY_P8` and
(optionally) `APPLE_TEAM_ID`, `scripts/desktop-app/package-mac.sh` signs with the
Developer ID Application certificate under the hardened runtime
(`harness/desktop/resources/entitlements.mac.plist`), notarizes with notarytool and
staples. The certificate is exported from Keychain Access as a `.p12` and base64-encoded;
the App Store Connect key is the `.p8`'s text.

The helper, *nanoMuse Computer Use.app*, is built on the macOS runner by
`harness/desktop/mac/computer-use/build.sh` (plain `swiftc`, arm64 and x86_64 joined with
`lipo`, deployment target macOS 12.3, the first with ScreenCaptureKit, which the binary
links; the SCK capture runs on 14+, CoreGraphics before) before electron-builder copies it into
`Contents/Helpers` (`mac.extraFiles` in `electron-builder.yml`). `package-mac.sh` signs it
first, as a bundle of its own (same identity, hardened runtime, its own identifier
`io.github.nanomuse.desktop.computer-use`, none of the app's entitlements) and then the
outer app. A local macOS build wants `build.sh` run before `npm run dist:dir`; without it
electron-builder only warns that the source is missing and the app ships without the
helper, on the pre-0.1.38 path. A Swift warning in the helper fails `build.sh`, as a
warning in the iOS app fails its build: the helper is nanoMuse code.

## Linux notes

- **The `.deb` is the one to prefer** (Debian, Ubuntu and their derivatives): it installs
  `/opt/nanoMuse/nanomuse-desktop`, the icon set and the desktop entry, and the launcher
  finds it. `sudo apt install ./nanoMuse-Desktop-<version>-linux-x64.deb` on x64, or
  `sudo apt install ./nanoMuse-Desktop-<version>-linux-arm64.deb` on ARM64 Linux (such as
  Raspberry Pi OS, Ubuntu ARM64, or Debian ARM64). On Linux arm64, screen operation falls
  back to the bundled Python runtime's X11 `pyautogui`/`xdotool` and `mss` driver because
  `@computer-use/nut-js` ships x64 Linux prebuilds only.
- **The AppImage needs FUSE.** It mounts itself at start; when the machine has no
  `libfuse2`, or `fusermount` is not permitted (containers, some corporate images; the log
  says `fusermount: mount failed: Operation not permitted` / `Cannot mount AppImage, please
  check your FUSE setup`), place the AppImage in a folder for this version. In that folder,
  run `./nanoMuse-Desktop-<version>-linux-x64.AppImage --appimage-extract` once. Launch
  `./squashfs-root/AppRun` each time and keep the folder while the app is open. A second
  launch in temporary extraction mode can remove files still in use by the first window.
  You can also unpack the **`.tar.gz`** and run `./nanomuse-desktop` from its folder.
- **The icon does nothing.** The app allows one instance at a time: a click on the launcher
  while a copy is already running tells *that* copy to show its window. Up to 0.1.36 a copy
  whose window had been closed stayed alive for the tray and did not answer; the click
  looked dead. Since 0.1.37 the running copy opens its window again on the click; a copy
  from before that is still in the tray: quit it there (*Quit*), or
  `pkill -f /opt/nanoMuse/nanomuse-desktop`, and click again. Closing the window keeps the
  app in the tray only while the menu-bar switch (Settings → General → App behavior) is on;
  with it off, closing the window quits. **Ctrl+Q** quits from the window either way (Help →
  Quit; the menu bar shows on Alt).
- **No tray icon on Ubuntu 20.04.** GNOME 3.36's appindicator extension (v33) does not take
  the registration Electron 44 sends (a bus name with an object path appended), so the icon
  falls back to an XEmbed tray GNOME Shell does not show: the app is in the tray, invisibly.
  Ubuntu 22.04 and newer show it. On 20.04 use Ctrl+Q, or switch the menu-bar option off so
  that closing the window quits.
- **Pictures go through WebAssembly.** The harness reads and resizes pictures (what the
  model is shown, the hands' screenshots) with sharp, whose native build carries its own
  GLib; Electron's Linux binary links the system's GLib and leaks its symbols into the same
  process (electron/electron#46323), which printed `GLib-GObject-CRITICAL` on every picture
  and, on some systems, ended the harness with a SIGSEGV on the first picture it decoded, so
  a *read image* call got no answer and the turn was lost. The Linux package therefore ships
  sharp's WebAssembly build and not the native one; a picture takes about twice as long
  (some 50 ms for a 2560×1440 screenshot) and nothing else changes. A copy from 1.0.1 or
  earlier can be fixed by hand: in `resources/dsh/node_modules` run
  `npm install @img/sharp-wasm32@0.35.5` and delete `@img/sharp-linux-x64` and
  `@img/sharp-libvips-linux-x64`; sharp then loads the WebAssembly build.
- **Wayland.** The hands drive the mouse and read the screen through X11; on a Wayland
  session they say so and stay off (Settings → Computer use's *Take a test shot* and the
  first "what is on my screen?" both answer *the hands are off on this computer: Wayland
  session: … Log in with Xorg …*), and the runtime does not try `xdotool` or `pyautogui`
  behind the app's back (under XWayland they would start and move nothing you can see).
  Choose *Ubuntu on Xorg* on the login screen. The session type is read from
  `XDG_SESSION_TYPE`; a Wayland compositor started by hand shows as `WAYLAND_DISPLAY`
  without a `DISPLAY`, which counts too.
- **Hands on this computer** (X11). Nothing to grant: the app's own operator moves the
  pointer and types through libnut (XTEST) and takes the picture through Electron's
  capturer, and the runtime's `nanomuse mcp` reaches it over loopback; no `xdotool`,
  `pyautogui` or `mss` is needed, and none is used while the app's operator answers. The
  pointer moves on the X display the app was started on (`DISPLAY`), in root pixels: on a
  HiDPI desktop that is the logical size × the scale factor (a 1920×1080 scale-2 display is
  3840×2160 to the hands), and the picture the model sees is that root scaled down to at
  most 1600 wide and 2 Mpx. The frame the app draws around the screen while the hands work
  (the glow, a light breathing along the four edges) takes no clicks: it steps aside for every pointer action (hidden before the
  pointer moves, back right after with the marker where the click landed, so it blinks for
  about 150 ms per click), and its X11 input region, which Chromium clears whenever the
  window's bounds change, is set again after every such change; should a click ever reach
  the glow anyway, the app sets the region again on the spot and writes one line to the
  log (`glow: the pointer reached the glow …`). Repeated changes to the glow bounds keep
  pending actions waiting for the latest input-region repair instead of leaving an older
  wait unresolved. Closing the glow releases those waits. Typing and keys do not move the
  pointer, so the glow stays up for them and focus is untouched. A window manager is needed for a
  sensible picture (without one Electron's capturer can return a black frame; the runtime
  then falls back to its own capture). Steps that act on your behalf (Enter, a submit, heavy shortcuts, clicks on words
  from the sensitive list) wait for the card in the chat or on the capsule; *Allow once*
  runs the step, *Always in this chat* keeps the hands going in that app in this chat only,
  *Always in this task* (offered in its place while a scheduled task runs) keeps them going
  in that app only when that task runs, so the task stops asking while the same chat typed
  by hand still asks, and
  *Always in <app>* keeps them going in that app in every chat, until you revoke any of them
  under Settings → Permissions. While a scheduled task runs, its cards also go to the
  account's phones, since nobody may be at the computer: the phone offers *Allow once*,
  *Always in this task* and *Deny*, the first answer anywhere decides, and the others close
  ([hub.md](hub.md#a-computer-s-own-cards-on-the-phone)). Text outside ASCII is typed through the clipboard
  (`xclip`/`xsel` are not needed; Electron's clipboard is used) and Ctrl+V; the previous
  clipboard content is put back afterwards.
- The log is `~/.nanomuse/desktop/desktop.log` (each operator action is a line, `operator:
  click at 1249,1096`); the launcher's side is in `journalctl --user -n 200`.
