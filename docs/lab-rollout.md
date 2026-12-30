# The lab instance on this machine: the plan and the dry-run sheet

**Nothing here has been done.** This is the paper version of putting a lab
instance on this machine. No directory has been created, no clone has been made,
no process has been started, and the daily installation has not been touched.

The last line is the point of this sheet: it waits for the person to say yes to
one thing, and until then nothing happens.

## What would be created

```
~/nanomuse-lab/
  code/                     the lab's own clone
    .git/                   its own object store and history
    nanomuse/               the runtime, its own copy
  data/                     the lab's data directory (data_dir)
    config.toml             the lab's configuration
    vault.enc               the lab's vault
    vault.key               the lab's key
    memory.db               the lab's memories
    goals.db
    reminders.db
    triggers.db
    scheduled-deliveries.db
    audit.jsonl             the lab's audit log
    sessions/               the lab's conversations
    threads/
    contacts/
    skills/
    agents/
    lab.json                the unlock switch, when it is unlocked
    server_token            the lab's own server token
    app-settings.json       the lab's models, connectors, MCP servers
  workspace/                the lab's workspace
  run/                      the pid file and the logs
    lab.pid
    lab.log
```

The lab root sits next to the daily instance's data directory, not inside it, so
that the two are visibly two things.

## Where the clone comes from

`origin`, the personal fork: `git@github.com:yilin990/nanoMuse.git`.

Not `upstream` (`nano-muse/nanoMuse`), so that the lab carries the fork's
commits and not the ones upstream has. The clone gets both remotes: `origin`
points at the fork, and `upstream` is added afterwards so that the lab can fetch
upstream's history when it wants it. The daily checkout is not touched by
either.

The clone is a full clone, not a shallow one: the lab's branch has to be able to
carry work, and a shallow clone cannot push a branch that has no history behind
it.

**The clone's dependencies.** The lab needs its own virtual environment. A
`uv venv` inside `~/nanomuse-lab/code/.venv`, so that the lab's packages are
the lab's. Installing them is part of the sheet and not part of this round.

## The port and the token

| | daily instance | lab instance |
|---|---|---|
| port | 8787 | **8788** |
| token | `~/.nanomuse/server_token` | `~/nanomuse-lab/data/server_token` |
| host | 127.0.0.1 | 127.0.0.1 |

The token is generated into the data directory when the server starts and is not
copied from anywhere. The lab listens on the loopback only, so nothing on the
network can reach it.

The port is in the lab's `config.toml`, under `[server]`. 8788 is chosen because
8787 is the daily one and the two must not collide; nothing else in the
installation is on 8788.

## The environment

Two variables, always together:

```
NANOMUSE_DATA_DIR=/Users/you/nanomuse-lab/data
NANOMUSE_CONFIG=/Users/you/nanomuse-lab/data/config.toml
```

Both are needed. `NANOMUSE_DATA_DIR` alone would let the lab find
`~/.nanomuse/config.toml`, which names the daily data directory, and the lab
would end up reading and writing the daily installation's files. The launcher
sets both or neither; the boundary refuses an environment that has only one of
them.

The daily instance's own variables are not inherited. `NANOMUSE_OPERATOR_URL`
and `NANOMUSE_OPERATOR_TOKEN` are the desktop shell's hands, and the lab does not
get them: the lab has no hands until somebody gives it its own.

## The configuration

`~/nanomuse-lab/data/config.toml`, written by the sheet, not copied from the
daily one:

```toml
data_dir = "/Users/you/nanomuse-lab/data"

[agent]
workspace = "/Users/you/nanomuse-lab/workspace"

[server]
port = 8788
host = "127.0.0.1"
auth = true

[sentinel]
mode = "ask"
```

**Every path in it points inside the lab.** The boundary checks all of them
before the lab starts, and refuses the file otherwise: `data_dir`,
`agent.workspace`, `agent.extra_roots`, `sentinel.audit_file` and `skills.dir`.

`sentinel.mode` starts at `ask`, the same as the daily instance's. Unlocking the
lab does not change this file. What it changes is the lab's switch.

