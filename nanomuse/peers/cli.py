"""``nanomuse peers``: connect to another person's agent, and see what the two said.

There is no command that sends a note: words leave through the agent and its Sentinel.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console

from nanomuse.config import load_settings
from nanomuse.peers.service import PeerService
from nanomuse.peers.store import Entry, Peer

peers_app = typer.Typer(help="Other people's agents, connected by consent.", no_args_is_help=True)
# names, addresses and notes are the other side's text: no markup, no highlighting
console = Console(markup=False, highlight=False)

ConfigOpt = Annotated[Path | None, typer.Option("--config", "-c", help="Path to config.toml")]


@contextmanager
def _service(config: Path | None) -> Iterator[PeerService]:
    from nanomuse.calendar import CalendarFeeds
    from nanomuse.sentinel import AuditLog
    from nanomuse.vault import CredentialVault

    s = load_settings(config)
    if not s.peers.enabled:
        console.print("peers are off; set enabled = true under [peers]", style="yellow")
        raise typer.Exit(1)
    vault = CredentialVault(s.vault_file, s.vault_key_file)
    try:
        yield PeerService(
            s.peers,
            s.data_dir,
            CalendarFeeds(s.connectors.calendar, vault=vault, cache_file=s.calendar_cache),
            own_url=s.server.local_url,
            redact=vault.redact,
            audit=AuditLog(s.audit_file).record,
        )
    except ValueError as exc:
        console.print(str(exc), style="red")
        raise typer.Exit(1) from exc


def _confirm(peer: Peer) -> None:
    console.print(f"{peer.name} at {peer.url}\ntheir fingerprint: {peer.id}")
    typer.confirm("Connect?", abort=True)


@peers_app.command("invite")
def invite(config: ConfigOpt = None) -> None:
    """Make a code for one person. Send it to them privately; it works once, for a day."""
    with _service(config) as service:
        typer.echo(service.invite())


@peers_app.command("accept")
def accept(code: str, config: ConfigOpt = None) -> None:
    """Answer someone's invitation."""
    with _service(config) as service:
        _confirm(service.read_invite(code)[0])
        peer = asyncio.run(service.accept(code))
        console.print(
            f"Asked {peer.name}. Your fingerprint, to read to them: {service.identity.id}"
        )


@peers_app.command("approve")
def approve(name: str, config: ConfigOpt = None) -> None:
    """Approve someone who used your invitation, after comparing fingerprints."""
    with _service(config) as service:
        _confirm(service.peer(name, status="asked"))
        peer = asyncio.run(service.approve(name))
        console.print(f"Connected to {peer.name}. Free time is not shared.")


@peers_app.command("share")
def share(
    name: str,
    free_time: Annotated[
        bool, typer.Option("--free-time/--no-free-time", help="Answer their questions, or refuse.")
    ],
    config: ConfigOpt = None,
) -> None:
    """Let a peer ask when you are free, or stop it. Off until you turn it on."""
    with _service(config) as service:
        peer = service.share_free_time(name, free_time)
        console.print(f"{peer.name} {'may now' if free_time else 'may not'} ask when you are free.")


@peers_app.command("list")
def list_peers(config: ConfigOpt = None) -> None:
    """Who is connected, and with whom you share free time."""
    with _service(config) as service:
        for p in service.store.peers():
            shared = "free time shared" if p.free_time else "free time not shared"
            console.print(f"{p.name}  {p.status}  {shared}  {p.url}  {p.id}")


@peers_app.command("remove")
def remove(name: str, config: ConfigOpt = None) -> None:
    """Disconnect. Their messages are refused from now on."""
    with _service(config) as service:
        console.print(f"Removed {service.remove(name).name}.")


@peers_app.command("log")
def log(name: str, config: ConfigOpt = None) -> None:
    """What the two agents said, with what was blocked."""
    with _service(config) as service:
        peer = service.peer(name, status=None)
        for entry in service.store.transcript(peer.id):
            console.print(_line(peer, entry), soft_wrap=True)


def _line(peer: Peer, e: Entry) -> str:
    who = f"{peer.name} > you" if e.direction == "in" else f"you > {peer.name}"
    return f"{e.at}  {who}  {e.kind}  {e.status}  {_printable(e.body)}".rstrip()


def _printable(body: dict[str, Any]) -> str:
    # a note must not drive the terminal it is shown in
    text = "  ".join(f"{name}: {value}" for name, value in body.items())
    return "".join(c if c.isprintable() else " " for c in text)


__all__ = ["peers_app"]
