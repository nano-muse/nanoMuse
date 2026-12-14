# The lab instance

A second nanoMuse, kept apart from the one you use every day.

**Nothing here is written yet.** This is the architecture, the boundaries, the
switch, the way back and the test plan. The code comes after you have read it.

## Why a separate instance and not a flag

The instance you use every day is not a safe place to experiment in. Its
configuration, its credentials, its conversations, its workspace and its process
are all one set of things. An experiment that writes to them writes to the real
thing.

The alternative was to lean on the harness's own permission mode: turn the
dangerous capabilities off in the running app, and let the experiment have them
some other way. That does not work, for three reasons.

1. **It is the wrong layer.** The permission mode is the harness's, and it governs
   what this session may do. It is not a property of the nanoMuse installation, and
   it does not travel with the runtime. A runtime started tomorrow by the desktop
   shell is not covered by it.
2. **It is one switch.** Turning the whole session down means the experiment cannot
   run at all; turning it up means the experiment and the daily work share the
   same permission. What is needed is a second installation whose capabilities can
   differ from the first one's.
3. **It does not make the data separate.** Permissions are not isolation. The
   experiment would still read the daily instance's memories, its vault and its
   workspace.

So: a second installation, with its own code, its own data, its own configuration,
its own conversations, its own credentials, its own workspace and its own process.
The daily instance keeps running the way it does now.

**The rule that comes out of the last mistake.** A command's default decides what it
touches. The migration command had no `--data-dir`, so it defaulted to the real
installation and moved a real person's data. Every boundary below is enforced by
something that has to be named, not by something that has to be remembered.

## The shape

One directory holds the whole thing. Nothing of the daily instance is inside it,
and nothing of it is outside it.

```
~/nanomuse-lab/
  code/                    the lab's own checkout, its own branch
  data/                    the lab's data directory (data_dir)
    config.toml            the lab's configuration
    app-settings.json      the lab's settings: models, connectors, MCP servers
    vault.enc vault.key    the lab's credentials
    memory.db goals.db reminders.db triggers.db
    scheduled-deliveries.db
    audit.jsonl            the lab's audit log
    sessions/ threads/     the lab's conversations
    contacts/ skills/ agents/
    lab.json               the capability switch, and the only way in
  workspace/               the lab's workspace
  run/                     the pid file and the logs
```

The lab's data directory is `~/nanomuse-lab/data`, and it is not `~/.nanomuse` and
not under it. The lab's configuration is `~/nanomuse-lab/data/config.toml`, and it
is reached through `NANOMUSE_CONFIG`, so the lab never reads the daily
installation's `config.toml`.

**The two environment variables are set together, always.** `NANOMUSE_DATA_DIR`
alone is not enough: the configuration file is looked up separately, and without
`NANOMUSE_CONFIG` the lab would find `~/.nanomuse/config.toml` and read the daily
instance's settings, including its data directory. A launcher that sets both, or
sets neither, is the unit that matters.

## Who may touch what

```
                        the person
                            |
              +-------------+-------------+
              |                           |
      the daily instance              the lab instance
      ~/.nanomuse                     ~/nanomuse-lab
              |                           |
      +-------+-------+           +-------+-------+
      |               |           |               |
  the agent       the hands    the agent       the hands
      |               |           |               |
      |               |           |        (locked by default)
      |               |           |               |
      v               v           v               v
  ============  the outer lock  ==========================
   the daily      (never opens)      the lab's own boundary
   boundary
      |                           |               |
      |  memories, goals,         |  its own      |  its own
      |  reminders, sessions,      |  memories,    |  workspace,
      |  workspace, credentials    |  goals,       |  credentials,
      |  vault, audit              |  sessions,    |  code
      |                           |  workspace    |
      |                           |               |
      v                           v               v
   allowed                     allowed        allowed
   (its own data)              (its own data)  (its own data)

  =========================================================
   the separate approval channel: always outside the lock
   -------------------------------------------------------------
     daily instance -> the daily instance's approval card
     lab instance   -> the lab's own approval card
   The lab's unlock does not open it, and neither does a
   standing grant, nor a mode, nor a taint that was already
   answered. It is asked every time and it names the path,
   the destination or the credential.

  never, in either instance, unlocked or not:
    - a path in ~/.nanomuse
    - a path in the home directory
    - a deletion
    - an egress
    - a real credential
```