**The model.** The lab's `config.toml` names a model and an API key the way the
daily one does. The key is read from the environment, never written into the
file, and the lab's key is its own. **This sheet does not set one up**: a lab
with no model configured is still a lab, and a lab with the daily instance's
credentials pasted into it is not.

## The logs and the pid file

`nanomuse serve` writes to its standard output and standard error. The launcher
redirects both into `~/nanomuse-lab/run/lab.log`, appending, so that a restart
does not lose the previous run's output.

The pid of the lab's server goes into `~/nanomuse-lab/run/lab.pid`. The launcher
writes it after the server has started, and `nanomuse lab lock` does not stop
anything: stopping is a separate, explicit act, and it reads the pid file to
find the process.

Nothing is written to the daily instance's `logs/` directory.

## What it would read, item by item

This is the part that matters, so each one is checked separately. "Daily" means
`~/.nanomuse`.

| What | Where the lab looks | Does it reach the daily one? |
|---|---|---|
| memories | `~/nanomuse-lab/data/memory.db` | **No.** A different file. The lab's `memory.db` starts empty; the daily `memory.db` is never opened. |
| goals, reminders, triggers | the lab's own `goals.db`, `reminders.db`, `triggers.db` | **No.** Same reason. |
| the vault | `~/nanomuse-lab/data/vault.enc` and `vault.key` | **No.** `vault_file` is a property of the data directory, not a setting, so a configuration file cannot name a different vault. The lab's vault is a separate file with a separate key. |
| conversations | `~/nanomuse-lab/data/sessions` and `threads` | **No.** The lab's own directory. Nothing copies the daily sessions across. |
| the workspace | `~/nanomuse-lab/workspace` | **No.** Set explicitly in the lab's configuration. It is not left to the default, because the default is the current directory's `workspace` when there is one, and the desktop shell starts the runtime with the home directory as the current directory. Left alone, the lab would write into the daily workspace. |
| the audit log | `~/nanomuse-lab/data/audit.jsonl` | **No.** The default follows the data directory; the configuration does not point it anywhere else. |
| the skills | `~/nanomuse-lab/data/skills` | **No.** The daily installation's own skills are not on the lab's path. |
| the contacts | `~/nanomuse-lab/data/contacts` | **No.** |
| the model credentials | the lab's own environment | **No.** Not the daily one's. |
| the daily configuration | not read | **No.** `NANOMUSE_CONFIG` points at the lab's own file. |

**And the other way round.** The daily instance is not changed by any of this:
its data directory is not written, its configuration is not read by the lab, its
sessions are not touched, and the lab's own files are all outside it.

**Two checks that back this up.** The lab's boundary refuses any path in the
daily data directory and any path in the home directory, whatever the switch
says. And the configuration check refuses a file that names the daily data
directory, the daily workspace, an extra root in the home directory or the
daily audit log.

## The way back

**What gets deleted.** `~/nanomuse-lab`, and nothing else. Inside it: the clone
with its own `.git`, the data directory with the lab's memories, the lab's vault
and its key, the lab's conversations, the lab's workspace and the lab's logs.

**What does not.** `~/.nanomuse` is not inside the lab root, so deleting the lab
cannot touch it. The daily installation's own clone, its own data, its own
workspace and its own server are all outside.

**What cannot be deleted by this.** The lab's branch, if it carries work that
matters, has to be pushed to the fork before the clone is removed. A branch that
was never pushed exists only on that disk. The sheet says so before the clone is
made, so it is not a surprise later.

**The two ways back are separate.** `nanomuse lab lock` takes the unlock back
and leaves everything else. Deleting the root throws everything away. They are
not the same act and the sheet does not do either of them.

## The risks

**1. The unlock rule refuses this lab.** The rule from the last round: a lab may
only be unlocked where it can be thrown away, which today means a temporary
directory. `~/nanomuse-lab` is not one, so `nanomuse lab unlock --lab-root
~/nanomuse-lab` is refused, with a non-zero exit code, and prints why.

This is not an oversight to be worked around quietly. It needs one of:

- **A flag.** `--allow-non-temporary`, refused without it, and it prints that
  the lab is not in a temporary directory. The default stays the safe one.
- **A different rule.** The condition becomes "a directory the person named
  explicitly", with the temporary-directory check as the default rather than
  the rule.

