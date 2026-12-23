"""Who is at the other end of a request: the network address and the client software.

The relay keeps, next to what it already kept (sign-ins, requests, events, devices, kept
turns), the address a request came from and the user agent that made it — for the
operator's page, where every record of an account can be read, and for telling abuse
from use. Nothing else is derived from them here: no geolocation, no fingerprint.

The request layer (HTTP middleware, the hub's socket handler) sets the current
``ClientInfo`` in a context variable; the database writes read it when they add a row
that has a place for it. Code running outside a request (tests, maintenance) sees the
empty default and writes empty strings.
"""

from __future__ import annotations

import ipaddress
import logging
from collections.abc import Mapping
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any

from .provenance import platform_claim

UA_MAX = 160
LANG_MAX = 40


# Explicit external SDKs, CLIs, bots and third-party apps that must never be
# laundered into an official nanoMuse platform by spoofing X-NanoMuse-Platform.
_EXTERNAL_UA_PREFIXES: tuple[str, ...] = (
    "openai/",
    "python-requests",
    "python-urllib",
    "python-httpx",
    "curl/",
    "go-http-client",
    "wget/",
    "scrapy/",
    "aiohttp/",
    "libwww-perl",
    "opencode/",
    "okhttp/",
    "axios/",
    "poki/",
    "kelivo/",
    "memuse",
    "rikkahub",
    "nox-android",
    "fbox/",
    "nanomuse-pool-worker",
    "nanomuseregister",
    "nanomuse-app/",
    "minis/",
)


def _is_external_ua(ua: str) -> bool:
    low = (ua or "").strip().lower()
    if not low:
        return False
    return any(low.startswith(p) for p in _EXTERNAL_UA_PREFIXES)


@dataclass(frozen=True)
class ClientInfo:
    ip: str = ""
    ua: str = ""  # the User-Agent header, cut to UA_MAX
    lang: str = ""  # Accept-Language, cut to LANG_MAX
    platform_hint: str = ""  # X-NanoMuse-Platform (0.31), one of provenance.PLATFORM_CLAIMS or ""

    @property
    def platform(self) -> str:
        """The platform the app names outright when it does (the desktop's Node fetch and
        the runtime's SDK calls carry no telling user agent), else what the user agent says.
        Explicit third-party SDK/CLI/bot User-Agents cannot launder themselves via the header."""
        if self.platform_hint and not _is_external_ua(self.ua):
            return self.platform_hint
        return platform_of(self.ua)


_NOBODY = ClientInfo()
_current: ContextVar[ClientInfo | None] = ContextVar("nanomuse_cloud_client", default=None)


def current() -> ClientInfo:
    return _current.get() or _NOBODY


def set_current(info: ClientInfo) -> Token:
    return _current.set(info)


def reset(token: Token) -> None:
    _current.reset(token)


Network = ipaddress.IPv4Network | ipaddress.IPv6Network
# The proxies whose X-Forwarded-For is believed: None is the built-in rule (every
# non-global peer), a tuple is the operator's TRUSTED_PROXIES and nothing else.
TrustedProxies = tuple[Network, ...] | None


def parse_trusted_proxies(spec: str) -> TrustedProxies:
    """TRUSTED_PROXIES as networks: comma-separated addresses or CIDR blocks; ``*`` trusts
    every peer. Empty keeps the built-in rule (None). An entry that is not an address is
    skipped with a line in the log rather than widening or narrowing the list by surprise."""
    out: list[Network] = []
    for item in (spec or "").split(","):
        item = item.strip()
        if not item:
            continue
        if item == "*":
            return (ipaddress.ip_network("0.0.0.0/0"), ipaddress.ip_network("::/0"))
        try:
            out.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            logging.getLogger("nanomuse_cloud").warning("TRUSTED_PROXIES has an entry that is not an address or a network; ignored")
    return tuple(out) or None


def _is_proxy_peer(peer_host: str | None, trusted: TrustedProxies = None) -> bool:
    """A socket peer that may be the reverse proxy in front. With TRUSTED_PROXIES set, one
    of those addresses or networks and no other; else loopback, a private or otherwise
    non-global address (Caddy on the same box, the same Docker network, a tailnet). A peer
    on the open internet is the visitor themselves, and their ``X-Forwarded-For`` is just
    a header they typed."""
    if not peer_host:
        return False
    try:
        addr = ipaddress.ip_address(peer_host.split("%")[0])
    except ValueError:
        return False
    if trusted is not None:
        return any(addr.version == net.version and addr in net for net in trusted)
    return not addr.is_global


def visitor_ip(headers: Mapping[str, str], peer_host: str | None, trusted: TrustedProxies = None) -> str:
    """The visitor's address: the first hop of ``X-Forwarded-For`` when the request came
    through a proxy on this box or network (or one named in TRUSTED_PROXIES, when that is
    set), else the socket's peer. A relay exposed directly cannot be told a different
    address by the request itself; the per-address limits on codes and sign-ins key on
    this. The same list goes to uvicorn's proxy-headers middleware, so the two agree."""
    fwd = headers.get("x-forwarded-for") or ""
    if fwd and _is_proxy_peer(peer_host, trusted):
        first = fwd.split(",")[0].strip()
        if first:
            return first
    return peer_host or ""