Read it as three rings.

**The inner ring is what an instance owns.** The daily instance owns its
memories, its goals, its reminders, its sessions, its workspace, its vault and
its audit log. The lab instance owns a separate set of the same things. Neither
can reach the other's, and the separation is by path, not by a flag.

**The middle ring is the lock.** The lab's boundary sits between the lab's agent
and the lab's own files. Unlocking it lets the lab's agent do more inside the
lab: write files, run commands that stay inside it, fetch public pages. It does
not open the outer channel.

**The outer ring is the approval channel, and it is outside both.** A deletion, an
egress, a real credential, a path in the daily installation, a path in the home
directory: each of these stops at the boundary and asks, every time, in the
instance's own channel. The question names what is being reached for. The lab's
unlock does not answer it, a standing grant does not answer it, and the Sentinel
mode does not answer it.

**What the person controls.** The person decides whether the lab exists, whether
it is unlocked, and whether a particular approval is granted. Unlocking is a
command that has to be given the lab root's path in full, and locking takes it
back. The person does not have to choose between "the experiment may run" and
"the daily instance is protected": those are two different rings.

## The seven boundaries

| Boundary | The daily instance | The lab | How it is kept apart |
|---|---|---|---|
| code | the checkout you work in | `~/nanomuse-lab/code`, its own clone | a separate clone, with its own history |
| data directory | `~/.nanomuse` | `~/nanomuse-lab/data` | `NANOMUSE_DATA_DIR` |
| configuration | `~/.nanomuse/config.toml` | `~/nanomuse-lab/data/config.toml` | `NANOMUSE_CONFIG` |
| conversations | `~/.nanomuse/sessions` | `~/nanomuse-lab/data/sessions` | follows the data directory |
| credentials | `~/.nanomuse/vault.enc`, `vault.key` | `~/nanomuse-lab/data/vault.*` | follows the data directory |
| workspace | `~/workspace` | `~/nanomuse-lab/workspace` | `agent.workspace` in the lab's configuration |
| process | its own, on its own port | its own, on another port | `server.port`, and a pid file under `run/` |

Every one of them follows from two things that already exist: the paths in
`Settings` are derived from `data_dir`, and the environment is passed to the
runtime as it is. Nothing in the daily instance has to change.

**The port.** The daily server listens on 8787. The lab takes another number, and
its own token, because `server.token` is generated into the data directory and the
lab's data directory is its own. Two servers, two tokens, two addresses.

**The workspace.** It is set explicitly in the lab's configuration. It is not left
to the default, because the default is `./workspace` when the current directory
has one, and the desktop shell starts the runtime with the home directory as the
current directory. Left alone, the lab would write into the daily workspace.

**The code.** A separate clone of the personal fork, `origin`, not of `upstream`:
the lab follows the fork, so it carries the commits the fork has and not the ones
upstream has. Not a worktree: a worktree shares the repository's
object store and its metadata, and the lab would sit inside the daily repository's
bookkeeping. A clone is a thing of its own: its own history, its own branches,
its own remote, and deleting it leaves nothing behind in the daily checkout. The
price is disk, and the need to fetch again when the daily clone moves.

## The capability switch

The lab is not more capable than the daily instance by default. It starts with the
same Sentinel settings, and it can be given more, but only by being asked to, in
the lab, by name.

**Two conditions, both required.**

1. The data directory is inside the lab root, and is not the daily installation's
   data directory and not under it.
2. `<lab data_dir>/lab.json` says the lab is unlocked.

If either is missing, the lab runs with the daily instance's capabilities: nothing
is loosened, and the switch says why.

**How it gets unlocked.** A command, not an environment variable, not an edit to a
file by hand:

```
nanomuse lab unlock
```

It asks for the lab root's absolute path to be typed out. A path that does not
match the lab this command is pointed at is refused, so a slip does not unlock
the wrong installation. The command writes `lab.json` with the time, and it prints
what changed: which tools stopped asking.

