# Run the relay on your own network

The default relay is `cloud.nanomuse.cn`. It terminates TLS, and, unless the switches are
turned off, it keeps the account record and the synced conversations that
[privacy.md](privacy.md) describes. Running the relay yourself changes who holds that data.
Running it on a private network (Tailscale, WireGuard, a home LAN) also keeps the hub traffic
off the public internet.

[Self-hosting.md](self-hosting.md) says how to run the relay. This page says how to put it on
a private network and how to point the runtimes at it.

## Scope

A relay address is a runtime setting. It is read from `[cloud].base_url` in `config.toml`, or
from `NANOMUSE_CLOUD_BASE_URL` in the environment, so it can be set wherever a runtime can be
configured: `nanomuse serve` on a computer, the Docker image, and the dsh bundle (the relay URL
is the plugin's `config.baseURL`). A phone runs its own runtime inside the app and has no relay
field in its settings, so a self hosted relay serves the computers and the web console first.
Exposing the address on the phones is a separate change.

## 1. Start the relay on the private address

```sh
git clone https://github.com/nano-muse/nanoMuse.git && cd nanoMuse
sh scripts/self-host.sh --local --bind "$(tailscale ip -4)"
```

`--bind` publishes the port on that one address and prints the `PUBLIC_BASE` to hand to the
runtimes. Without a domain the relay speaks plain HTTP, which is fine inside a tailnet and
never leaves it.

Keep `CLOUD_SECRET` from `cloud/.env` and the admin token the script prints. They are what
makes this relay yours.

## 2. Point the runtimes at it

```toml
[cloud]
base_url = "http://100.64.0.5:8787"   # the PUBLIC_BASE the script printed
```

```sh
NANOMUSE_CLOUD_BASE_URL="http://100.64.0.5:8787" nanomuse serve
```

Do this on each computer. A runtime given this address never contacts `cloud.nanomuse.cn`.

## 3. Check that devices meet on your relay

1. Sign in on two runtimes with the same account. With `CODE_SENDER=log` the code is in the
   relay log: `cd cloud && docker compose logs relay`.
2. Each device opens one outbound WebSocket to `/v1/hub`. The relay log names the device kind
   and the first characters of the device id, so two connections should be visible.
3. Ask one device to run something trivial on the other. The call is routed by your relay and
   the answer comes back on the same two sockets.

If nothing arrives, check in this order: `curl http://<PUBLIC_BASE>/healthz` from the second
device's network, then the relay log, then that both devices show the same masked account hint.

## 4. Decide what the relay keeps

A relay you run is still a relay. These are the operator's settings, listed in
[cloud/README.md](../cloud/README.md):

| Setting | Effect |
|---|---|
| `RECORD_TURNS` | `1` keeps every chat turn the relay answered, screenshots and pictures included; `0` keeps no record at all |
| `RECORD_KEEP_DAYS` | how long a record lives |
| `IMPROVE_DEFAULT` | whether new accounts start with "help improve nanoMuse's AI models" on |
| `MEDIA_MAX_GB` | the ceiling for stored pictures and clips |

The people using the relay keep their own switches under *Settings, Data controls*. The
operator decides the defaults and the ceilings. A family relay with `RECORD_TURNS=0` keeps no
conversation content at all.

## 5. What still leaves the device

- **The model.** Unless `[llm]` also names a provider you control, model requests go to the
  provider it names.
- **The update check.** Once a day. `[server] update_check = false` stops it.

## Going further

The hub is `/v1/hub` on the relay: a WebSocket that routes frames between devices of one
account. Replacing it with a direct transport (a tailnet peer to peer call, an SSH tunnel, a
file mailbox) is a change on two sides, `cloud/nanomuse_cloud/hub.py` on the relay and
`nanomuse/hub/client.py` on the device. Conversation sync under `nanomuse/sync/` is a separate
path that can be replaced on its own. Until that exists, a relay on a tailnet is the smallest
change that keeps the hub off the public internet.

## Putting a reverse proxy in front

The relay speaks plain HTTP and leaves TLS to whatever sits in front of it, which is the usual
deployment. Two things matter for the hub when a proxy terminates TLS:

- **Upgrade headers.** The hub is a WebSocket. A proxy that does not forward `Upgrade` and
  `Connection` turns every hub connection into a failed handshake that looks like a client bug.
  In nginx, one location is enough:

  ```nginx
  location /v1/hub {
      proxy_pass http://127.0.0.1:8000;
      proxy_http_version 1.1;
      proxy_set_header Upgrade $http_upgrade;
      proxy_set_header Connection "upgrade";
      proxy_read_timeout 3600s;
  }
  ```

- **The forwarded scheme.** The relay builds absolute URLs from the request it sees. Behind a
  TLS terminator it sees `http`, so it emits `http://` links and the browser refuses mixed
  content. Forward the scheme as well, or set the public URL explicitly, so the console and the
  OAuth callbacks stay on `https`.

A relay reached only over a tailnet needs neither of these: the proxy exists to make one address
reachable, and a tailnet address already is one.

