# Account isolation

Keeping one person's assistant from answering for another.

This page is the plan for the second half of the account work. The first half is
done: the grant is looked up per account ([entitlements.md](entitlements.md)) and it
follows the sign-in. What is left is everything else that belongs to a person.

**Nothing here is written yet.** This is the design, the migration and the way back.
The code comes after the plan is agreed.

## Why per account and not per installation

A runtime on one machine can be signed in by more than one person. The relay knows
who; the desktop app is one program. So the question is not whether one machine
serves several people — it does — but where each person's things are kept.

Today they are all in one directory. `memory.db`, `goals.db`, `reminders.db`,
`triggers.db`, `scheduled-deliveries.db`, `approvals.json`, `vault.enc`, `vault.key`,
`audit.jsonl`, the session files, the workspace and the assistant's own notes all sit
side by side in `<data dir>`. Sign in as somebody else and you inherit all of it.

The rule this page proposes is one line:

> Everything that belongs to a person goes in that person's directory. Everything
> that belongs to the installation stays where it is.

## The layout

```
<data dir>/                          the installation
  app-settings.json                  the installation's settings: models, connectors, MCP servers
  config.toml                        the installation's configuration
  server_token                       the app server's own password
  push-vapid.json                    this machine's push key
  push-subscriptions.json            this machine's push subscriptions
  logs/                              logs
  desktop/                           the desktop shell's state
  accounts/
    local/                           nobody signed in
      memory.db  goals.db  reminders.db  triggers.db
      scheduled-deliveries.db
      approvals.json
      vault.enc  vault.key
      audit.jsonl
      identity.md  recent.md  inbox.md  inbox.cursor
      profile.json  feed_posts.json  sync.json  firstrun.json
      sessions/  threads/  workspace/  contacts/  skills/  agents/
    <digest>/                        signed in as an account
      ...the same list...
```

`<digest>` is `sha256(account id)[:32]`, the same digest the grant uses. The account
id comes from the relay and is opaque; it is not the phone number or the address.

**Nothing moves out of `<data dir>` itself.** `app-settings.json` and `server_token`
are read by code that knows only `data_dir`, and a configuration that followed the
account would mean a second model picker and a second token per person on one
machine. The installation is one installation.

**`accounts/local` is the account nobody signed in as.** One rule beats two: a
runtime never has to ask "am I signed in or not?" before it knows where to write.
That question is the place a stray write goes to the wrong person.

## The five things that must not be shared

Most of the files above are obvious. These five are the ones that carry harm:

| What | Why it must not be shared |
|---|---|
| `vault.enc`, `vault.key` | the credentials: the API keys, the passwords, the tokens. Sharing them shares the accounts behind them |
| `approvals.json` | "I said yes to this" is one person's decision. Another person must be asked again |
| `memory.db` | what the assistant remembers about a person is the most private thing here |
| `identity.md`, `recent.md` | the assistant's own name, look and voice. Two people sharing one assistant is the thing to avoid |
| `audit.jsonl` | the record of what was done and under whose name |

The audit log is the odd one: it is a record of the installation, not of the
person. But an entry says who did what, and "who" is the account. It goes with the
account, and an administrator reads the directory.

## What changes in the code

One thing: where the paths come from.

Today every one of those paths is a property on `Settings` that derives from
`data_dir` (`settings.memory_db`, `settings.goals_db`, `settings.vault_file` and so
on), and `NanoMuseApp.__init__` opens them. The change is to give `Settings` a second
root — the account directory — and to have those properties derive from it instead.

That is deliberately a small change, and deliberately not a schema change. The
alternative is an `owner` column on every table and a `where owner = ?` on every
query. One forgotten clause in one query is one person's memory in another person's
list, and the query that is forgotten is the one nobody re-reads. A directory per
person cannot be forgotten: the path is wrong or it is right.

**The switch is the sign-in.** When the relay's account id arrives, the runtime
points at `accounts/<digest>`; when nobody is signed in, it points at
`accounts/local`.

**What that costs.** The stores are opened once, in `NanoMuseApp.__init__`. Moving
to another directory means opening them again, and the running agent may hold the
old ones. Two consequences, both honest:

1. A run already in flight when the sign-in happens keeps writing to the directory it
   started in. Its writes are not lost; they land in `accounts/local` (or the old
   account's directory), not in the new one. The next run reads the new one.
2. Opening a store again must not lose what was written to the old one. A SQLite
   file that is still open has its writes in the file itself (the default journal
   mode is not WAL), so closing the connection is enough; the backup API is used
   anyway, because it is the only way to copy a database that is being written to
   and still get a consistent copy.

**The workspace stays.** It holds a person's work: the files they asked the
assistant to make. It is on the account's side of the line, but moving it means a
running process loses its working directory, and a person working in a file does not
want the file to move underneath them. The workspace stays where it is.

That is a decision, not an oversight, and it is the one place where a person's data
is shared between accounts. It is also the only thing on this list that a person
might notice and want changed later.

## The migration

**A tool, not a startup step.** A migration that runs by itself, while the runtime
is running, is a migration that can half-happen.

**It happens once.** The installation's data is copied to `accounts/local` a single
time, by hand, and a marker file (`.account-migration`) records that it happened.
After that the runtime reads from `accounts/local` and the root is no longer where
its data is. There is no second migration, and nothing runs at startup.

The tool is a command:

```
nanomuse migrate account --to <digest>      # copy this installation's data to an account
nanomuse migrate account --from <digest>     # copy it back
nanomuse migrate account --list              # what is there, and where
nanomuse migrate account --to local --dry-run  # say what would be copied
```

`--data-dir` says which installation to work on, and it is required: there is no
default, because a migration that guessed which installation to rearrange could
rearrange the wrong one. `--yes` skips the question.

**A real installation's data directory is refused.** Pointing the command at the
default data directory, at the home directory, or at anything under the default
data directory, stops it before anything is written, and the exit code is 1.
Reading is still allowed: saying what is there is not the same as moving it.
`--allow-real` says out loud that the real directory is meant, and is the only way
through.

It copies, it does not move. The source stays exactly where it was, so the way back
is the same command with the other flag. Nothing is deleted, ever, by this tool.

What it copies, and how:

| File | How |
|---|---|
| the four `.db` files and `scheduled-deliveries.db` | SQLite's backup API, into a fresh file. A plain copy of a database that is open can tear |
| `approvals.json`, `audit.jsonl`, the `.md` and `.json` files | copied as bytes |
| `vault.enc` | copied as bytes |
| `vault.key` | copied as bytes, and the mode is set back to 0600 afterwards. A key that anyone on the machine can read is a key that is not protecting anything |
| `sessions/`, `threads/`, `workspace/`, `contacts/`, `skills/`, `agents/` | copied file by file |

What it does **not** copy, and why:

- `app-settings.json`, `config.toml`, `server_token`, `push-*`, `logs/`, `desktop/`
  — the installation's, and they stay.
- `data_dir` root files that are not the runtime's: scripts and logs someone put
  there. The tool copies what it knows about and leaves the rest alone.

**Before it copies, it says what it will do.** The tool prints the file list and the
sizes, and asks. A person who did not expect their credential store to move can say
no.

**After it copies, it checks.** The tool reads back what it wrote: the row count of
each database, the number of entries in the approvals file, the number of audit
lines, and a decrypt of the vault's first entry. If any of them differ from the
source, the copy is reported as failed and the destination is left in place for
inspection. It never reports success it has not measured.

**Measured on a real installation** (this machine's `~/.nanomuse`, 5 databases, a
4.3 MB audit log and a two-entry vault), copying into a scratch directory:

| What | Size | Time | Check |
|---|---|---|---|
| `memory.db` | 68 KB | 3 ms | 6 memories, 4 vectors — counts match |
| `goals.db` | 20 KB | 2 ms | 1 goal, 6 steps — counts match |
| `reminders.db` | 12 KB | 1 ms | 0 reminders — counts match |
| `triggers.db` | 28 KB | 2 ms | 0 triggers — counts match |
| `scheduled-deliveries.db` | 100 KB | 2 ms | 21 deliveries — counts match |
| `audit.jsonl` | 4.3 MB | 7 ms | 4403 lines before and after |
| `approvals.json` | 2.8 KB | — | 18 grants, structure `{version, grants}` |
| `vault.enc` + `vault.key` | 420 B | — | decrypts; key mode 0600 preserved |

The whole copy is well under a second. Nothing here is slow, which is the main
reason to copy rather than to move and to check afterwards rather than to trust.

**And the way back was measured the same way.** The copy was made, the memories in
the installation's copy of `memory.db` were overwritten with a marker string, and
the restore was run. Afterwards none of the six memories held the marker and the
real content was back; the backup the restore made held the six marked ones, so the
overwrite can itself be undone. The restore passed the same eight checks.

**Twice is fine.** Running it again over an existing destination copies over it and
re-checks. It is idempotent, and it says how much it overwrote.

**Not at sign-in.** The runtime does not move anyone's data while they are signing
in. It says the data is in the installation's directory, and it says how to move it.
A person signing in on a phone does not want their desktop's memory database
shuffled underneath them.

## The way back

Three levels, smallest first.

**One file.** If a copy went wrong, delete the copy. The source is untouched.

**The whole migration.** `nanomuse migrate account --from <digest>` copies it back.
The account directory stays until a person deletes it by hand; the tool does not
delete directories, because a directory may hold a run nobody has thought about yet.

**The code.** The previous release reads `<data dir>/memory.db` and the rest, exactly
as before. Because the migration copied rather than moved, the old paths still hold
the old data. Rolling the code back and starting it again shows the person their
memories again.

**The split that a rollback leaves behind.** After a migration, a run writes to
`accounts/<digest>`; if the code is then rolled back, that run writes to `<data dir>`
again. The two diverge. This is why the tool keeps the source: rolling back means
copying the account's data back over the installation's, not just checking out an
older commit.

## What is not in this plan

**The relay.** The account id the plan uses is what the relay already hands out in
`/v1/me`. Nothing about the relay's protocol has to change.

**The plan for subscription.** That is the grant, and the grant is done
([entitlements.md](entitlements.md)).

**The platform's actions.** A separate thread.

**One runtime serving many people at once.** This plan is per account on one
installation: the directory is per account, but the process is not. The process is
one person's process, and the directory is where their things live. Running one
process for many accounts is the later step, and it needs the same separation with
the process shared — the same rule, one level up.
