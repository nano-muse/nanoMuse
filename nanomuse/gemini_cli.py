"""``nanomuse gemini`` — secret-free Google Gemini OAuth CLI.

    nanomuse gemini login    PKCE sign-in with your own Google Cloud OAuth Desktop client
    nanomuse gemini status   show signed-in email, project id, and token expiry
    nanomuse gemini logout   remove stored Gemini OAuth tokens
    nanomuse gemini proxy    run an OpenAI-compatible loopback proxy over Gemini OAuth

Google ended consumer Gemini CLI OAuth on June 18, 2026. Personal Google accounts should
use a Google AI Studio API key instead.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sys
import webbrowser
from pathlib import Path
from typing import Annotated, Any

import typer
import uvicorn
from rich.console import Console

from nanomuse.config import load_settings
from nanomuse.llm.gemini_oauth import (
    HONESTY_LINE,
    LOGIN_TIMEOUT_S,
    REDIRECT_PORT,
    GeminiOAuthError,
    LoopbackCallbackServer,
    TokenStore,
    build_authorize_url,
    discover_project_id,
    exchange_code,
    fetch_userinfo_email,
    generate_pkce,
    parse_callback_input,
    resolve_client_credentials,
)
from nanomuse.llm.gemini_proxy import create_proxy_app

gemini_app = typer.Typer(
    help="Secret-free Google Gemini OAuth (GCP / Gemini Code Assist Enterprise / BYO OAuth client).",
    no_args_is_help=True,
)
err = Console(stderr=True)

ConfigOpt = Annotated[Path | None, typer.Option("--config", "-c", help="Path to config.toml")]
JsonOpt = Annotated[bool, typer.Option("--json", help="Emit JSON events on stdout.")]
ProxyOpt = Annotated[str | None, typer.Option("--proxy", help="HTTP(S) or SOCKS proxy.")]


def _emit(as_json: bool, event: dict[str, Any], text: str = "") -> None:
    if as_json:
        sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    elif text:
        print(text)


def _fail(as_json: bool, code: str, message: str) -> None:
    if as_json:
        _emit(True, {"event": "error", "code": code, "message": message})
    else:
        err.print(f"[red]{message}[/red]")
    raise typer.Exit(1)


@gemini_app.command("login")
def login(
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
    proxy: ProxyOpt = None,
    client_id: Annotated[
        str | None, typer.Option("--client-id", help="Google Cloud OAuth Desktop client ID.")
    ] = None,
    client_secret: Annotated[
        str | None,
        typer.Option("--client-secret", help="Google Cloud OAuth Desktop client secret."),
    ] = None,
    project_id: Annotated[
        str | None,
        typer.Option("--project-id", help="Optional GCP project ID for Cloud Code Assist."),
    ] = None,
    no_browser: Annotated[
        bool, typer.Option("--no-browser", help="Print the login URL instead of opening a browser.")
    ] = False,
) -> None:
    """Sign in with a Google Cloud OAuth Desktop client (zero embedded secrets)."""
    settings = load_settings(config)
    store = TokenStore.in_dir(settings.data_dir)
    effective_proxy = (proxy if proxy is not None else settings.llm.proxy).strip() or None

    err.print(HONESTY_LINE)
    try:
        creds = resolve_client_credentials(client_id, client_secret, stored=store.load())
    except GeminiOAuthError as exc:
        _fail(as_json, exc.code, exc.message)

    async def _run() -> dict[str, Any]:
        verifier, challenge = generate_pkce()
        state = secrets.token_urlsafe(24)
        url = build_authorize_url(creds.client_id, state=state, code_challenge=challenge)
        _emit(as_json, {"event": "url", "url": url}, f"Open this URL to sign in:\n{url}")
        if not no_browser:
            webbrowser.open(url)

        callback_raw = ""
        server = LoopbackCallbackServer(port=REDIRECT_PORT)
        try:
            await server.start()
            callback_raw = await asyncio.wait_for(server.result, timeout=LOGIN_TIMEOUT_S)
        except OSError:
            if not as_json:
                callback_raw = input(
                    "Paste the full redirect URL (or authorization code): "
                ).strip()
            else:
                raise GeminiOAuthError(
                    "port_in_use", f"Could not bind localhost:{REDIRECT_PORT}"
                ) from None
        finally:
            await server.close()

        code, _ = parse_callback_input(callback_raw, expected_state=state)
        token = await exchange_code(
            code=code,
            code_verifier=verifier,
            creds=creds,
            proxy=effective_proxy,
        )
        token.email = await fetch_userinfo_email(token.access_token, proxy=effective_proxy)
        token.project_id = (project_id or "").strip() or await discover_project_id(
            token.access_token, proxy=effective_proxy
        )
        store.save(token)
        return token.public()

    try:
        info = asyncio.run(_run())
    except GeminiOAuthError as exc:
        _fail(as_json, exc.code, exc.message)
    except TimeoutError:
        _fail(as_json, "timeout", "Timed out waiting for Google OAuth callback.")
    _emit(as_json, {"event": "done", **info}, f"Signed in as {info.get('email') or 'Google user'}.")


@gemini_app.command("status")
def status(config: ConfigOpt = None, as_json: JsonOpt = False) -> None:
    """Show current Gemini OAuth sign-in status."""
    settings = load_settings(config)
    token = TokenStore.in_dir(settings.data_dir).load()
    if token is None:
        _emit(as_json, {"signed_in": False}, "Not signed in to Gemini OAuth.")
        return
    info = token.public()
    label = token.email or "Google account"
    proj = f" (project: {token.project_id})" if token.project_id else ""
    _emit(as_json, info, f"Signed in as {label}{proj}.")


@gemini_app.command("logout")
def logout(config: ConfigOpt = None, as_json: JsonOpt = False) -> None:
    """Forget stored Gemini OAuth tokens."""
    settings = load_settings(config)
    removed = TokenStore.in_dir(settings.data_dir).delete()
    _emit(as_json, {"signed_in": False, "removed": removed}, "Signed out of Gemini OAuth.")


@gemini_app.command("proxy")
def proxy_cmd(
    config: ConfigOpt = None,
    as_json: JsonOpt = False,
    proxy: ProxyOpt = None,
    host: Annotated[
        str, typer.Option("--host", help="Bind host (loopback only recommended).")
    ] = "127.0.0.1",
    port: Annotated[
        int, typer.Option("--port", help="Port to listen on (0 picks a free port).")
    ] = 18085,
) -> None:
    """Serve an OpenAI-compatible loopback proxy backed by Gemini OAuth."""
    settings = load_settings(config)
    effective_proxy = (proxy if proxy is not None else settings.llm.proxy).strip() or None
    app, bearer = create_proxy_app(data_dir=settings.data_dir, proxy=effective_proxy)
    url = f"http://{host}:{port}/v1"
    _emit(
        as_json,
        {"event": "ready", "url": url, "token": bearer},
        f"Gemini OAuth proxy listening on {url}",
    )
    uvicorn.run(app, host=host, port=port, log_level="warning")