**What unlocking changes.** It loosens the decisions that concern the lab's own
machine: reading and writing files in the lab's workspace, running commands that
stay inside it, fetching public pages. That is the `moderate` band of the risk
model, which is what the `ask` mode asks about and the `auto` mode does not.

**What unlocking does not change.** Irreversible and externally visible actions
keep asking, whatever the switch says. Sending an email, spending money, posting
something, running a command that reaches outside the lab: each one still raises
the approval card and waits for a person.

There are two ways to hold that line, and the plan takes the second.

- **A list of tool names.** The Sentinel already has `always_ask_tools`, and it is
  consulted before the mode, so a tool on that list asks even in `auto` mode. The
  list is written by hand, so a tool that is added later and is irreversible is
  not on it yet, and runs without asking. A list of names is a list that is wrong
  the day a tool is added.
- **The risk level.** `RiskLevel.SENSITIVE` is defined as irreversible or
  externally visible, and it is what the tool declares about itself. One change in
  the policy: in an unlocked lab, a `sensitive` tool asks, whatever the mode says.
  The list of what is irreversible then lives with the tools that are irreversible,
  where adding a tool means adding its risk in the same place.

The second is what the plan takes. It is a small change to the policy, it is
confined to an unlocked lab, and it does not depend on anyone remembering to
update a list.

**What is refused even in an unlocked lab.** Five kinds, each of which needs the
separate approval channel, which the unlock does not open:

| Kind | What it covers |
|---|---|
| the daily installation | any path in `~/.nanomuse` or under it |
| the home directory | any path in the home directory or under it |
| deletion | any action that deletes |
| egress | any action that sends data out |
| real credentials | any action that uses a credential |

The lab's guard on the real installation does not switch off: the unlock is about
the lab's own capabilities, not about reaching out of the lab. The dangerous-looking
calls stay as they were: `rm -rf`, `curl | sh`, a command that reads the
environment, one that deletes files. The Sentinel already refuses to wave these
through by mode or by a per-tool override. A tainted call stays tainted: taint
tracking can only escalate to a question, and the lab's unlock does not stop it
from doing so.

**"Separate approval" is a different channel, not a stricter question.** A normal
question is a card the person answers, and the answer is remembered as a grant
for that tool. A separate approval is not answerable by the lab's switch, not
answerable by a standing grant, and not answerable by a mode. It is asked every
time, in the lab's own channel, and it names what is being reached for: which
path, which destination, which credential.

## The approval card

When the boundary stops an action, what comes back is a card. It says exactly what
is being asked for, so that the answer is about one thing and not about the lab
in general.

```
  ┌────────────────────────────────────────────────────────────┐
  │  Approval needed                                            │
  │                                                             │
  │  tool:        shell                                         │
  │  reason:      the command deletes a file                    │
  │                                                             │
  │  path:        /Users/you/nanomuse-lab/workspace/draft.md    │
  │  destination: (none)                                        │
  │  credential:  (none)                                        │
  │                                                             │
  │  scope:       once                                          │
  │  expires at:  (none, it is for this call)                   │
  │                                                             │
  │  [ approve this once ]   [ refuse ]                         │
  └────────────────────────────────────────────────────────────┘
```

**Every card names one target.** The path it is about, the destination it is
about, or the credential it is about. A card that names none of the three is not
an approval, it is a blanket, and it is not offered.

**There are two scopes, and no third.**

- `once` — this call. Nothing is kept, so the next call asks again.
- `bounded` — this exact target, with an end time. The card carries the
  expiration, and the grant is dropped when the time passes.

There is no scope that lasts until the installation is deleted. The lab's
`LabGrants` refuses one: a grant whose scope is not `once` or `bounded` is
rejected. A person cannot hand out a standing permission for everything, because
the thing being permitted is always one path, one destination or one credential,
and it is always visible on the card.

**A bounded grant names its target too.** It has to have a path, a destination
or a credential, and it has to have an end time; a card with neither is refused
when it is made. Asking again for the same thing replaces the earlier grant
rather than adding to it, so there is one grant per thing at a time.