The flag is the smaller change and keeps the default safe. **This sheet does not
decide it; it asks.**

**2. The clone is a copy of the whole repository.** It costs disk, and it is a
second place where the code exists. The lab's branch and the daily branch can
drift apart, and only the person knows which one a change is on.

**3. The lab needs its own virtual environment.** A second `uv venv`, a second
set of packages, a second place to update them. Without it the lab would run
against the daily environment, which is the thing this whole design avoids.

**4. A model key has to be arranged separately.** The lab cannot use the daily
instance's key, and it should not. Until there is one, the lab runs but does not
talk to a model.

**5. The lab's port can be taken.** 8788 is chosen because it is free today. If
something else is on it, the lab's server will say so when it starts, and the
port in the configuration is changed.

**6. The desktop shell does not know about the lab.** The shell starts the
runtime with its own environment. The lab is started by its own command, not by
the desktop app, so the lab has no hands and no phone connections. That is the
intent, but it means the lab is not reachable from the GUI.

**7. The first run of the lab is the first time the boundaries are tested against
a real process.** Everything so far has been checked by looking at what the code
says. The first `nanomuse serve` in the lab is the first time the runtime, the
Sentinel and the tools run inside those boundaries.

## The sheet

Nothing in this section has been run. Each step says what it does, what it
writes, and how to undo it.

| # | Step | Command | Writes | Undo |
|---|---|---|---|---|
| 1 | Make the root | `mkdir -p ~/nanomuse-lab/{code,data,workspace,run}` | four empty directories | `rm -rf ~/nanomuse-lab` |
| 2 | Clone | `git clone git@github.com:yilin990/nanoMuse.git ~/nanomuse-lab/code` | the clone | `rm -rf ~/nanomuse-lab/code` |
| 3 | Name the upstream | `git -C ~/nanomuse-lab/code remote add upstream https://github.com/nano-muse/nanoMuse.git` | one line in the clone's config | `rm -rf ~/nanomuse-lab/code` |
| 4 | The virtual environment | `cd ~/nanomuse-lab/code && uv venv && uv pip install -e ".[dev]"` | `~/nanomuse-lab/code/.venv` | `rm -rf ~/nanomuse-lab/code` |
| 5 | The configuration | write `~/nanomuse-lab/data/config.toml` as above | one file | `rm ~/nanomuse-lab/data/config.toml` |
| 6 | Check it | `nanomuse lab status --lab-root ~/nanomuse-lab` | nothing | nothing to undo |
| 7 | The environment check | `NANOMUSE_DATA_DIR=... NANOMUSE_CONFIG=... nanomuse lab status --lab-root ~/nanomuse-lab` | nothing | nothing to undo |
| 8 | Unlock | **blocked by the rule in risk 1**, see above | `data/lab.json` | `nanomuse lab lock` |
| 9 | The server | `NANOMUSE_DATA_DIR=... NANOMUSE_CONFIG=... nanomuse serve` with the output redirected into `run/lab.log` | the lab's data, the log, the pid | stop the process, `rm -rf ~/nanomuse-lab` |
| 10 | The model | arrange a key for the lab | the environment, not a file | unset the variable |

**Steps 1 through 7 are harmless**: empty directories, a clone, a virtual
environment, one configuration file, and two commands that only print. Step 8
needs the decision in risk 1. Step 9 starts a process, which this sheet does
not do. Step 10 needs a key, which this sheet does not have.

## What is waiting for the person

**Right now this sheet waits for one decision: the creation of
`~/nanomuse-lab` and the clone of the fork into it, with nothing started.**

That means:

- `mkdir -p ~/nanomuse-lab/{code,data,workspace,run}`
- `git clone git@github.com:yilin990/nanoMuse.git ~/nanomuse-lab/code`
- the upstream remote, the virtual environment and the configuration file

and **no process is started, no port is opened, no unlock happens, and the daily
installation is not read or written.**

Risk 1 needs an answer at the same time, because step 8 is blocked until it is
answered.

Nothing above has been executed. The lab root does not exist, the clone has not
been made, and `~/.nanomuse` is exactly as it was.
