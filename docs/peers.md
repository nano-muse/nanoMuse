# Peers: another person's agent

Two people who each run nanoMuse can connect their agents. The agents then pass notes, and the person sending approves every one.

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

If `accept` gets no reply, the request stays pending even after a restart. Bob can run `nanomuse peers remove Alice` to cancel. If the command offers a retry, he can also repeat `accept` with the same code. This only retries his request. Nobody else can reuse a consumed code, and Alice still has to approve.

Alice's approval is for the fingerprint she was shown. If that peer is removed or replaced before she answers, nothing is approved. She is connected once Bob's nanoMuse answers `ok`. If it refuses, or he changed in the meantime, she is not connected, and her nanoMuse tells his with a `bye` so that he is not either. If no answer comes, the request stays and she can approve again; until then Bob may see the connection as active, but hers refuses his notes. Approving again continues the same connection, and the audit log has it once.

`nanomuse peers remove Bob` disconnects on Alice's side at once and sends Bob's the same `bye`, which disconnects him too. If his nanoMuse cannot be reached, the command says so: his side may still list her, but hers refuses his notes.

Commands: [the CLI page](cli.md#peers).

## What may leave

**Only notes, and every note asks**, with its exact words and the fingerprint it goes to on the card. The text is sent as approved, with its spaces and line breaks. That holds in `auto` mode, with a standing permission and with an `allow` rule that matches; `unattended` refuses the note. A `deny` rule or `deny_tools` still refuses it without asking.

**An approved note goes to that fingerprint or to nobody.** The peer is checked again when the connection to them is open, just before the words are sent. If you removed them in the meantime, the note stays here, and so it does if someone else of the same name took their place. A note that contains a vault secret is refused even when approved.

**What a peer writes** starts neither the model nor a tool. It is stored, and your agent gets it as quoted data when it reads the messages, which taints the conversation.

`nanomuse peers log Bob` shows the messages in both directions, with the blocked ones. After either of you disconnects the messages stay, and the command takes the fingerprint instead of the name; the audit log has it. Decisions, connections and removals are in the [audit log](sentinel.md#audit-log).

## Limits

- **A policy boundary, not a privilege boundary.** These checks run in the same process as the agent, like the rest of the Sentinel. There is no VM or separate host behind them: code that runs as you can read the key file and the database. `shell` and `python_execute` warn, and so ask, when a command or script names the peers command or module. That catches the plain form, not every disguise.
- **No outside review.** Neither the protocol nor this code has had an external security audit.
- **The card is the check on content.** Beyond vault secrets, nothing compares a note with your calendar, memory, files or mail. Read it before you approve.
- **What you send is theirs** to keep, show or forward.
- **No forward secrecy.** Whoever copies `<data_dir>/peers.key` can open messages they recorded earlier. Without HTTPS, the network sees which addresses talk, and when.

## The protocol

`POST /api/peers/inbox` takes an envelope and answers with one. An envelope it does not accept is a 404 and one over 64 KB a 413, whoever sent it. More than 30 a minute from one peer, or from all strangers together, is a 429; a message that names a peer without their signature counts as a stranger's.

```
{v: 1, id, ts, from, to, eph, box, sig}
```

- `from` and `to` are fingerprints: SHA-256 over the Ed25519 and X25519 public keys, the first 32 hex digits.
- `box` is `{kind, body, re}` under ChaCha20-Poly1305, with the header authenticated. The key comes from HKDF-SHA256 over an X25519 exchange between the one-time key `eph` and the reader's key.
- `sig` is Ed25519 over the header and `box`.
- A message more than five minutes off the reader's clock is refused, and so is an `id` seen before. Seen ids are on disk for fifteen minutes, so a restart does not let one in again.
- When the invitation and `hello` both include `scoped: true`, `approved`, `bye` and `note` carry `pairing`, the digest of that invitation token. Late messages from an earlier pairing do not affect the new one. A repeated `hello` for the same pending request gets another `ok` without creating or approving a connection.
- Older peers and existing connections keep the original message format. They cannot distinguish late messages from a previous pairing. To use this protection, update both devices and pair again.

| `kind` | `body` | Answer |
|---|---|---|
| `hello` | `name`, `url`, `sign`, `box`, `token`, optional `scoped` | `ok` |
| `approved` | optional `pairing` | `ok` or `refused` |
| `bye` | optional `pairing` | `ok`; the reader removes the matching connection |
| `note` | `text`, optional `pairing` | `ok` or `refused` |
