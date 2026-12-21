"""Third-party sign-in providers: the registry, each provider's form fields, authorize link
builder and code-to-identity exchange, and the shared URL checks.

The admin page and the OAuth routes only know a provider's id and `fields`; adding a
provider means writing one adapter here and registering it in `PROVIDERS`.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

# A return path is a site-relative path, not a protocol-relative one (`//host`, `/\host`).
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class ProviderError(RuntimeError):
    """The provider refused the exchange or answered something unusable."""


# A provider's exchange may be given a ready sync client (the relay shares one) or a
# transport (the tests inject an httpx.MockTransport); None uses httpx's own network.
ExchangeClient = httpx.Client | httpx.BaseTransport | None


@dataclass(frozen=True)
class ProviderField:
    id: str
    label: str
    secret: bool
    required: bool
    hint: str = ""


@dataclass(frozen=True)
class ProviderIdentity:
    provider_id: str
    subject: str
    display_name: str = ""
    avatar_url: str = ""


@dataclass(frozen=True)
class Provider:
    id: str
    name_zh: str
    name_en: str
    fields: tuple[ProviderField, ...]
    authorize_url: Callable[[dict[str, Any], str, str], str]
    exchange: Callable[[str, dict[str, Any], ExchangeClient], ProviderIdentity]

    def field(self, field_id: str) -> ProviderField | None:
        for f in self.fields:
            if f.id == field_id:
                return f
        return None


def _wechat_authorize_url(config: dict[str, Any], state: str, redirect_uri: str) -> str:
    params = urlencode(
        {
            "appid": config["app_id"],
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "snsapi_login",
            "state": state,
        }
    )
    return f"https://open.weixin.qq.com/connect/qrconnect?{params}#wechat_redirect"


def _wechat_exchange(code: str, config: dict[str, Any], transport: ExchangeClient = None) -> ProviderIdentity:
    """Exchange an authorization code for the WeChat identity. Never logs the code or token."""
    shared = isinstance(transport, httpx.Client)
    client = transport if shared else httpx.Client(transport=transport, timeout=15.0)
    try:
        r = client.get(
            "https://api.weixin.qq.com/sns/oauth2/access_token",
            params={
                "appid": config.get("app_id", ""),
                "secret": config.get("app_secret", ""),
                "code": code,
                "grant_type": "authorization_code",
            },
        )
        try:
            data = r.json()
        except ValueError as e:
            raise ProviderError("WeChat token answer was not JSON") from e
        if not isinstance(data, dict) or data.get("errcode") or not data.get("access_token") or not data.get("openid"):
            raise ProviderError("WeChat refused the authorization code")
        r = client.get(
            "https://api.weixin.qq.com/sns/userinfo",
            params={"access_token": str(data["access_token"]), "openid": str(data["openid"]), "lang": "zh_CN"},
        )
        try:
            user = r.json()
        except ValueError as e:
            raise ProviderError("WeChat profile answer was not JSON") from e
        if not isinstance(user, dict) or user.get("errcode"):
            raise ProviderError("WeChat refused the profile request")
        openid = data.get("openid")
        if not openid:
            raise ProviderError("WeChat did not return an openid")
        subject = str(user.get("unionid") or data.get("unionid") or openid)
        return ProviderIdentity(
            provider_id="wechat",
            subject=subject,
            display_name=str(user.get("nickname") or "")[:30],
            avatar_url=str(user.get("headimgurl") or ""),
        )
    finally:
        if not shared:
            client.close()


WECHAT = Provider(
    id="wechat",
    name_zh="微信",
    name_en="WeChat",
    fields=(
        ProviderField(
            id="app_id",
            label="AppID",
            secret=False,
            required=True,
            hint="微信开放平台网站应用的 AppID",
        ),
        ProviderField(
            id="app_secret",
            label="AppSecret",
            secret=True,
            required=True,
            hint="微信开放平台网站应用的 AppSecret，保存后不再显示",
        ),
        ProviderField(
            id="external_base_url",
            label="外部访问地址",
            secret=False,
            required=True,
            hint="例如 https://cloud.example.com，不带路径；用于推导微信授权回调地址",
        ),
        ProviderField(
            id="return_origins",
            label="允许返回的地址",
            secret=False,
            required=False,
            hint="每行一个 origin，例如 http://example.com:8088；本机地址无需填写",
        ),
    ),
    authorize_url=_wechat_authorize_url,
    exchange=_wechat_exchange,
)

PROVIDERS: dict[str, Provider] = {p.id: p for p in (WECHAT,)}


def provider(name: str) -> Provider:
    try:
        return PROVIDERS[name]
    except KeyError as e:
        raise KeyError(f"unknown login provider: {name}") from e


def callback_url(config: dict[str, Any], provider_id: str = "wechat") -> str:
    """The provider callback derived from the configured external base URL."""
    base = str(config.get("external_base_url") or "").rstrip("/")
    return f"{base}/v1/auth/oauth/{provider_id}/callback"


def _valid_origin(value: str) -> bool:
    try:
        u = urlsplit(value)
        port = u.port  # raises ValueError for a non-numeric port
    except ValueError:
        return False
    if u.scheme not in ("http", "https") or not u.hostname or u.username is not None or u.password is not None:
        return False
    if u.path not in ("", "/") or u.query or u.fragment:
        return False
    if port is not None and not (1 <= port <= 65535):
        return False
    host = u.hostname
    host_part = f"[{host}]" if ":" in host else host
    origin = f"{u.scheme}://{host_part}" + (f":{port}" if port is not None else "")
    return origin == value


def _valid_base_url(value: str) -> bool:
    try:
        u = urlsplit(value)
        port = u.port
    except ValueError:
        return False
    if u.scheme not in ("http", "https") or not u.hostname:
        return False
    if u.username is not None or u.password is not None:
        return False
    if u.query or u.fragment or u.path or value.endswith("/"):
        return False
    if port is not None and not (1 <= port <= 65535):
        return False
    return True


def normalize_origins(value: Any) -> list[str]:
    """A list of origins from a JSON string (newline or comma separated) or a JSON list."""
    if value is None:
        return []
    if isinstance(value, str):
        items = re.split(r"[\n,]+", value)
    elif isinstance(value, (list, tuple)):
        items = [str(x) for x in value]
    else:
        return []
    out: list[str] = []
    for item in items:
        s = str(item).strip()
        if s.startswith(("http://", "https://")):
            s = s.rstrip("/")
        if s and s not in out:
            out.append(s)
    return out


def validate_config(provider: Provider, config: dict[str, Any], enabled: bool = True) -> None:
    """Check a provider config; raises ValueError with a plain sentence on any problem."""
    if not isinstance(config, dict):
        raise ValueError("The provider config must be an object")
    app_id = config.get("app_id", "")
    if not isinstance(app_id, str):
        raise ValueError("app_id is text")
    app_secret = config.get("app_secret", "")
    if not isinstance(app_secret, str):
        raise ValueError("app_secret is text")
    base = config.get("external_base_url", "")
    if not isinstance(base, str):
        raise ValueError("external_base_url is text")
    if base and not _valid_base_url(base):
        raise ValueError("external_base_url must be an http or https address with no path, query or trailing slash")
    origins = normalize_origins(config.get("return_origins"))
    for origin in origins:
        if not _valid_origin(origin):
            raise ValueError("return_origins entries must be an http or https origin without a path")
    if enabled:
        if not app_id.strip():
            raise ValueError("app_id is required")
        if not app_secret.strip():
            raise ValueError("app_secret is required")
        if not base:
            raise ValueError("external_base_url is required")


def _origin_key(value: str) -> str:
    """The origin of an http(s) address with the default port written out, or "" when the
    value is not an origin."""
    try:
        u = urlsplit(value)
        port = u.port
    except ValueError:
        return ""
    if u.scheme not in ("http", "https") or not u.hostname or u.username is not None or u.password is not None:
        return ""
    if port is None:
        port = 80 if u.scheme == "http" else 443
    if not (1 <= port <= 65535):
        return ""
    host = u.hostname.lower()
    host_part = f"[{host}]" if ":" in host else host
    return f"{u.scheme}://{host_part}:{port}"


def validate_return(url: str, allowed_origins: list[str], public_base: str) -> str:
    """The post-login destination: a site-relative path, the relay's own origin, an allowed
    origin, or loopback. Anything else falls back to the first allowed origin or the
    relay's /app/."""
    if url and url.startswith("/") and not url.startswith("//") and not url.startswith("/\\"):
        return url
    try:
        u = urlsplit(url or "")
        port = u.port
    except ValueError:
        u = None
        port = None
    if (
        u is not None
        and url
        and u.scheme in ("http", "https")
        and u.hostname
        and u.username is None
        and u.password is None
        and (port is None or 1 <= port <= 65535)
    ):
        host = u.hostname
        host_part = f"[{host}]" if ":" in host else host
        origin = f"{u.scheme}://{host_part}" + (f":{port}" if port is not None else "")
        relay_origin = _origin_key(public_base)
        if origin in allowed_origins or host in _LOOPBACK_HOSTS or (relay_origin and _origin_key(origin) == relay_origin):
            return url
    if allowed_origins:
        return allowed_origins[0].rstrip("/") + "/"
    return public_base.rstrip("/") + "/app/"