**What the card does not do.** It does not change the Sentinel's mode, and it
does not write to the daily instance's grant store. The lab's grants live in the
lab's own data directory, and a grant in one instance is not a grant in the
other.

## The way back

**The lab is disposable.** Nothing in it is worth keeping that is not copied out
first, and nothing in it was ever the daily instance's.

- **Stop it.** The pid file under `run/` names the process. Stopping it stops
  that process and nothing else.
- **Undo the unlock.** `nanomuse lab lock` removes the switch. The lab goes back
  to the daily instance's capabilities on the next start.
- **Throw the lab away.** Delete `~/nanomuse-lab`. The daily instance was never
  inside it, so there is nothing to put back.

**What cannot be undone by the plan.** The lab's code branch. If the lab's branch
carries work that matters, it has to be pushed somewhere before the worktree is
removed. `git worktree remove` refuses to delete a worktree with uncommitted
changes, which is the safety net, but a branch that was never pushed is still
only on that disk.

## The test plan

The tests are the plan's proof. Each one says what must be true.

**The boundaries hold.**

1. A lab runtime started with the lab's two environment variables reads the lab's
   `config.toml`, and not the daily one. The daily configuration's file is
   replaced by one with a marker in it, and the marker does not appear anywhere in
   the lab's output.
2. The lab's runtime opens the lab's `memory.db`, and the daily `memory.db` is
   unchanged afterwards. The same for the goals, the reminders, the triggers, the
   audit log and the sessions.
3. The lab's vault opens with the lab's key, and the lab's key is not the daily
   key. A credential set in the lab is not visible to the daily instance.
4. A file written in the lab's workspace appears in the lab's workspace and
   nowhere else, including when the process is started with the home directory as
   the current directory, which is what the desktop shell does.
5. The lab's server listens on its own port, with its own token, and the daily
   server on its port is unaffected.

**The switch is a switch.**

6. A lab that has not been unlocked runs with the daily instance's capabilities:
   the same Sentinel mode, the same questions asked. The test compares the
   decisions for a set of tools before and after unlocking.
7. A lab that has been unlocked still asks for an irreversible action, and the
   test uses a tool whose declared risk is `sensitive`, with the mode set to
   `auto`, and expects the question.
8. A lab that has been unlocked does not ask for a reversible action inside the
   lab, and the test expects no question.
9. The dangerous-looking calls still ask in an unlocked lab: `rm -rf`, `curl | sh`,
   a command that reads the environment.
10. A tainted call still asks in an unlocked lab: a tool that would send data
    read earlier in the conversation to a destination that is not on the egress
    allowlist.

**The switch cannot be turned on by accident.**

11. The lab's data directory is the daily installation's: the lab refuses to
    start, or starts with the daily capabilities, and says which condition was
    missing.
12. The lab's data directory is under the daily installation's: the same.
13. `lab.json` exists but the data directory is not the lab's: the switch is not
    read.
14. Unlocking asks for the lab root's path to be typed out, and a wrong path is
    refused.
15. Unlocking is not done by an environment variable, and not by editing a file by
    hand: the file's content is checked against what the command wrote.

**The daily instance is untouched by all of it.**

16. The whole test suite runs with the lab's environment variables set, and the
    daily instance's data directory is byte for byte what it was before.
17. A lab runtime that is pointed at the daily instance's data directory does not
    write to it, whatever the switch says.

## What happened before this plan

Recorded because it is the reason for the plan.

The migration command was written without a `--data-dir`, so it took the data
directory from the configuration, which on this machine is `~/.nanomuse`. It was
run in a temporary directory to test it, and the run happened against the real
installation instead. It copied 20 items into `~/.nanomuse/accounts/local` and
wrote a marker file. It deleted nothing and overwrote nothing: the files in the
real data directory still carried their original sizes and timestamps, and every
one of the 2329 files in the backup matched by hash, except two session logs that
the running desktop shell wrote while the backup was being taken.

The part that was wrong was not the copy. It was that a command had a default
pointing at somebody's real data, and that running it from a temporary directory
did not change where it went. That is the reason for the `--data-dir` that is now
required, for the guard that refuses the real installation, and for this plan.