def from_headers(headers: Mapping[str, str], peer_host: str | None, trusted: TrustedProxies = None) -> ClientInfo:
    """What the proxy in front (Caddy) says the visitor's address is, the first hop of
    ``X-Forwarded-For``, else the socket's peer; the two headers that name the client."""
    ip = visitor_ip(headers, peer_host, trusted)
    return ClientInfo(
        ip=ip[:64],
        ua=(headers.get("user-agent") or "")[:UA_MAX],
        lang=(headers.get("accept-language") or "")[:LANG_MAX],
        platform_hint=platform_claim(headers.get("x-nanomuse-platform")),
    )


# the user agents the apps send, by the product token they start with
_APP_TOKENS = (
    ("nanoMuse-Android", "android"),
    ("nanoMuse-iOS", "ios"),
    ("nanoMuse-Desktop", "desktop"),  # the Electron shell
    ("deepseek-harness", "desktop"),  # the dsh plugin's own calls
    # the Python runtime of 1.0.6 and earlier made its model calls with the OpenAI SDK's own
    # string (its sign-ins said nanoMuse/<version> (<system>)); the runtime names itself since
    # 1.0.7. Those installs keep working; a script on the same SDK passes with them, for now
    ("AsyncOpenAI/Python", "runtime"),
    ("Minis/", "minis"),  # the upstream OpenMinis app, unbranded
)

# what the phones' runtime user agent names in brackets: ``nanoMuse/1.0.6 (iOS 26.1; iPhone)``
_SYSTEMS = (
    ("ios", "ios"),
    ("iphone", "ios"),
    ("ipad", "ios"),
    ("android", "android"),
    ("windows", "windows"),
    ("darwin", "macos"),
    ("macos", "macos"),
    ("mac os", "macos"),
    ("linux", "linux"),
)

PLATFORMS = ("android", "ios", "desktop", "windows", "macos", "linux", "runtime", "browser", "minis", "other")


def platform_of(ua: str) -> str:
    """The app behind a request, from the user agent the clients send: the Android app,
    the iPhone app, the desktop app (the Electron shell or the dsh plugin), the Python
    runtime on each system (which serves the web app and the desktop's hands), a browser,
    the unbranded upstream app, or something else. The phones' model calls go out as
    ``nanoMuse/<version> (<system> <release>; <device>)``, so the bracket decides."""
    ua = str(ua or "")
    for token, platform in _APP_TOKENS:
        if ua.startswith(token):
            return platform
    if ua.startswith("nanoMuse/"):
        system = ua[ua.find("(") + 1 : ua.find(")")].lower() if "(" in ua and ")" in ua else ""
        for mark, platform in _SYSTEMS:
            if system.startswith(mark):
                return platform
        return "runtime"
    if ua.startswith("Mozilla/"):
        return "browser"
    return "other"


def platform_from(meta: Mapping[str, Any]) -> str:
    """The platform of a kept turn from its meta: the app's own claim when the meta carries
    one (``platform``, 0.31), else the user agent's say. The one rule for the record, the
    training view's shape and the exports, so an uploaded turn from the desktop's Node
    fetch reads ``desktop`` and not ``other``."""
    return platform_claim(meta.get("platform")) or platform_of(str(meta.get("ua") or ""))


def is_app(platform: str) -> bool:
    """Whether the platform is one of ours (the apps, the runtime, the console in a browser)
    rather than a script, a pool worker or an SDK talking to the relay directly."""
    return platform != "other"


def is_nanomuse_client(platform: str) -> bool:
    """Whether the platform is nanoMuse itself, the software the free allowance is for: the
    phone apps, the desktop app, and the Python runtime (which also serves nanoMuse Web).
    Not the unbranded upstream app, not a raw browser User-Agent (no nanoMuse browser UI
    calls model completion routes directly), and not a script, an SDK or a pool worker."""
    return platform not in ("other", "minis", "browser")


def ua_family(ua: str) -> str:
    """The product behind a user agent, for telling the apps from scripts and pools: the
    first token up to its slash (``python-requests``, ``Go-http-client``, ``nanoMuse-Android``),
    ``(empty)`` for none. The version is left out so a family is one row whatever it runs."""
    ua = str(ua or "").strip()
    if not ua:
        return "(empty)"
    head = ua.split(" ", 1)[0]
    if head.startswith("Mozilla/"):
        return "Mozilla"
    return head.split("/", 1)[0][:40] or "(empty)"


def client_version(ua: str) -> str:
    """The version the client names in its user agent (``nanoMuse-Android/0.1.26 …``,
    ``nanoMuse/0.1.26 (linux)``), or an empty string."""
    ua = str(ua or "")
    head = ua.split(" ", 1)[0]
    if "/" in head and head.startswith("nanoMuse"):
        return head.split("/", 1)[1][:24]
    return ""
