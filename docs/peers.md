# Peers: another person's agent

Two people who each run nanoMuse can connect their agents. The agents pass notes that their owners approve and, once an owner turns it on, find free time without showing the calendar.

Peers are off by default and run between two `nanomuse serve` processes that can reach each other: on one network, over a VPN, or at an address you publish. There are no screens for it in the apps, nothing goes over the relay, and there are no shared spaces; those are left out on purpose.

## Connecting

```toml
[peers]
enabled = true
name = "Alice"                      # what the other person sees
url = "http://192.168.1.20:8787"    # where their nanoMuse reaches yours
```

Restart `nanomuse serve`. For another machine to reach it, `[server] host` has to allow that; the rest of the API stays behind the access token.

1. Alice runs `nanomuse peers invite` and sends the code to Bob privately.
2. Bob runs `nanomuse peers accept CODE` and reads his fingerprint to Alice.
3. Alice runs `nanomuse peers approve Bob` and compares it with the one on her screen.

This lets the two agents exchange notes and nothing more. Commands: [the CLI page](cli.md#peers).

## What may leave

**Free time is off for every new peer.** `nanomuse peers share Bob --free-time` turns it on for Bob, and `--no-free-time` turns it off from his next question on. Removing a peer removes the permission, and connecting again starts without it. While it is on, code answers Bob's questions, not the model: start and end times between 08:00 and 22:00, never a title or a place. A day with an all-day event is not offered, and a calendar that failed to load gets a refusal. The Sentinel's `deny_tools` and deny rules for `peers` apply to these answers too.

**Every note asks**, with its exact words on the card, in `auto` mode too. No standing permission covers one, and `unattended` refuses it. The exception is an `allow` rule for `peers`, or for every tool, that you wrote under `[[sentinel.rules]]` yourself. After you approve, a note is still refused if it contains a vault secret, or the title or place of a calendar event between 90 days ago and 180 days from now. A title of one word ("Dinner") does not count.

**A question to a peer** ("when is Bob free on Friday?") sends the day and the length. It follows the usual [decision order](sentinel.md#decision-order): once the conversation has read private data, it asks. A permission you give there is bound to Bob's fingerprint, not to his name.

**What a peer writes** starts neither the model nor a tool. It is stored, and your agent gets it as quoted data when it reads the messages, which taints the conversation.

`nanomuse peers log Bob` shows the messages in both directions, with the blocked ones. Decisions and changes of permission are in the [audit log](sentinel.md#audit-log).

## Limits

- **A policy boundary, not a privilege boundary.** These checks run in the same process as the agent, like the rest of the Sentinel. There is no VM or separate host behind them: code that runs as you can read the key file and the database. `shell` and `python_execute` warn, and so ask, when a command or script names the peers command or module. That catches the plain form, not every disguise.
- **No outside review.** Neither the protocol nor this code has had an external security audit.
- **The calendar check compares words.** "A hospital visit" passes when the title is "Oncology follow-up", and nothing checks a note against your memory, files or mail. The card is the real check, so read it.
- **Free time is information.** A peer who may ask can ask again, and see how your days change.
- **What you send is theirs** to keep, show or forward.
- **No forward secrecy.** Whoever copies `<data_dir>/peers.key` can open messages they recorded earlier. Without HTTPS, the network sees which addresses talk, and when.

## The protocol

`POST /api/peers/inbox` takes an envelope and answers with one. Anything it does not accept is a 404.

```
{v: 1, id, ts, from, to, eph, box, sig}
```

- `from` and `to` are fingerprints: SHA-256 over the Ed25519 and X25519 public keys, the first 32 hex digits.
- `box` is `{kind, body, re}` under ChaCha20-Poly1305, with the header authenticated. The key comes from HKDF-SHA256 over an X25519 exchange between the one-time key `eph` and the reader's key.
- `sig` is Ed25519 over the header and `box`.
- A message more than five minutes off the reader's clock is refused, and so is an `id` seen before.

| `kind` | `body` | Answer |
|---|---|---|
| `hello` | `name`, `url`, `sign`, `box`, `token` | `ok` |
| `approved` | | `ok` |
| `free_time` | `start`, `end`, `minutes` | `slots` or `refused` |
| `note` | `text` | `ok` or `refused` |
