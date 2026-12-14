# Entitlements

What a runtime may be offered, and who said so.

Two questions live in this runtime, and they are not the same one.

| Question | Answered by | Granularity |
|---|---|---|
| May *this one action* run right now? | [the Sentinel](architecture.md#source-map) — allow, ask, deny | one call, one moment |
| May *this runtime* have this kind of ability at all? | this page — a grant | the whole runtime, whole time |

The Sentinel is a gate on a running agent. Entitlements are the switch above it.

## Why the switch exists

The desktop runtime can drive the machine it runs on: it moves the mouse, types, takes
the screen. That is a fine thing for the person who installed it, and a completely
different thing to hand to a stranger. A runtime that talks to the web, to a relay or
to a phone has no business moving anyone's cursor.

So the abilities are named, and named ones are switched:

| Capability | What it buys | Ordinary account |
|---|---|---|
| `chat` | talking to the model | yes |
| `vision` | looking at a picture the user sent | yes |
| `voice` | speech in and out | yes |
| `search` | finding things on the web | yes |
| `hands` | driving the machine: mouse, keyboard, screen | **no** |
| `files` | the workspace beyond the agent's own notes | **no** |
| `platform` | the actions the host platform lends the assistant | **no** |

The first four are all served from the cloud. An ordinary account's assistant can see,
hear, talk and look things up without the machine it happens to run on ever being
touched.

**A hand is never granted by accident.** Listing `hands` in the capability list is not
enough: the tier has to be `admin` as well. A file that says `standard` cannot reach a
hand even if an operator process happens to be listening.

## Who holds the switch

An administrator, and only an administrator, edits one file:

```
<data dir>/entitlements.json
```

```json
{
  "tier": "admin",
  "capabilities": ["chat", "vision", "voice", "search", "hands", "files", "platform"],
  "source": "admin",
  "plan": "",
  "expires_at": null
}
```

The file is read again whenever it changes, so moving a runtime from `standard` to
`admin` — or back — needs no restart. Nothing in the agent's reach can widen the grant:
the agent has no tool that writes that file.

**No file means an ordinary account.** A runtime with no `entitlements.json` gets the
four cloud abilities and nothing else, so reaching the web never touches a machine by
accident.

One exception, and it exists so that the desktop app keeps working: when the settings
have the hands turned on and there is no grant file yet, an `admin` grant is written
once. From then on the file is the only thing that decides — turning the hands off in
the settings no longer silently changes the tier, and the administrator has one place
to look.

A file that cannot be read, or that cannot be parsed, leaves the ordinary grant in
place. Failing closed matters more here than failing loudly: the file belongs to the
administrator, and they will see it in the log.

## Subscriptions come later

`source` and `plan` exist for the day the switch stops being a file and starts being a
purchase. They are read and reported today and never written.

A subscription tier is nothing but a set of capabilities, and the set is already the
unit this runtime speaks in. So the shape of the answer a billing system will give is
already in place: a plan name, an expiry, and the capabilities the plan carries. The
grant reads such a file today exactly as it will read one written by a subscription
service later.

## The platform's actions

The assistant can do more than talk. It can publish a piece of work on the platform the
user is on, list what they have published, invite someone to an event — the things a
person does *on the platform* rather than in the model.

Those actions live outside this runtime: the platform owns them, their rules, their
permissions and their rate limits. `nanomuse/platform_actions.py` is the seam between
the two, and it is deliberately thin.

The host offers an action when it starts:

```python
from nanomuse.platform_actions import register

register("publish_post", lambda: PublishPostTool(platform=platform))
```

The runtime does nothing with it on its own. A registered action reaches the model
only when the grant carries the `platform` capability. An ordinary account never sees
it in the model's tool list — not hidden behind a refusal, but absent. A model that
cannot see an action does not spend turns being told it may not.

An action may ask for a capability of its own (`register(..., capability="vault")`),
for the ones that should not come with the platform's offer.

## What is not settled here

**One grant per runtime, not per account.** The file lives beside the runtime's own
data and is read by that runtime. Running one runtime for many people — one server,
many accounts — means the grant has to move to the account, and each account's
abilities have to be resolved per request rather than per process. Nothing here
assumes that shape, and nothing here forecloses it either; the grant is already a
value that can be looked up rather than a thing that is read from a path.

**The tier names are a first cut.** `standard` and `admin` say who is holding the
switch. A subscription world will want a third, and probably a fourth, and the names
will change then.

## See also

- [architecture.md](architecture.md) — where the Sentinel sits and how tools are wired
- [device.md](device.md) — the runtime on a phone, where the machine *is* the user's
- [deployment.md](deployment.md) — running the runtime for other people
- [configuration.md](configuration.md) — the settings this page's grant sits beside
