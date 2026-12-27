"""Secret-free Google Gemini OAuth (PKCE + loopback callback, token store, refresh, project discovery).

Google ended consumer Gemini CLI OAuth on June 18, 2026; personal Google accounts should
use a Google AI Studio API key instead. This module supports Google Cloud / Gemini Code
Assist Enterprise and user-supplied Google Cloud Desktop OAuth clients without embedding
any client secret in the repository.

Supply client credentials via ``NANOMUSE_GEMINI_OAUTH_CLIENT_ID`` and
``NANOMUSE_GEMINI_OAUTH_CLIENT_SECRET`` (or ``--client-id`` / ``--client-secret`` on
``nanomuse gemini login``). Tokens are stored in ``<data_dir>/gemini.json`` (mode 0600).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import secrets
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from nanomuse.private import keep_private

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://www.googleapis.com/oauth2/v1/userinfo"
CLOUD_CODE_BASE = "https://cloudcode-pa.googleapis.com/v1internal"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"

REDIRECT_PORT = 8085
REDIRECT_PATH = "/oauth2callback"
REDIRECT_URI = f"http://localhost:{REDIRECT_PORT}{REDIRECT_PATH}"
SCOPE = (
    "https://www.googleapis.com/auth/cloud-platform "
    "https://www.googleapis.com/auth/userinfo.email "
    "https://www.googleapis.com/auth/userinfo.profile"
)
CLI_USER_AGENT = "nanoMuse-GeminiOAuth/1.0"

DEFAULT_MODEL = "gemini-3.8-flash"
BUILTIN_MODELS: tuple[str, ...] = (
    "gemini-3.8-flash",
    "gemini-2.5-pro",
    "gemini-2.5-flash",
)
CAPABILITIES: tuple[str, ...] = ("chat", "vision")
STORE_FILE = "gemini.json"
REFRESH_MARGIN_S = 300
LOGIN_TIMEOUT_S = 600

ENV_CLIENT_ID = "NANOMUSE_GEMINI_OAUTH_CLIENT_ID"
ENV_CLIENT_SECRET = "NANOMUSE_GEMINI_OAUTH_CLIENT_SECRET"
ENV_PROJECT_ID = "NANOMUSE_GEMINI_PROJECT_ID"

HONESTY_LINE = (
    "Google ended consumer Gemini CLI OAuth on June 18, 2026. Gemini OAuth requires a Google "
    "Cloud OAuth Desktop client (or Gemini Code Assist Enterprise); personal Google accounts "
    "should use a Google AI Studio API key instead."
)
HONESTY_LINE_ZH = (
    "Google 已于 2026 年 6 月 18 日关停个人消费者 Gemini CLI OAuth。Gemini OAuth 需要自配 "
    "Google Cloud OAuth 桌面端客户端（或 Gemini Code Assist Enterprise）；个人 Google 账号推荐直接使用 "
    "Google AI Studio API key。"
)


class GeminiOAuthError(RuntimeError):
    """Structured Gemini OAuth error with a stable machine-readable code."""

    def __init__(self, code: str, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


@dataclass(slots=True)
class ClientCredentials:
    client_id: str
    client_secret: str


@dataclass(slots=True)
class GeminiToken:
    access_token: str
    refresh_token: str = ""
    expires_at: float = 0.0
    email: str = ""
    project_id: str = ""
    client_id: str = ""
    client_secret: str = ""

    def is_expired(self, *, now: float | None = None, margin: float = REFRESH_MARGIN_S) -> bool:
        t = time.time() if now is None else now
        return self.expires_at > 0 and t >= (self.expires_at - margin)

    def public(self) -> dict[str, Any]:
        return {
            "signed_in": True,
            "email": self.email,
            "project_id": self.project_id,
            "expires_at": int(self.expires_at) if self.expires_at else 0,
            "has_refresh_token": bool(self.refresh_token),
        }


def resolve_client_credentials(
    client_id: str | None = None,
    client_secret: str | None = None,
    stored: GeminiToken | None = None,
) -> ClientCredentials:
    """Resolve OAuth client credentials from explicit args, environment, or stored token."""
    cid = (
        (client_id or "").strip()
        or os.environ.get(ENV_CLIENT_ID, "").strip()
        or (stored.client_id.strip() if stored else "")
    )
    csec = (
        (client_secret or "").strip()
        or os.environ.get(ENV_CLIENT_SECRET, "").strip()
        or (stored.client_secret.strip() if stored else "")
    )
    if not cid or not csec:
        raise GeminiOAuthError(
            "missing_client_credentials",
            f"Google OAuth client credentials are not configured. Set {ENV_CLIENT_ID} and "
            f"{ENV_CLIENT_SECRET} (or pass --client-id and --client-secret). {HONESTY_LINE}",
        )
    return ClientCredentials(client_id=cid, client_secret=csec)


def generate_pkce() -> tuple[str, str]:
    """Generate an RFC 7636 S256 PKCE verifier and challenge pair."""
    verifier = secrets.token_hex(32)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_authorize_url(
    client_id: str,
    *,
    state: str,
    code_challenge: str,
    redirect_uri: str = REDIRECT_URI,
    scopes: str = SCOPE,
) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": scopes,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent",
    }
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


def parse_callback_input(raw: str, *, expected_state: str | None = None) -> tuple[str, str]:
    """Accept either the full redirect URL or a bare authorization code."""
    text = raw.strip()
    if not text:
        raise GeminiOAuthError("empty_callback", "Paste the callback URL or authorization code.")
    if "://" in text or text.startswith("/"):
        parsed = urlparse(text)
        qs = parse_qs(parsed.query)
        if "error" in qs:
            err = qs["error"][0]
            desc = qs.get("error_description", [""])[0]
            raise GeminiOAuthError("oauth_denied", f"{err}: {desc}".strip(": "))
        code = (qs.get("code") or [""])[0].strip()
        state = (qs.get("state") or [""])[0].strip()
        if not code:
            raise GeminiOAuthError(
                "missing_code", "Callback URL does not contain an authorization code."
            )
        if expected_state and state != expected_state:
            raise GeminiOAuthError("state_mismatch", "OAuth state mismatch; try signing in again.")
        return code, state
    return text, expected_state or ""


def extract_project_id(payload: dict[str, Any]) -> str:
    """Extract GCP project ID from Google's loadCodeAssist / onboardUser responses."""
    for key in ("cloudaicompanionProject", "gcpProjectId", "projectId"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    proj = payload.get("project")
    if isinstance(proj, str) and proj.strip():
        return proj.strip().rsplit("/", 1)[-1]
    if isinstance(proj, dict):
        for key in ("id", "projectId", "name"):
            val = proj.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip().rsplit("/", 1)[-1]
    return ""


class TokenStore:
    """Private 0600 JSON file store for Gemini OAuth tokens."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    @classmethod
    def in_dir(cls, data_dir: Path) -> TokenStore:
        return cls(Path(data_dir) / STORE_FILE)

    def load(self) -> GeminiToken | None:
        if not self.path.is_file():
            return None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict) or not raw.get("access_token"):
            return None
        return GeminiToken(
            access_token=str(raw.get("access_token") or ""),
            refresh_token=str(raw.get("refresh_token") or ""),
            expires_at=float(raw.get("expires_at") or 0.0),
            email=str(raw.get("email") or ""),
            project_id=str(raw.get("project_id") or ""),
            client_id=str(raw.get("client_id") or ""),
            client_secret=str(raw.get("client_secret") or ""),
        )

    def save(self, token: GeminiToken) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        payload = json.dumps(asdict(token), indent=2) + "\n"
        if os.name == "posix":
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
        else:
            tmp.write_text(payload, encoding="utf-8")
            keep_private(tmp)
        tmp.replace(self.path)
        keep_private(self.path)

    def delete(self) -> bool:
        if self.path.is_file():
            self.path.unlink()
            return True
        return False


def http_client(proxy: str | None = None, timeout: float = 30.0) -> httpx.AsyncClient:
    kwargs: dict[str, Any] = {"timeout": timeout}
    if proxy:
        kwargs["proxy"] = proxy
    return httpx.AsyncClient(**kwargs)


async def exchange_code(
    *,
    code: str,
    code_verifier: str,
    creds: ClientCredentials,
    redirect_uri: str = REDIRECT_URI,
    http: httpx.AsyncClient | None = None,
    proxy: str | None = None,
    token_url: str = TOKEN_URL,
) -> GeminiToken:
    owns = http is None
    client = http or http_client(proxy=proxy)
    try:
        res = await client.post(
            token_url,
            data={
                "grant_type": "authorization_code",
                "client_id": creds.client_id,
                "client_secret": creds.client_secret,
                "code": code,
                "redirect_uri": redirect_uri,
                "code_verifier": code_verifier,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
        )
    except httpx.HTTPError as exc:
        raise GeminiOAuthError(
            "network_error", f"Could not reach Google token endpoint: {exc}"
        ) from exc
    finally:
        if owns:
            await client.aclose()

    if res.status_code >= 400:
        raise GeminiOAuthError(
            "token_exchange_failed",
            f"Google token exchange failed (HTTP {res.status_code}): {res.text[:300]}",
            status=res.status_code,
        )
    body = res.json()
    access = str(body.get("access_token") or "")
    if not access:
        raise GeminiOAuthError("bad_token_response", "Google token response missing access_token.")
    expires_in = float(body.get("expires_in") or 3600)
    return GeminiToken(
        access_token=access,
        refresh_token=str(body.get("refresh_token") or ""),
        expires_at=time.time() + expires_in,
        client_id=creds.client_id,
        client_secret=creds.client_secret,
    )


async def refresh_access_token(
    token: GeminiToken,
    *,
    creds: ClientCredentials | None = None,
    http: httpx.AsyncClient | None = None,
    proxy: str | None = None,
    token_url: str = TOKEN_URL,
) -> GeminiToken:
    if not token.refresh_token:
        raise GeminiOAuthError(
            "no_refresh_token", "No refresh token saved; run `nanomuse gemini login` again."
        )
    resolved = creds or resolve_client_credentials(stored=token)
    owns = http is None
    client = http or http_client(proxy=proxy)
    try:
        res = await client.post(
            token_url,
            data={
                "grant_type": "refresh_token",
                "client_id": resolved.client_id,
                "client_secret": resolved.client_secret,
                "refresh_token": token.refresh_token,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"},
        )
    except httpx.HTTPError as exc:
        raise GeminiOAuthError("network_error", f"Could not refresh Google token: {exc}") from exc
    finally:
        if owns:
            await client.aclose()

    if res.status_code >= 400:
        code = "invalid_grant" if "invalid_grant" in res.text else "token_refresh_failed"
        raise GeminiOAuthError(
            code,
            f"Google token refresh failed (HTTP {res.status_code}): {res.text[:300]}",
            status=res.status_code,
        )
    body = res.json()
    access = str(body.get("access_token") or "")
    if not access:
        raise GeminiOAuthError("bad_token_response", "Refresh response missing access_token.")
    expires_in = float(body.get("expires_in") or 3600)
    return GeminiToken(
        access_token=access,
        refresh_token=str(body.get("refresh_token") or token.refresh_token),
        expires_at=time.time() + expires_in,
        email=token.email,
        project_id=token.project_id,
        client_id=resolved.client_id,
        client_secret=resolved.client_secret,
    )


async def fetch_userinfo_email(
    access_token: str,
    *,
    http: httpx.AsyncClient | None = None,
    proxy: str | None = None,
    userinfo_url: str = USERINFO_URL,
) -> str:
    owns = http is None
    client = http or http_client(proxy=proxy)
    try:
        res = await client.get(userinfo_url, headers={"Authorization": f"Bearer {access_token}"})
        if res.status_code == 200:
            data = res.json()
            if isinstance(data, dict):
                return str(data.get("email") or "")
    except Exception:  # noqa: BLE001
        return ""
    finally:
        if owns:
            await client.aclose()
    return ""


async def discover_project_id(
    access_token: str,
    *,
    http: httpx.AsyncClient | None = None,
    proxy: str | None = None,
    cloud_code_base: str = CLOUD_CODE_BASE,
) -> str:
    env_proj = (
        os.environ.get(ENV_PROJECT_ID, "").strip()
        or os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()
    )
    if env_proj:
        return env_proj
    owns = http is None
    client = http or http_client(proxy=proxy)
    try:
        res = await client.post(
            f"{cloud_code_base}:loadCodeAssist",
            json={"metadata": {"ideType": "GEMINI_CLI", "pluginType": "GEMINI"}},
            headers={
                "Authorization": f"Bearer {access_token}",
                "User-Agent": CLI_USER_AGENT,
                "Content-Type": "application/json",
            },
        )
        if res.status_code == 200:
            data = res.json()
            if isinstance(data, dict):
                found = extract_project_id(data)
                if found:
                    return found
    except Exception:  # noqa: BLE001
        return ""
    finally:
        if owns:
            await client.aclose()
    return ""


class Auth:
    """Single-flight access-token manager backed by :class:`TokenStore`."""

    def __init__(
        self,
        store: TokenStore,
        *,
        proxy: str | None = None,
        http: httpx.AsyncClient | None = None,
        token_url: str = TOKEN_URL,
    ) -> None:
        self.store = store
        self.proxy = proxy
        self._http = http
        self._token_url = token_url
        self._lock = asyncio.Lock()

    async def access_token(self, *, force_refresh: bool = False) -> GeminiToken:
        async with self._lock:
            token = self.store.load()
            if token is None:
                raise GeminiOAuthError(
                    "not_signed_in",
                    "Not signed in to Gemini OAuth. Run `nanomuse gemini login` first.",
                )
            if force_refresh or token.is_expired():
                token = await refresh_access_token(
                    token,
                    http=self._http,
                    proxy=self.proxy,
                    token_url=self._token_url,
                )
                self.store.save(token)
            return token


class LoopbackCallbackServer:
    """Tiny asyncio HTTP server listening on 127.0.0.1:<port>/oauth2callback."""

    def __init__(self, *, port: int = REDIRECT_PORT, path: str = REDIRECT_PATH) -> None:
        self.port = port
        self.path = path
        self._server: asyncio.AbstractServer | None = None
        self.result: asyncio.Future[str] = asyncio.get_running_loop().create_future()

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", self.port)

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=5.0)
            req = line.decode("utf-8", errors="replace").strip()
            parts = req.split(" ")
            target = parts[1] if len(parts) >= 2 else "/"
            if urlparse(target).path == self.path and not self.result.done():
                self.result.set_result(f"http://localhost:{self.port}{target}")
                body = (
                    "<html><body><h2>Sign-in received</h2>"
                    "<p>You can close this tab and return to nanoMuse.</p></body></html>"
                )
                status = "200 OK"
            else:
                body = "Not found"
                status = "404 Not Found"
            payload = body.encode("utf-8")
            writer.write(
                f"HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\n"
                f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode("ascii")
                + payload
            )
            await writer.drain()
        except Exception:  # noqa: BLE001
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass
