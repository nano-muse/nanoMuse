"""Command-line interface: ``nanomuse chat | run | serve | goals | reminders | memory | vault | audit | config | daemon``."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sqlite3
import tomllib
from collections.abc import Coroutine
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.markup import escape as rich_escape
from rich.prompt import Prompt
from rich.table import Table

from nanomuse import __version__
from nanomuse.channels.cli import channels_app
from nanomuse.chatgpt_cli import chatgpt_app
from nanomuse.config import (
    DEFAULT_DATA_DIR,
    Settings,
    find_config_file,
    load_settings,
    read_toml,
    unknown_keys,
)
from nanomuse.gemini_cli import gemini_app
from nanomuse.lab import (
    LabBoundary,
    LabPaths,
    lab_preflight,
)

app = typer.Typer(
    name="nanomuse",
    help="nanoMuse: an open-source personal agent for every device you own. This is its runtime: the agent, the Sentinel that decides what may run, and the web app.",
    no_args_is_help=True,
    rich_markup_mode="rich",
    pretty_exceptions_show_locals=False,
)
goals_app = typer.Typer(help="Manage long-term goals.", no_args_is_help=True)
goals_contract_app = typer.Typer(
    help="Manage host-confirmed evaluation contracts for goals.",
    no_args_is_help=True,
)
goals_app.add_typer(goals_contract_app, name="contract")
reminders_app = typer.Typer(help="Reminders and routines.", no_args_is_help=True)
triggers_app = typer.Typer(
    help="Triggers: work that starts from new mail, a calendar event or a webhook.",
    no_args_is_help=True,
)
memory_app = typer.Typer(help="Inspect or edit long-term memory.", no_args_is_help=True)
calendar_app = typer.Typer(
    help="The calendar feeds: agenda, free time, links.", no_args_is_help=True
)
contacts_app = typer.Typer(
    help="The address book: look people up, connect .vcf exports.", no_args_is_help=True
)
skills_app = typer.Typer(
    help="Skills: how a job is done, written down (SKILL.md folders).", no_args_is_help=True
)
vault_app = typer.Typer(help="Store credentials the model never sees.", no_args_is_help=True)
config_app = typer.Typer(help="Configuration helpers.", no_args_is_help=True)
phone_app = typer.Typer(
    help="The phone: traces of what the GUI operator saw and did.", no_args_is_help=True
)
migrate_app = typer.Typer(
    help="Move data between an installation and an account.", no_args_is_help=True
)
lab_app = typer.Typer(
    help="A second nanoMuse, kept apart from the daily one.", no_args_is_help=True
)
app.add_typer(goals_app, name="goals")
app.add_typer(reminders_app, name="reminders")
app.add_typer(triggers_app, name="triggers")
app.add_typer(memory_app, name="memory")
app.add_typer(calendar_app, name="calendar")
app.add_typer(contacts_app, name="contacts")
app.add_typer(skills_app, name="skills")
app.add_typer(vault_app, name="vault")
app.add_typer(config_app, name="config")
app.add_typer(phone_app, name="phone")
app.add_typer(channels_app, name="channels")
app.add_typer(chatgpt_app, name="chatgpt")
app.add_typer(gemini_app, name="gemini")
app.add_typer(migrate_app, name="migrate")
app.add_typer(lab_app, name="lab")

console = Console()


def _version_flag(value: bool) -> None:
    if value:
        console.print(f"nanomuse {__version__}")
        raise typer.Exit()


@app.callback()
def _root(
    version: bool = typer.Option(  # noqa: B008
        False,
        "--version",
        "-V",
        help="Print the version and exit.",
        callback=_version_flag,
        is_eager=True,
    ),
) -> None:
    """nanoMuse: an open-source personal agent for every device you own. This is its runtime: the agent, the Sentinel that decides what may run, and the web app."""
    from nanomuse import loopback
    from nanomuse.stdio import utf8_console

    loopback.install()  # Windows: a self-pipe that fails with a reason instead of hanging
    utf8_console()  # a console whose code page is not UTF-8 still prints the report


ConfigOpt = Annotated[Path | None, typer.Option("--config", "-c", help="Path to config.toml")]
AutoOpt = Annotated[
    bool, typer.Option("--auto", help="Sentinel auto mode: approve everything (unattended)")
]
ThinkOpt = Annotated[bool, typer.Option("--show-thinking", help="Show the model's reasoning")]


def _settings(config: Path | None, auto: bool = False) -> Settings:
    try:
        settings = load_settings(config)
    except FileNotFoundError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        where = find_config_file(config)
        console.print(f"[red]config.toml is not valid TOML[/red] ({where}): {exc}")
        raise typer.Exit(1) from exc
    except ValidationError as exc:
        where = find_config_file(config)
        console.print(
            f"[red]config.toml has {exc.error_count()} setting(s) nanoMuse does not understand[/red] ({where}):"
        )
        for err in exc.errors():
            console.print(f"  [bold]{'.'.join(str(x) for x in err['loc'])}[/bold]: {err['msg']}")
        raise typer.Exit(1) from exc
    if auto:
        settings.sentinel.mode = "auto"
    from nanomuse.llm.factory import llm_ready
    from nanomuse.vault import CredentialVault

    vault = CredentialVault(settings.vault_file, settings.vault_key_file)
    if not llm_ready(settings.llm, vault, settings.data_dir):
        console.print(
            "[yellow]No model yet.[/yellow] Sign in to nanoMuse Cloud in the app, set "
            "[bold]llm.api_key[/bold] in config.toml (run `nanomuse config init`), "
            "or export DEEPSEEK_API_KEY / OPENAI_API_KEY."
        )
    try:
        settings.ensure_dirs()  # the store commands open SQLite files under data_dir directly
    except OSError as exc:
        console.print(
            f"[red]cannot create[/red] {exc.filename or settings.data_dir}: {exc.strerror or exc}\n"
            f"(data directory {settings.data_dir}, workspace {settings.agent.workspace}). Point NANOMUSE_DATA_DIR "
            "and NANOMUSE_WORKSPACE (or data_dir / agent.workspace in config.toml) at folders you can write to."
        )
        raise typer.Exit(1) from exc
    return settings


def _run_async(coro: Coroutine[Any, Any, Any]) -> None:
    """Run a coroutine, turning failures into a short message instead of a traceback."""
    try:
        asyncio.run(coro)
    except KeyboardInterrupt:
        console.print("\n[yellow]interrupted[/yellow]")
        raise typer.Exit(130) from None
    except typer.Exit:
        # a command's own exit code (doctor's summary); click's Exit is a RuntimeError
        raise
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]error:[/bold red] {type(exc).__name__}: {exc}")
        raise typer.Exit(1) from None


def _agent_name(settings: Settings) -> str:
    """The name the user gave their agent (profile.json), else the configured one."""
    try:
        import json

        data = json.loads((settings.data_dir / "profile.json").read_text("utf-8"))
        name = str(data.get("name") or "").strip()
        if name:
            return name
    except (OSError, ValueError):
        pass
    return settings.agent.name


def _banner(settings: Settings) -> None:
    name = _agent_name(settings)
    who = f"  ·  [bold]{name}[/bold]" if name and name != "nanoMuse" else ""
    console.print(
        f"[bold magenta]nanoMuse[/bold magenta] v{__version__}{who}  ·  model [cyan]{settings.llm.model}[/cyan] "
        f"via {settings.llm.provider}  ·  sentinel [yellow]{settings.sentinel.mode}[/yellow]  ·  "
        f"config [dim]{settings.source}[/dim]"
    )
    if settings.sentinel.mode == "auto":
        console.print(
            "[bold red]⚠ auto mode: the Sentinel will approve every action without asking.[/bold red]"
        )


# ============================================================================ chat / run
@app.command()
def chat(
    config: ConfigOpt = None,
    auto: AutoOpt = False,
    show_thinking: ThinkOpt = False,
    resume: Annotated[
        bool, typer.Option("--resume", help="Continue the most recent session")
    ] = False,
) -> None:
    """Interactive chat with your agent."""
    settings = _settings(config, auto)
    _run_async(_chat(settings, show_thinking or settings.agent.show_thinking, resume))


async def _chat(settings: Settings, show_thinking: bool, resume: bool) -> None:
    from nanomuse.app import NanoMuseApp
    from nanomuse.console import ConsoleUI

    ui = ConsoleUI(console, show_thinking=show_thinking, name=settings.agent.name)
    _banner(settings)
    async with NanoMuseApp(settings, ui) as muse:
        if resume:
            sessions = sorted((settings.data_dir / "sessions").glob("*.json"))
            if sessions:
                n = muse.agent.load_session(sessions[-1])
                console.print(f"[dim]resumed {sessions[-1].name} ({n} messages)[/dim]")
        console.print("[dim]Type your request. /help for commands, /exit to quit.[/dim]\n")
        while True:
            try:
                user = await asyncio.to_thread(
                    Prompt.ask, "[bold green]You[/bold green] ›", console=console
                )
            except (EOFError, KeyboardInterrupt):
                console.print()
                break
            user = user.strip()
            if not user:
                continue
            if user.startswith("/"):
                if await _slash(user, muse):
                    break
                continue
            try:
                await muse.run(user)
            except KeyboardInterrupt:
                console.print("[yellow]interrupted[/yellow]")
                muse.agent.state = muse.agent.state.IDLE
            except Exception as exc:  # noqa: BLE001
                console.print(f"[red]error:[/red] {exc}")
                muse.agent.state = muse.agent.state.IDLE
            console.print()


async def _slash(cmd: str, muse) -> bool:  # noqa: ANN001
    name, _, arg = cmd[1:].partition(" ")
    if name in ("exit", "quit", "q"):
        return True
    if name == "help":
        console.print(
            "/reset             clear the conversation\n"
            "/memory            list memories\n"
            "/goals             list goals\n"
            "/audit [n]         the last n audit entries (10)\n"
            "/tools             list tools\n"
            "/tainted           taint status\n"
            "/permissions       what you allowed\n"
            "/revoke <key>      take one back\n"
            "/forget-approvals  clear every granted permission\n"
            "/exit              quit"
        )
    elif name == "reset":
        muse.agent.reset()
        console.print("[dim]conversation cleared[/dim]")
    elif name == "memory":
        _print_memories(muse.memory.all() if muse.memory else [])
    elif name == "goals":
        _print_goals(muse.goals.list())
    elif name == "audit":
        _print_audit(muse.audit.tail(int(arg) if arg.isdigit() else 10))
    elif name == "tools":
        for t in muse.tools:
            console.print(f"  [cyan]{t.name}[/cyan] [{t.risk.value}] {t.description[:90]}")
    elif name == "tainted":
        console.print(f"conversation tainted: {muse.sentinel.tainted_any()}")
    elif name == "permissions":
        grants = muse.sentinel.active_grants()
        if not grants:
            console.print("[dim]no standing permissions[/dim]")
        for g in grants:
            until = {
                "conversation": "this conversation",
                "session": "until restart",
                "always": "always",
            }.get(g.scope, f"until {_local_time(g.to_dict()['expires_at'] or '')}")
            console.print(f"  [cyan]{g.key}[/cyan]  {until}")
    elif name == "revoke":
        if muse.sentinel.revoke(arg.strip()):
            console.print(f"[dim]revoked {arg.strip()}[/dim]")
        else:
            console.print(f"[red]no permission '{arg.strip()}' (see /permissions)[/red]")
    elif name == "forget-approvals":
        muse.sentinel.forget_approvals()
        console.print("[dim]approvals cleared[/dim]")
    else:
        console.print(f"[red]unknown command /{name}[/red]")
    return False


@app.command()
def run(
    task: Annotated[str, typer.Argument(help="What should the agent do?")],
    config: ConfigOpt = None,
    auto: AutoOpt = False,
    show_thinking: ThinkOpt = False,
) -> None:
    """Run a single task and exit."""
    settings = _settings(config, auto)

    async def _run() -> None:
        from nanomuse.app import NanoMuseApp
        from nanomuse.console import ConsoleUI

        ui = ConsoleUI(
            console,
            show_thinking=show_thinking or settings.agent.show_thinking,
            name=settings.agent.name,
        )
        _banner(settings)
        async with NanoMuseApp(settings, ui) as muse:
            await muse.run(task)

    _run_async(_run())


@app.command()
def daemon(
    config: ConfigOpt = None,
    interval: Annotated[int, typer.Option(help="Seconds between passes")] = 3600,
    once: Annotated[bool, typer.Option("--once", help="Run one pass and exit")] = False,
) -> None:
    """Keep advancing active goals in the background (Sentinel auto mode)."""
    settings = _settings(config, auto=True)

    async def _loop() -> None:
        from nanomuse.app import NanoMuseApp
        from nanomuse.console import ConsoleUI

        ui = ConsoleUI(console, quiet=True, unattended=True)
        _banner(settings)
        while True:
            async with NanoMuseApp(settings, ui) as muse:
                active = muse.goals.list("active")
                console.print(f"[dim]{len(active)} active goal(s)[/dim]")
                for goal in active:
                    console.print(f"[bold]▶ {goal.id}: {goal.title}[/bold]")
                    try:
                        from nanomuse import prompts

                        summary = await muse.advance_goal(goal.id, source="cli_daemon")
                        _quiet, shown = prompts.split_quiet(summary or "")
                        if shown:
                            console.print(shown)
                    except Exception as exc:  # noqa: BLE001
                        console.print(f"[red]{goal.id} failed: {exc}[/red]")
            if once:
                return
            await asyncio.sleep(interval)

    _run_async(_loop())


@app.command()
def serve(
    config: ConfigOpt = None,
    host: Annotated[
        str | None,
        typer.Option("--host", help="Bind address (0.0.0.0 to reach it from your phone)"),
    ] = None,
    port: Annotated[int | None, typer.Option("--port", "-p", help="Port (default 8787)")] = None,
    no_auth: Annotated[
        bool, typer.Option("--no-auth", help="Disable the access token (local development only)")
    ] = False,
    no_qr: Annotated[bool, typer.Option("--no-qr", help="Do not print the QR code")] = False,
    auto: AutoOpt = False,
) -> None:
    """Run the always-on nanoMuse with the mobile-first web app (chat, goals, ideas, memory, approvals)."""
    settings = _settings(config, auto=auto)
    if no_auth:
        settings.server.auth = False
    _banner(settings)
    try:
        from nanomuse.server import serve as _serve
    except ImportError as exc:  # pragma: no cover
        console.print(
            f"[red]server dependencies missing: {exc}[/red]  →  pip install 'nanomuse[server]'"
        )
        raise typer.Exit(1) from exc
    try:
        _serve(settings, host=host, port=port, print_qr=not no_qr)
    except KeyboardInterrupt:  # pragma: no cover
        console.print("\n[yellow]stopped[/yellow]")
    except PermissionError as exc:
        console.print(
            f"[red]the data directory is not writable[/red] ({settings.data_dir}): {exc.strerror or exc}\n"
            "nanoMuse keeps its access token, timelines and vault there. Point NANOMUSE_DATA_DIR at a "
            "folder you can write to, or set server.token in config.toml."
        )
        raise typer.Exit(1) from exc


# ============================================================================ goals
def _print_goals(goals) -> None:  # noqa: ANN001
    if not goals:
        console.print("[dim]no goals[/dim]")
        return
    table = Table(title="Goals")
    table.add_column("id", style="cyan")
    table.add_column("title")
    table.add_column("category")
    table.add_column("status")
    table.add_column("progress")
    table.add_column("due")
    table.add_column("next step")
    for g in goals:
        nxt = g.next_step
        table.add_row(
            g.id,
            g.title,
            g.category or "-",
            g.status,
            g.progress,
            (g.due + (" [red]overdue[/red]" if g.overdue else "")) if g.due else "-",
            f"{nxt.idx}. {nxt.title}" if nxt else "-",
        )
    console.print(table)


@goals_app.command("list")
def goals_list(
    config: ConfigOpt = None,
    status: Annotated[
        str | None, typer.Option(help="Only this status: active | paused | done | cancelled")
    ] = None,
    category: Annotated[
        str | None, typer.Option(help="Only this category, e.g. health, finance, learning")
    ] = None,
) -> None:
    """List goals."""
    from nanomuse.goals import GoalStore

    s = _settings(config)
    _print_goals(GoalStore(s.goals_db).list(status, category))


@goals_app.command("show")
def goals_show(goal_id: str, config: ConfigOpt = None) -> None:
    """Show one goal with its steps and notes."""
    from nanomuse.goals import GoalStore

    s = _settings(config)
    goal = GoalStore(s.goals_db).get(goal_id)
    if not goal:
        console.print(f"[red]no goal {goal_id}[/red]")
        raise typer.Exit(1)
    console.print(goal.render())


@goals_app.command("add")
def goals_add(
    title: str,
    config: ConfigOpt = None,
    description: Annotated[str, typer.Option(help="A longer note on what the goal is about")] = "",
    step: Annotated[
        list[str] | None, typer.Option("--step", "-s", help="Plan step (repeatable)")
    ] = None,
    category: Annotated[
        str, typer.Option(help="health, finance, career, learning, relationships, family, …")
    ] = "",
    due: Annotated[str, typer.Option(help="Target date, YYYY-MM-DD")] = "",
    check_in: Annotated[
        str, typer.Option(help="Reminder cadence, e.g. 'daily 08:00' or 'weekly mon 09:00'")
    ] = "",
) -> None:
    """Create a goal manually."""
    from nanomuse.goals import GoalStore

    s = _settings(config)
    try:
        goal = GoalStore(s.goals_db).create(
            title, description, step or [], category=category, due=due, check_in=check_in
        )
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    console.print(goal.render())


@goals_app.command("run")
def goals_run(
    goal_id: str, config: ConfigOpt = None, auto: AutoOpt = False, show_thinking: ThinkOpt = False
) -> None:
    """Let the agent advance a goal now."""
    settings = _settings(config, auto)

    async def _run() -> None:
        from nanomuse import prompts
        from nanomuse.app import NanoMuseApp
        from nanomuse.console import ConsoleUI
        from nanomuse.schema import Role

        ui = ConsoleUI(console, show_thinking=show_thinking, name=settings.agent.name)
        _banner(settings)
        async with NanoMuseApp(settings, ui) as muse:
            summary = await muse.advance_goal(goal_id, source="cli_run")
            _quiet, shown = prompts.split_quiet(summary or "")
            if shown and (
                not muse.agent.messages
                or muse.agent.messages[-1].role != Role.ASSISTANT
                or not (muse.agent.messages[-1].content or "").strip()
            ):
                console.print(shown, soft_wrap=True)

    _run_async(_run())


@goals_app.command("status")
def goals_status(goal_id: str, status: str, config: ConfigOpt = None) -> None:
    """Set goal status: active | paused | done | cancelled."""
    from nanomuse.goals import GoalStore

    s = _settings(config)
    goal = GoalStore(s.goals_db).set_status(goal_id, status)
    console.print(goal.render() if goal else f"[red]no goal {goal_id}[/red]")


@goals_app.command("delete")
def goals_delete(goal_id: str, config: ConfigOpt = None) -> None:
    """Delete a goal."""
    from nanomuse.goals import GoalStore

    s = _settings(config)
    ok = GoalStore(s.goals_db).delete(goal_id)
    console.print("deleted" if ok else f"[red]no goal {goal_id}[/red]")


@goals_app.command("shadow")
def goals_shadow(
    config: ConfigOpt = None,
    goal_id: Annotated[
        str | None, typer.Option("--goal-id", help="Only runs for this goal")
    ] = None,
    limit: Annotated[int, typer.Option("--limit", min=1, help="Recent discrepancies to show")] = 20,
    json_output: Annotated[bool, typer.Option("--json", help="Print JSON")] = False,
) -> None:
    """Summarize the read-only goal shadow ledger without changing it."""
    from nanomuse.goals.shadow import summarize_shadow_runs

    s = _settings(config)
    db_path = s.goal_shadow_db
    try:
        summary = summarize_shadow_runs(db_path, goal_id=goal_id, limit=limit)
    except (sqlite3.Error, OSError) as exc:
        console.print(
            f"[red]cannot read shadow ledger {rich_escape(str(db_path))}: "
            f"{rich_escape(str(exc))}[/red]"
        )
        raise typer.Exit(1) from None

    if json_output:
        console.print_json(json.dumps(summary, ensure_ascii=False))
        return

    if not summary["exists"]:
        console.print(f"No shadow ledger at {rich_escape(str(db_path))}. Nothing was created.")
        return

    table = Table(title="Goal shadow")
    table.add_column("Metric")
    table.add_column("Value", justify="right")
    table.add_row("Ledger", rich_escape(str(db_path)))
    table.add_row("Runs", str(summary["total_runs"]))
    verdicts = ", ".join(
        f"{rich_escape(kind)} {count}" for kind, count in sorted(summary["by_verdict"].items())
    )
    table.add_row("By verdict", verdicts or "-")
    table.add_row("False completions (done + replan)", str(summary["false_completions"]))
    table.add_row("Unknown verdict runs", str(summary["unknown_runs"]))
    kinds = ", ".join(
        f"{rich_escape(kind)} {count}" for kind, count in summary["evidence_kinds"].items()
    )
    table.add_row("Evidence kinds", kinds)
    table.add_row("Conflicts", str(summary["conflicts"]))
    table.add_row("Observation loss", str(summary["observation_loss"]))
    table.add_row("Skipped records", str(summary["skipped_records"]))
    console.print(table)

    if summary["total_runs"] == 0:
        console.print("No shadow runs recorded.")
        return
    if not summary["recent_discrepancies"]:
        console.print("No recent done runs need review.")
        return

    recent = Table(title="Recent discrepancies")
    recent.add_column("Run")
    recent.add_column("Attempt", justify="right")
    recent.add_column("Verdict")
    recent.add_column("Decision")
    recent.add_column("Reason")
    for item in summary["recent_discrepancies"]:
        recent.add_row(
            rich_escape(str(item["run_id"])),
            str(item["attempt"]),
            rich_escape(str(item["verdict"])),
            rich_escape(str(item["decision"])),
            rich_escape(str(item["decision_reason"])),
        )
    console.print(recent)


@goals_contract_app.command("show")
def goals_contract_show(goal_id: str, config: ConfigOpt = None) -> None:
    """Show the host-confirmed evaluation contract for a goal."""
    from nanomuse.goals import GoalStore
    from nanomuse.goals.contracts import serialize_contract

    s = _settings(config)
    store: GoalStore | None = None
    try:
        store = GoalStore(s.goals_db)
        contract = store.get_contract(goal_id)
        if contract is None:
            console.print(f"[red]no contract for {goal_id}[/red]")
            raise typer.Exit(1)
        rendered = json.dumps(
            json.loads(serialize_contract(contract)), indent=2, ensure_ascii=False
        )
    except (OSError, json.JSONDecodeError, ValueError, sqlite3.Error) as exc:
        console.print(f"[red]{rich_escape(str(exc))}[/red]")
        raise typer.Exit(1) from None
    finally:
        if store is not None:
            store.close()
    typer.echo(rendered)


@goals_contract_app.command("set")
def goals_contract_set(
    goal_id: str,
    file: Annotated[Path, typer.Option("--file", help="Path to a contract JSON file.")],
    config: ConfigOpt = None,
) -> None:
    """Attach or revise a host-confirmed evaluation contract from a JSON file."""
    from nanomuse.goals import GoalStore
    from nanomuse.goals.evaluation import contract_from_dict

    s = _settings(config)
    store: GoalStore | None = None
    try:
        raw = json.loads(file.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("contract JSON must be an object")
        payload = dict(raw)
        payload.setdefault("goal_id", goal_id)
        store = GoalStore(s.goals_db)
        if "revision" not in payload:
            payload["revision"] = store.get_highest_contract_revision(goal_id) + 1
        contract = contract_from_dict(payload)
        store.set_contract(goal_id, contract)
    except (OSError, json.JSONDecodeError, ValueError, OverflowError, sqlite3.Error) as exc:
        console.print(f"[red]{rich_escape(str(exc))}[/red]")
        raise typer.Exit(1) from None
    finally:
        if store is not None:
            store.close()
    console.print(
        f"saved contract for {goal_id} (revision={contract.revision}, criteria={len(contract.criteria)})"
    )


@goals_contract_app.command("clear")
def goals_contract_clear(goal_id: str, config: ConfigOpt = None) -> None:
    """Remove the evaluation contract attached to a goal."""
    from nanomuse.goals import GoalStore

    s = _settings(config)
    store: GoalStore | None = None
    try:
        store = GoalStore(s.goals_db)
        ok = store.delete_contract(goal_id)
    except (OSError, sqlite3.Error) as exc:
        console.print(f"[red]{rich_escape(str(exc))}[/red]")
        raise typer.Exit(1) from None
    finally:
        if store is not None:
            store.close()
    if not ok:
        console.print(f"[red]no contract for {goal_id}[/red]")
        raise typer.Exit(1)
    console.print(f"cleared contract for {goal_id}")


# ============================================================================ calendar
def _calendar(config: Path | None):  # noqa: ANN202
    from nanomuse.calendar import CalendarFeeds
    from nanomuse.vault import CredentialVault

    s = _settings(config)
    vault = CredentialVault(s.vault_file, s.vault_key_file)
    return s, CalendarFeeds(s.connectors.calendar, vault=vault, cache_file=s.calendar_cache)


@calendar_app.command("agenda")
def calendar_agenda(
    config: ConfigOpt = None,
    day: Annotated[str, typer.Option(help="'today', 'tomorrow' or YYYY-MM-DD")] = "today",
    days: Annotated[int, typer.Option(min=1, max=31, help="How many days from --day")] = 1,
    refresh: Annotated[
        bool, typer.Option("--refresh", help="Fetch the feeds even if fresh")
    ] = False,
) -> None:
    """What is on the calendar, grouped by day."""
    from nanomuse.tools.calendar_tool import _parse_day

    s, feeds = _calendar(config)
    if not feeds.configured:
        console.print("[yellow]no calendar feeds; `nanomuse calendar add NAME URL`[/yellow]")
        raise typer.Exit(1)
    _run_async(feeds.refresh(force=refresh))
    today = datetime.now(feeds.tz).date()
    try:
        start = _parse_day(day, today)
    except ValueError:
        console.print(f"[red]not a day: {day}[/red]")
        raise typer.Exit(1) from None
    console.print(feeds.render(feeds.agenda(start, days), today), markup=False)
    for state in feeds.states.values():
        if state.error:
            console.print(f"[yellow]{state.name}: {state.error}[/yellow]")


@calendar_app.command("free")
def calendar_free(
    config: ConfigOpt = None,
    day: Annotated[str, typer.Option(help="'today', 'tomorrow' or YYYY-MM-DD")] = "today",
    minutes: Annotated[int, typer.Option(min=5, help="Shortest gap worth listing")] = 30,
) -> None:
    """Free gaps in the working hours of a day."""
    from nanomuse.tools.calendar_tool import _parse_day

    s, feeds = _calendar(config)
    if not feeds.configured:
        console.print("[yellow]no calendar feeds; `nanomuse calendar add NAME URL`[/yellow]")
        raise typer.Exit(1)
    _run_async(feeds.refresh())
    today = datetime.now(feeds.tz).date()
    d = _parse_day(day, today)
    cal = s.connectors.calendar
    slots = feeds.free_slots(d, minutes, cal.day_start, cal.day_end)
    if not slots:
        console.print(
            f"[dim]no gap of {minutes}+ min on {d:%a %Y-%m-%d} ({cal.day_start}–{cal.day_end})[/dim]"
        )
        return
    for sl in slots:
        console.print(f"{sl.start:%H:%M}–{sl.end:%H:%M}  ({sl.minutes} min)")


@calendar_app.command("feeds")
def calendar_feeds(config: ConfigOpt = None) -> None:
    """The connected calendars and when they were last read."""
    s, feeds = _calendar(config)
    if not s.connectors.calendar.feeds:
        console.print("[dim]no calendar feeds[/dim]")
        return
    table = Table(title="Calendar feeds" + ("" if s.connectors.calendar.enabled else " (off)"))
    table.add_column("name", style="cyan")
    table.add_column("link")
    table.add_column("events")
    table.add_column("read")
    table.add_column("error")
    status = {f["name"]: f for f in feeds.status()["feeds"]}
    for f in s.connectors.calendar.feeds:
        st = status.get(f.name, {})
        link = f.url if "{{vault:" in f.url else (f.url[:40] + "…" if len(f.url) > 40 else f.url)
        table.add_row(
            f.name,
            link,
            str(st.get("events", 0)),
            st.get("fetched_at") or "-",
            st.get("error") or "",
        )
    console.print(table)


@calendar_app.command("add")
def calendar_add(name: str, url: str, config: ConfigOpt = None) -> None:
    """Connect a calendar by its private .ics link (or a path to an .ics file).

    The link is kept in the vault; app-settings.json refers to it as {{vault:CALENDAR_NAME}}.
    """
    import re

    from nanomuse.config import apply_app_settings, load_app_settings, save_app_settings
    from nanomuse.vault import CredentialVault

    s = _settings(config)
    secret = "CALENDAR_" + (re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_") or "FEED")
    CredentialVault(s.vault_file, s.vault_key_file).set(secret, url.strip())
    data = load_app_settings(s.data_dir)
    cal = dict(data.get("calendar") or {})
    feeds = [f for f in cal.get("feeds") or [] if f.get("name") != name]
    feeds.append({"name": name, "url": f"{{{{vault:{secret}}}}}"})
    cal["feeds"], cal["enabled"] = feeds, True
    data["calendar"] = cal
    save_app_settings(s.data_dir, data)
    apply_app_settings(s, {"calendar": cal})
    _, reader = _calendar(config)
    status = asyncio.run(reader.refresh(force=True))
    st: dict[str, Any] = next((f for f in status["feeds"] if f["name"] == name), {})
    if st.get("error"):
        console.print(f"[yellow]added, but reading it failed: {st['error']}[/yellow]")
        raise typer.Exit(1)
    console.print(f"[green]added {name}: {st.get('events', 0)} events[/green]")


@calendar_app.command("remove")
def calendar_remove(name: str, config: ConfigOpt = None) -> None:
    """Disconnect a calendar added with `calendar add` (feeds in config.toml are removed there)."""
    import re

    from nanomuse.config import load_app_settings, save_app_settings
    from nanomuse.vault import CredentialVault

    s = _settings(config)
    data = load_app_settings(s.data_dir)
    cal = dict(data.get("calendar") or {})
    feeds = cal.get("feeds") or []
    if not any(f.get("name") == name for f in feeds):
        console.print(f"[red]no calendar '{name}' was added from the app or the CLI[/red]")
        raise typer.Exit(1)
    cal["feeds"] = [f for f in feeds if f.get("name") != name]
    data["calendar"] = cal
    save_app_settings(s.data_dir, data)
    secret = "CALENDAR_" + (re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_") or "FEED")
    CredentialVault(s.vault_file, s.vault_key_file).delete(secret)
    console.print(f"removed {name}")


# ============================================================================ contacts
def _contacts(config: Path | None):  # noqa: ANN202
    from nanomuse.contacts import ContactBook
    from nanomuse.vault import CredentialVault

    s = _settings(config)
    vault = CredentialVault(s.vault_file, s.vault_key_file)
    return s, ContactBook(
        s.connectors.contacts,
        vault=vault,
        own_file=s.contacts_file,
        cache_file=s.contacts_cache,
    )


@contacts_app.command("search")
def contacts_search(
    query: str,
    config: ConfigOpt = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help="At most this many people")] = 8,
) -> None:
    """Find people by name, nickname, company, email or phone, as the agent does."""
    _, book = _contacts(config)
    hits = book.search(query, limit=limit)
    if not hits:
        console.print(f"[dim]no one matching '{query}' ({len(book)} people)[/dim]")
        raise typer.Exit(1)
    console.print(book.render(hits), markup=False)  # ids in [brackets] are not styles


@contacts_app.command("list")
def contacts_list(
    config: ConfigOpt = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help="At most this many people")] = 20,
) -> None:
    """The first people alphabetically."""
    _, book = _contacts(config)
    people = sorted(book.contacts, key=lambda c: c.name.lower())[:limit]
    if not people:
        console.print("[dim]the address book is empty[/dim]")
        return
    console.print(f"[dim]{len(book)} people; the first {len(people)}[/dim]")
    console.print(book.render(people), markup=False)


@contacts_app.command("add")
def contacts_add(
    name: str,
    config: ConfigOpt = None,
    email: Annotated[str, typer.Option("--email", "-e", help="E-mail address")] = "",
    phone: Annotated[str, typer.Option("--phone", "-p", help="Phone number")] = "",
    org: Annotated[str, typer.Option("--org", help="Company or organisation")] = "",
    note: Annotated[str, typer.Option("--note", help="A line about them, e.g. 'landlord'")] = "",
    birthday: Annotated[str, typer.Option("--birthday", help="YYYY-MM-DD or MM-DD")] = "",
) -> None:
    """Put a person in the agent's own book (<data_dir>/contacts.vcf), or update them."""
    _, book = _contacts(config)
    try:
        contact = book.add(name, email=email, phone=phone, org=org, note=note, birthday=birthday)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    console.print(contact.render(), markup=False)


@contacts_app.command("sources")
def contacts_sources(config: ConfigOpt = None) -> None:
    """The connected address books and how many people each has."""
    from nanomuse.contacts import OWN

    s, book = _contacts(config)
    asyncio.run(book.refresh())
    status = {c["name"]: c for c in book.status()["sources"]}
    table = Table(
        title=f"Address books · {len(book)} people"
        + ("" if s.connectors.contacts.enabled else " (off)")
    )
    table.add_column("name", style="cyan")
    table.add_column("where")
    table.add_column("people")
    table.add_column("read")
    table.add_column("error")
    own = status.get(OWN, {})
    table.add_row(OWN, str(s.contacts_file), str(len(book.own)), own.get("fetched_at") or "-", "")
    for c in s.connectors.contacts.sources:
        st = status.get(c.name, {})
        where = c.url if "{{vault:" in c.url else (c.url[:40] + "…" if len(c.url) > 40 else c.url)
        table.add_row(
            c.name,
            where,
            str(st.get("contacts", 0)),
            st.get("fetched_at") or "-",
            st.get("error") or "",
        )
    console.print(table)


@contacts_app.command("add-source")
def contacts_add_source(name: str, url: str, config: ConfigOpt = None) -> None:
    """Connect a .vcf export: a path, or a link (kept in the vault as CONTACTS_NAME)."""
    import re

    from nanomuse.config import apply_app_settings, load_app_settings, save_app_settings
    from nanomuse.vault import CredentialVault

    s = _settings(config)
    url = url.strip()
    if url.startswith(("http://", "https://")):
        secret = "CONTACTS_" + (re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_") or "FEED")
        CredentialVault(s.vault_file, s.vault_key_file).set(secret, url)
        url = f"{{{{vault:{secret}}}}}"
    data = load_app_settings(s.data_dir)
    contacts = dict(data.get("contacts") or {})
    sources = [c for c in contacts.get("sources") or [] if c.get("name") != name]
    sources.append({"name": name, "url": url})
    contacts["sources"], contacts["enabled"] = sources, True
    data["contacts"] = contacts
    save_app_settings(s.data_dir, data)
    apply_app_settings(s, {"contacts": contacts})
    _, book = _contacts(config)
    status = asyncio.run(book.refresh(only=name))
    st: dict[str, Any] = next((c for c in status["sources"] if c["name"] == name), {})
    if st.get("error"):
        console.print(f"[yellow]added, but reading it failed: {st['error']}[/yellow]")
        raise typer.Exit(1)
    console.print(f"[green]added {name}: {st.get('contacts', 0)} people[/green]")


@contacts_app.command("remove-source")
def contacts_remove_source(name: str, config: ConfigOpt = None) -> None:
    """Disconnect an address book added with `add-source` or in the app."""
    import re

    from nanomuse.config import load_app_settings, save_app_settings
    from nanomuse.vault import CredentialVault

    s = _settings(config)
    data = load_app_settings(s.data_dir)
    contacts = dict(data.get("contacts") or {})
    sources = contacts.get("sources") or []
    if not any(c.get("name") == name for c in sources):
        console.print(f"[red]no address book '{name}' was added from the app or the CLI[/red]")
        raise typer.Exit(1)
    contacts["sources"] = [c for c in sources if c.get("name") != name]
    data["contacts"] = contacts
    save_app_settings(s.data_dir, data)
    secret = "CONTACTS_" + (re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_") or "FEED")
    CredentialVault(s.vault_file, s.vault_key_file).delete(secret)
    console.print(f"removed {name}")


# ============================================================================ reminders
@reminders_app.command("list")
def reminders_list(
    config: ConfigOpt = None,
    all: Annotated[bool, typer.Option("--all", help="Include recently finished ones")] = False,  # noqa: A002
) -> None:
    """List reminders and routines, soonest first."""
    from nanomuse.reminders import ReminderStore

    s = _settings(config)
    items = ReminderStore(s.reminders_db).list(None if all else "active")
    if not items:
        console.print("[dim]nothing scheduled[/dim]")
        return
    table = Table(title="Reminders")
    table.add_column("id", style="cyan")
    table.add_column("when")
    table.add_column("kind")
    table.add_column("text")
    table.add_column("status")
    for r in items:
        when = r.repeat or (
            datetime.fromisoformat(r.next_at).astimezone().strftime("%Y-%m-%d %H:%M")
            if r.next_at
            else "-"
        )
        table.add_row(r.id, when, r.kind, r.text, r.status)
    console.print(table)


@reminders_app.command("add")
def reminders_add(
    text: str,
    config: ConfigOpt = None,
    at: Annotated[str, typer.Option(help="One-off, local time: 'YYYY-MM-DD HH:MM'")] = "",
    repeat: Annotated[
        str, typer.Option(help="Routine: 'daily 08:00', 'weekdays 07:30', 'weekly mon 09:00'…")
    ] = "",
    task: Annotated[bool, typer.Option("--task", help="Do the work then, not just say it")] = False,
) -> None:
    """Schedule a reminder (or, with --task, a routine the agent carries out)."""
    from nanomuse.reminders import ReminderStore

    s = _settings(config)
    try:
        item = ReminderStore(s.reminders_db).create(
            text, at=at, repeat=repeat, kind="task" if task else "remind"
        )
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    console.print(item.render(), markup=False)


@reminders_app.command("cancel")
def reminders_cancel(reminder_id: str, config: ConfigOpt = None) -> None:
    """Cancel a reminder or routine."""
    from nanomuse.reminders import ReminderStore

    s = _settings(config)
    item = ReminderStore(s.reminders_db).cancel(reminder_id)
    if item is None:
        console.print(f"[red]no active reminder {reminder_id}[/red]")
        raise typer.Exit(1)
    console.print(item.render(), markup=False)


# ============================================================================ triggers
def _hook_url(s: Settings, tr: Any) -> str:
    """The webhook address as the running server would give it (the app shows the same)."""
    from nanomuse.server import lan_ip

    host = (
        s.server.host if s.server.host not in ("", "0.0.0.0", "::") else (lan_ip() or "127.0.0.1")
    )
    return f"http://{host}:{s.server.port}/api/hooks/{tr.id}?key={tr.secret}"


@triggers_app.command("list")
def triggers_list(
    config: ConfigOpt = None,
    all: Annotated[bool, typer.Option("--all", help="Include cancelled ones")] = False,  # noqa: A002
) -> None:
    """List triggers."""
    from nanomuse.triggers import TriggerStore

    s = _settings(config)
    items = TriggerStore(s.triggers_db).list(None if all else "active")
    if not items:
        console.print("[dim]no triggers[/dim]")
        return
    table = Table(title="Triggers")
    table.add_column("id", style="cyan")
    table.add_column("when")
    table.add_column("do")
    table.add_column("fired", justify="right")
    table.add_column("status")
    for tr in items:
        table.add_row(tr.id, tr.describe(), tr.text, str(tr.fired), tr.status)
    console.print(table)
    for tr in items:
        if tr.kind == "hook" and tr.status == "active":
            console.print(f"{tr.id}  POST {_hook_url(s, tr)}", markup=False, highlight=False)


@triggers_app.command("add")
def triggers_add(
    kind: Annotated[str, typer.Argument(help="mail | event | hook | device")],
    text: Annotated[str, typer.Argument(help="What to do each time it fires")],
    config: ConfigOpt = None,
    match: Annotated[
        str,
        typer.Option(
            help="Words that must all appear in the sender/subject (mail), title/place "
            "(event) or the device's name and kind (device); a name for a hook. "
            "Empty: anything."
        ),
    ] = "",
    lead: Annotated[int, typer.Option(help="event: minutes before the start")] = 30,
) -> None:
    """Add a trigger. Mail triggers need the email connector, event triggers a calendar,
    device triggers a signed-in Cloud account with the hub on."""
    from nanomuse.triggers import TriggerStore

    s = _settings(config)
    if kind == "mail" and not (s.connectors.email.enabled and s.connectors.email.imap_host):
        console.print("[red]the email connector is not set up (connectors.email)[/red]")
        raise typer.Exit(1)
    if kind == "event" and not (s.connectors.calendar.enabled and s.connectors.calendar.feeds):
        console.print("[red]no calendar feed is set up (connectors.calendar)[/red]")
        raise typer.Exit(1)
    if kind == "device":
        if not s.hub.enabled:
            console.print("[red]the hub is turned off (hub.enabled)[/red]")
            raise typer.Exit(1)
        from nanomuse.cloud import CLOUD_KEY
        from nanomuse.vault import CredentialVault

        if not CredentialVault(s.vault_file, s.vault_key_file).get(CLOUD_KEY):
            # the same gate as the app and the server (NanoMuseApp.trigger_kinds): with no
            # Cloud key no hub session opens, so the trigger would never fire
            console.print("[red]join the hub first: sign in to nanoMuse Cloud in the app[/red]")
            raise typer.Exit(1)
    try:
        item = TriggerStore(s.triggers_db).create(kind, text, match=match, lead_minutes=lead)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    console.print(item.render(), markup=False)
    if item.kind == "hook":
        console.print(f"POST {_hook_url(s, item)}", markup=False, highlight=False)


@triggers_app.command("cancel")
def triggers_cancel(trigger_id: str, config: ConfigOpt = None) -> None:
    """Cancel a trigger."""
    from nanomuse.triggers import TriggerStore

    s = _settings(config)
    item = TriggerStore(s.triggers_db).cancel(trigger_id)
    if item is None:
        console.print(f"[red]no active trigger {trigger_id}[/red]")
        raise typer.Exit(1)
    console.print(item.render(), markup=False)


# ============================================================================ memory
def _print_memories(items) -> None:  # noqa: ANN001
    if not items:
        console.print("[dim]no memories[/dim]")
        return
    table = Table(title="Memories")
    table.add_column("id", style="cyan")
    table.add_column("category")
    table.add_column("content")
    table.add_column("created", style="dim")
    for m in items:
        table.add_row(m.id, m.category, m.content, m.created_at[:10])
    console.print(table)


@memory_app.command("list")
def memory_list(config: ConfigOpt = None) -> None:
    """List everything the agent remembers."""
    from nanomuse.memory import MemoryStore

    s = _settings(config)
    _print_memories(MemoryStore(s.memory_db).all())


@memory_app.command("add")
def memory_add(
    content: str,
    config: ConfigOpt = None,
    category: Annotated[
        str, typer.Option(help="profile | preference | contact | project | routine | other")
    ] = "profile",
) -> None:
    """Add a memory manually."""
    from nanomuse.memory import MemoryStore

    s = _settings(config)
    item = MemoryStore(s.memory_db).add(content, category, source="user")
    console.print(item.render())


@memory_app.command("recall")
def memory_recall(
    query: str,
    config: ConfigOpt = None,
    limit: Annotated[int, typer.Option(help="At most this many memories")] = 10,
) -> None:
    """What the agent would recall for a message: keyword hits and, when an embedding endpoint is set up, hits by meaning, fused, with each memory's closeness shown."""
    from nanomuse.app import NanoMuseApp
    from nanomuse.console import ConsoleUI

    s = _settings(config)
    app_ = NanoMuseApp(s, ConsoleUI(console))

    async def go() -> None:
        try:
            store = app_.memory
            if store is None:
                console.print("[dim]memory is off[/dim]")
                return
            hits = await store.search_async(query, limit=limit)
            closeness: dict[str, float] = {}
            if store.index is not None:
                closeness = {
                    m.id: score for score, m in await store.index.closest(query, limit=1000)
                }
                console.print(
                    f"[dim]by meaning: {app_.embedder.status if app_.embedder else 'off'}[/dim]"
                )
            else:
                console.print("[dim]by keyword only (memory.embeddings = off)[/dim]")
            if not hits:
                console.print("[dim]nothing recalled[/dim]")
                return
            table = Table(title=f"Recalled for {query!r}")
            table.add_column("id", style="cyan")
            table.add_column("category")
            table.add_column("content")
            if closeness:
                table.add_column("closeness", justify="right", style="dim")
            for m in hits:
                row = [m.id, m.category, m.content]
                if closeness:
                    row.append(f"{closeness.get(m.id, 0.0):.2f}")
                table.add_row(*row)
            console.print(table)
        finally:
            await app_.close()

    asyncio.run(go())


@memory_app.command("forget")
def memory_forget(target: str, config: ConfigOpt = None) -> None:
    """Forget by id (m_xxx) or by matching text."""
    from nanomuse.memory import MemoryStore

    s = _settings(config)
    store = MemoryStore(s.memory_db)
    if target.startswith("m_"):
        console.print("forgotten" if store.forget(target) else "not found")
    else:
        console.print(f"forgot {store.forget_matching(target)} memories")


@memory_app.command("tidy")
def memory_tidy(
    config: ConfigOpt = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show what would change without changing it")
    ] = False,
) -> None:
    """Merge lines that say the same thing, keep the newer fact, drop what was never a fact.

    The model proposes, nanoMuse checks (nothing invented, nothing you wrote dropped), and every change is logged so `memory restore` can undo it.
    """
    from nanomuse.app import NanoMuseApp
    from nanomuse.console import ConsoleUI
    from nanomuse.memory import tidy

    s = _settings(config)
    muse = NanoMuseApp(s, ConsoleUI(console))  # resolves a key kept in the vault
    if muse.memory is None:
        console.print("[red]memory is disabled in the config[/red]")
        raise typer.Exit(1)
    store = muse.memory

    async def go() -> None:
        try:
            report = await tidy(store, muse.llm, dry_run=dry_run)
        finally:
            await muse.close()
        lines = report.lines()
        if not lines:
            console.print(f"[dim]{report.considered} memories, nothing to tidy.[/dim]")
        for line in lines:
            console.print(f" - {line}")
        for why in report.skipped:
            console.print(f"[dim] · not applied: {why}[/dim]")
        if report.more:
            console.print("[dim]more was proposed; the next pass continues.[/dim]")
        if not dry_run and report.changed:
            console.print(
                f"[green]{report.changed} change(s); undo with `nanomuse memory changes` / `memory restore <id>`.[/green]"
            )

    _run_async(go())


@memory_app.command("changes")
def memory_changes(
    config: ConfigOpt = None,
    limit: Annotated[int, typer.Option(help="At most this many changes")] = 20,
) -> None:
    """What tidy-ups and updates changed, newest first."""
    from nanomuse.memory import MemoryStore

    s = _settings(config)
    changes = MemoryStore(s.memory_db).history(limit)
    if not changes:
        console.print("[dim]no changes logged[/dim]")
        return
    table = Table(title="Memory changes")
    table.add_column("id", style="cyan")
    table.add_column("when", style="dim")
    table.add_column("change")
    for c in changes:
        before = " + ".join(m.content for m in c.before)
        after = c.after.content if c.after else "(none)"
        state = " [dim](restored)[/dim]" if c.restored else ""
        table.add_row(c.id, c.at[:16].replace("T", " "), f"{c.action}: {before} → {after}{state}")
    console.print(table)


@memory_app.command("restore")
def memory_restore(change_id: str, config: ConfigOpt = None) -> None:
    """Undo one change by its id (c_xxx): the old lines come back, the new one goes."""
    from nanomuse.memory import MemoryStore

    s = _settings(config)
    change = MemoryStore(s.memory_db).restore(change_id)
    if change is None:
        console.print("[red]no such change[/red]")
        raise typer.Exit(1)
    console.print(f"restored: {' + '.join(m.content for m in change.before)}")


@memory_app.command("clear")
def memory_clear(
    config: ConfigOpt = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask for confirmation")] = False,
) -> None:
    """Delete all memories."""
    from nanomuse.memory import MemoryStore

    s = _settings(config)
    if not yes and not typer.confirm("Delete ALL memories?"):
        raise typer.Exit()
    console.print(f"deleted {MemoryStore(s.memory_db).clear()} memories")


# ============================================================================ skills
def _skills(config: Path | None):  # noqa: ANN202
    from nanomuse.skills import SkillLibrary

    s = _settings(config)
    return s, SkillLibrary(s.skills, own_dir=s.skills_dir)


@skills_app.command("list")
def skills_list(config: ConfigOpt = None) -> None:
    """Every skill: the built-in ones and yours (<data_dir>/skills)."""
    s, lib = _skills(config)
    table = Table(title=f"Skills · {len(lib)} on" + ("" if s.skills.enabled else " (skills off)"))
    table.add_column("name", style="cyan")
    table.add_column("from")
    table.add_column("on")
    table.add_column("description")
    for skill in lib.all():
        table.add_row(
            skill.name,
            skill.source,
            "yes" if skill.enabled else "no",
            skill.description[:100] + ("…" if len(skill.description) > 100 else ""),
        )
    console.print(table)
    for name, err in lib.errors.items():
        console.print(f"[yellow]{name}: {err}[/yellow]")
    console.print(f"[dim]yours live in {lib.own_dir}; start one in chat with /name[/dim]")


@skills_app.command("show")
def skills_show(name: str, config: ConfigOpt = None) -> None:
    """A skill's SKILL.md, as the model reads it."""
    _, lib = _skills(config)
    skill = lib.get(name)
    if skill is None:
        console.print(f"[red]no skill named '{name}'[/red]")
        raise typer.Exit(1)
    console.print(f"[dim]{skill.path / 'SKILL.md'} ({skill.source})[/dim]")
    console.print(skill.render(), markup=False)
    if skill.files:
        console.print("[dim]files:[/dim] " + ", ".join(str(f) for f in skill.files))


@skills_app.command("add")
def skills_add(source: str, config: ConfigOpt = None) -> None:
    """Add a skill from a SKILL.md file, a skill folder, or an https link (a raw file, or a GitHub folder/file page)."""
    _, lib = _skills(config)
    try:
        if source.startswith("https://"):
            from nanomuse.skills import fetch_skill_text

            name = lib.save_text(asyncio.run(fetch_skill_text(source))).name
        else:
            path = Path(source).expanduser()
            file = path / "SKILL.md" if path.is_dir() else path
            if not file.is_file():
                console.print(f"[red]{file} is not a file[/red]")
                raise typer.Exit(1)
            skill = lib.save_text(file.read_text("utf-8"), name=file.parent.name)
            # scripts/, references/, assets/ next to the file come along
            for sub in ("scripts", "references", "assets"):
                src = file.parent / sub
                if src.is_dir() and src.resolve() != (skill.path / sub).resolve():
                    import shutil

                    shutil.copytree(src, skill.path / sub, dirs_exist_ok=True)
            name = skill.name
    except (ValueError, OSError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    console.print(f"[green]added {name}[/green] → {lib.own_dir / name}")


@skills_app.command("new")
def skills_new(name: str, config: ConfigOpt = None) -> None:
    """Start a skill of your own: a SKILL.md to fill in, printed with its path."""
    from nanomuse.skills import NAME_RE, render_skill

    _, lib = _skills(config)
    name = name.strip().lower()
    if not NAME_RE.match(name):
        console.print("[red]a skill name is lowercase letters, digits and hyphens[/red]")
        raise typer.Exit(1)
    folder = lib.own_dir / name
    if (folder / "SKILL.md").exists():
        console.print(f"[red]{folder / 'SKILL.md'} exists[/red]")
        raise typer.Exit(1)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        render_skill(
            name,
            "What this does, and when to use it; the model picks the skill from this line.",
            "# " + name.replace("-", " ").capitalize() + "\n\n"
            "## Gather\n\n- What to read first, with which tools.\n\n"
            "## Do\n\n1. The steps, in order.\n2. What to produce (a file in the workspace?).\n\n"
            "## Finish\n\n- What to say in chat; what to ask; what never to do.\n",
        ),
        "utf-8",
    )
    console.print(
        f"[green]{folder / 'SKILL.md'}[/green]: edit it; the agent sees it on its next turn"
    )


@skills_app.command("remove")
def skills_remove(name: str, config: ConfigOpt = None) -> None:
    """Delete one of your skills (built-in ones are switched off with `disable`)."""
    _, lib = _skills(config)
    if not lib.remove(name):
        console.print(f"[red]no skill of yours named '{name}'[/red]")
        raise typer.Exit(1)
    console.print(f"[green]removed {name}[/green]")


def _set_skill(name: str, enabled: bool, config: Path | None) -> None:
    from nanomuse.config import load_app_settings, save_app_settings

    s, lib = _skills(config)
    if lib.set_enabled(name, enabled) is None:
        console.print(f"[red]no skill named '{name}'[/red]")
        raise typer.Exit(1)
    data = load_app_settings(s.data_dir)
    data["skills"] = {"disabled": list(s.skills.disabled)}
    save_app_settings(s.data_dir, data)
    console.print(f"[green]{name} is {'on' if enabled else 'off'}[/green]")


@skills_app.command("enable")
def skills_enable(name: str, config: ConfigOpt = None) -> None:
    """Switch a skill on."""
    _set_skill(name, True, config)


@skills_app.command("disable")
def skills_disable(name: str, config: ConfigOpt = None) -> None:
    """Switch a skill off (it leaves the model's list; the folder stays)."""
    _set_skill(name, False, config)


# ============================================================================ vault
@vault_app.command("set")
def vault_set(
    name: str,
    config: ConfigOpt = None,
    value: Annotated[
        str | None, typer.Option("--value", help="Secret value (prompted if omitted)")
    ] = None,
) -> None:
    """Store a secret. Reference it as {{vault:NAME}} in config; the model never sees it."""
    from nanomuse.vault import CredentialVault

    s = _settings(config)
    s.ensure_dirs()
    secret = (
        value
        if value is not None
        else Prompt.ask(f"Value for {name}", password=True, console=console)
    )
    CredentialVault(s.vault_file, s.vault_key_file).set(name, secret)
    console.print(f"stored [cyan]{name}[/cyan] → use it as [bold]{{{{vault:{name}}}}}[/bold]")


@vault_app.command("list")
def vault_list(config: ConfigOpt = None) -> None:
    """List secret names (never values)."""
    from nanomuse.vault import CredentialVault

    s = _settings(config)
    names = CredentialVault(s.vault_file, s.vault_key_file).names()
    console.print("\n".join(names) if names else "[dim]vault is empty[/dim]")


@vault_app.command("delete")
def vault_delete(name: str, config: ConfigOpt = None) -> None:
    """Delete a secret."""
    from nanomuse.vault import CredentialVault

    s = _settings(config)
    ok = CredentialVault(s.vault_file, s.vault_key_file).delete(name)
    console.print("deleted" if ok else "not found")


# ============================================================================ audit
def _print_audit(entries) -> None:  # noqa: ANN001
    if not entries:
        console.print("[dim]audit log is empty[/dim]")
        return
    table = Table(title="Audit trail")
    table.add_column("time", style="dim")
    table.add_column("event")
    table.add_column("detail")
    table.add_column("decision")
    for e in entries:
        detail = e.get("summary") or (e.get("content") or "")[:80]
        decision = e.get("decision", "")
        if decision == "deny":
            decision = f"[red]{decision}[/red]"
        elif e.get("approved"):
            decision = f"[green]{decision} (approved)[/green]"
        table.add_row(_local_time(e.get("ts", "")), e.get("event", ""), str(detail)[:100], decision)
    console.print(table)


def _local_time(ts: str) -> str:
    from datetime import datetime

    try:
        return datetime.fromisoformat(ts).astimezone().strftime("%m-%d %H:%M:%S")
    except ValueError:
        return ts[11:19]


@app.command()
def audit(
    config: ConfigOpt = None,
    n: Annotated[int, typer.Option("-n", help="Entries to show")] = 20,
    as_json: Annotated[bool, typer.Option("--json", help="Raw JSON lines")] = False,
) -> None:
    """Show the most recent audit entries."""
    from nanomuse.sentinel import AuditLog

    s = _settings(config)
    entries = AuditLog(s.audit_file).tail(n)
    if as_json:
        for e in entries:
            console.print_json(json.dumps(e, ensure_ascii=False))
    else:
        _print_audit(entries)


# ============================================================================ config
@config_app.command("init")
def config_init(
    path: Annotated[Path, typer.Option(help="Where to write config.toml")] = Path(
        "config/config.toml"
    ),
    force: bool = typer.Option(False, "--force", help="Overwrite existing file"),
) -> None:
    """Create a config.toml from the bundled example."""
    here = Path(__file__).resolve().parent
    candidates = [here / "config.example.toml", here.parent / "config" / "config.example.toml"]
    example = next((p for p in candidates if p.exists()), None)
    if path.exists() and not force:
        console.print(f"[yellow]{path} already exists (use --force to overwrite)[/yellow]")
        raise typer.Exit(1)
    path.parent.mkdir(parents=True, exist_ok=True)
    if example is not None:
        shutil.copy(example, path)
    else:  # no example shipped: write a minimal file
        path.write_text(
            '[llm]\nprovider = "openai"\nmodel = "deepseek-flash"\nbase_url = "https://api.deepseek.com"\n'
            'api_key = "${DEEPSEEK_API_KEY}"\n\n[sentinel]\nmode = "ask"\n',
            "utf-8",
        )
    console.print(f"wrote [cyan]{path}[/cyan]; edit llm.api_key / model, then run `nanomuse chat`")


@config_app.command("show")
def config_show(config: ConfigOpt = None) -> None:
    """Print the effective configuration (secrets masked)."""
    s = _settings(config)
    console.print_json(
        json.dumps(mask_secrets(s.model_dump(mode="json")), ensure_ascii=False, default=str)
    )


_SECRET_KEY_RE = re.compile(
    r"(api_key|password|passwd|secret|token|app_key|authorization|cookie|(^|[_-])key)$",
    re.IGNORECASE,
)


def mask_secrets(data: Any) -> Any:
    """The same structure with every value under a key that names a credential
    (``api_key``, ``password``, ``secret``, ``token``, any ``*_KEY`` an MCP server's ``env``
    carries, an ``Authorization`` header and the like) shortened to its first and last
    characters, in every section: the image and video slots, the mail account, the search
    connector and the chat channels hold keys too, not only ``[llm]``. A proxy URL keeps
    its host and loses its password. An MCP header can have any name, so only a complete
    vault reference can be shown in place of its value."""
    from nanomuse.server.connections import mask_proxy
    from nanomuse.vault.vault import PLACEHOLDER_RE

    if isinstance(data, dict):
        out: dict[str, Any] = {}
        for k, v in data.items():
            if k == "headers" and isinstance(v, dict):
                out[k] = {
                    name: value
                    if isinstance(value, str) and PLACEHOLDER_RE.fullmatch(value)
                    else "***"
                    for name, value in v.items()
                }
            elif isinstance(v, str) and v and _SECRET_KEY_RE.search(str(k)):
                out[k] = v if v.startswith("{{vault:") else _masked(v)
            elif isinstance(v, str) and str(k) == "proxy":
                out[k] = mask_proxy(v)
            else:
                out[k] = mask_secrets(v)
        return out
    if isinstance(data, list):
        return [mask_secrets(v) for v in data]
    return data


def _masked(value: str) -> str:
    return value[:4] + "…" + value[-2:] if len(value) > 8 else "***"


@config_app.command("path")
def config_path() -> None:
    """Show which config file would be used."""
    found = find_config_file()
    if found:
        console.print(str(found))
        return
    # no file: the data directory still follows NANOMUSE_DATA_DIR, as every command does
    data_dir = Path(os.environ.get("NANOMUSE_DATA_DIR") or DEFAULT_DATA_DIR).expanduser()
    console.print(f"[dim]none found (defaults + env). Data dir: {data_dir}[/dim]")


# ============================================================================ phone
def _traces_dir(s: Settings) -> Path:
    return s.data_dir / "phone-traces"


@phone_app.command("traces")
def phone_traces(
    config: ConfigOpt = None,
    limit: Annotated[int, typer.Option(help="At most this many tasks")] = 20,
) -> None:
    """The phone tasks on record, newest first: what was asked, how it ended, how many steps."""
    from nanomuse.phone.trace import list_traces

    s = _settings(config)
    items = list_traces(_traces_dir(s))[:limit]
    if not items:
        console.print(
            "[dim]No phone traces yet. They appear once phone_task has run; "
            f"they live in {_traces_dir(s)}[/dim]"
        )
        return
    table = Table(title="Phone traces")
    table.add_column("id", style="cyan", no_wrap=True)
    table.add_column("when", no_wrap=True)
    table.add_column("status")
    table.add_column("steps", justify="right")
    table.add_column("goal")
    for item in items:
        started = item.get("started")
        when = datetime.fromtimestamp(started).strftime("%m-%d %H:%M") if started else ""
        goal = item["goal"] if len(item["goal"]) <= 70 else item["goal"][:69] + "…"
        table.add_row(item["id"], when, item["status"], str(item["steps"]), goal)
    console.print(table)


@phone_app.command("trace")
def phone_trace(
    trace_id: Annotated[str, typer.Argument(help="A trace id from `nanomuse phone traces`.")],
    config: ConfigOpt = None,
    out: Annotated[
        Path | None,
        typer.Option(
            "--out", "-o", help="Write a self-contained HTML page here instead of a summary."
        ),
    ] = None,
) -> None:
    """One phone task step by step; with --out, an HTML page with every screen and where it tapped."""
    from nanomuse.phone.trace import read_trace, render_html

    s = _settings(config)
    path = _traces_dir(s) / f"{trace_id}.jsonl"
    records = read_trace(path) if path.exists() else []
    if not records:
        console.print(f"[red]No trace {trace_id!r} in {_traces_dir(s)}[/red]")
        raise typer.Exit(1)
    if out is not None:
        out.write_text(render_html(records), encoding="utf-8")
        console.print(f"wrote {out}")
        return
    for rec in records:
        kind = rec.get("kind")
        if kind == "task":
            console.print(f"[bold]{rec.get('goal', '')}[/bold]")
            if rec.get("app"):
                console.print(f"[dim]app: {rec['app']}[/dim]")
        elif kind == "step":
            screen = rec.get("screen") or {}
            shown = rec.get("params") or (rec.get("tool_call") or {}).get("arguments") or {}
            line = (
                f"[cyan]{rec.get('step', '?'):>3}[/cyan] {screen.get('app_name') or screen.get('app') or '?'}"
                f" · {rec.get('latency_ms', 0)} ms · {rec.get('action') or '(no action)'}"
            )
            console.print(line)
            console.print(f"      [dim]{json.dumps(shown, ensure_ascii=False)}[/dim]")
            if rec.get("error"):
                console.print(f"      [red]{rec['error']}[/red]")
        elif kind == "end":
            console.print(
                f"[bold]{rec.get('status')}[/bold] after {rec.get('steps')} steps, "
                f"{rec.get('seconds')} s: {rec.get('message', '')}"
            )


@app.command()
def version() -> None:
    """Print the version."""
    console.print(f"nanomuse {__version__}")


@app.command("watch-stdio", hidden=True)
def watch_stdio() -> None:
    """Serve a single bounded request from the desktop public watch reader."""
    from nanomuse.server.watch_stdio import main

    main()


@app.command()
def mcp(config: ConfigOpt = None) -> None:
    """Serve this computer's screen and hands over MCP on stdio (for the desktop app).

    Another host, such as nanoMuse on DeepSeek Harness (docs/harness.md), connects here. The connectors config.toml turns on (mailbox, calendar, contacts) are served too. Nothing is printed on stdout but the protocol; the hands, gui and connectors sections of the config are read when it exists."""
    import sys

    from nanomuse.bridge.mcp_server import connector_tools, hands_tools, serve
    from nanomuse.config import Settings

    try:
        settings = load_settings(config)
    except FileNotFoundError:
        settings = Settings()
    except (tomllib.TOMLDecodeError, ValidationError) as exc:
        print(f"nanomuse mcp: config.toml is not usable: {exc}", file=sys.stderr)
        raise typer.Exit(1) from exc
    try:
        settings.agent.workspace.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    _run_async(serve(hands_tools(settings) + connector_tools(settings)))


# ============================================================================ doctor
@app.command()
def doctor(
    config: ConfigOpt = None,
    no_model: Annotated[
        bool, typer.Option("--no-model", help="Do not call the model (offline check)")
    ] = False,
) -> None:
    """Check the installation: config, data, model, connectors. Paste the output into a bug report."""
    settings = _settings(config)
    _run_async(_doctor(settings, check_model=not no_model))


def _mark(ok: bool | None) -> str:
    return "[green]✓[/green]" if ok else ("[yellow]·[/yellow]" if ok is None else "[red]✗[/red]")


async def _doctor(settings: Settings, check_model: bool) -> None:
    import os
    import platform
    import sys

    from nanomuse.app import NanoMuseApp
    from nanomuse.console import ConsoleUI
    from nanomuse.logger import setup_logging
    from nanomuse.schema import Message
    from nanomuse.tools.browser import playwright_available

    # the report says each thing once: the INFO lines the app logs while it starts (the
    # embeddings probe, the tools) would repeat the rows below in another shape
    setup_logging("WARNING", settings.data_dir / "logs")
    problems: list[str] = []

    def line(ok: bool | None, text: str, problem: str | None = None) -> None:
        console.print(f" {_mark(ok)} {text}")
        if ok is False and problem:
            problems.append(problem)

    console.print(
        f"[bold magenta]nanomuse {__version__}[/bold magenta] · Python {platform.python_version()} · "
        f"{platform.system()} {platform.release()} · {sys.executable}"
    )
    line(settings.source != "defaults+env" or None, f"config: {settings.source}")
    if settings.source and settings.source != "defaults+env":
        try:
            stray = unknown_keys(read_toml(Path(settings.source)))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            stray = []
        if stray:
            shown = ", ".join(stray[:6]) + (" …" if len(stray) > 6 else "")
            line(
                False,
                f"config keys nothing reads (ignored): {shown}",
                f"config.toml has keys nothing reads: {shown} (a typo, or from another version)",
            )
    data_ok = os.access(settings.data_dir, os.W_OK)
    line(data_ok, f"data dir: {settings.data_dir}", "data dir is not writable")
    ws = settings.agent.workspace
    line(ws.is_dir(), f"workspace: {ws}", f"workspace {ws} does not exist")

    llm = settings.llm
    key = llm.api_key or ""
    key_state = "no key"
    app_: NanoMuseApp | None = None
    try:
        app_ = NanoMuseApp(settings, ConsoleUI(console))
    except Exception as exc:  # noqa: BLE001
        line(False, f"could not start: {type(exc).__name__}: {exc}", "the app does not start")
    if app_ is not None and key:
        if app_.vault.has_placeholders(key):
            resolved = app_.vault.resolve(key, strict=False)
            key_state = (
                "key in the vault"
                if not app_.vault.has_placeholders(resolved)
                else "key MISSING from the vault"
            )
        else:
            key_state = "key set"
    from nanomuse.llm.factory import llm_ready

    line(
        llm_ready(llm, app_.vault if app_ is not None else None, settings.data_dir),
        f"model: {llm.model} · {llm.provider} · {llm.base_url or 'provider default'} · "
        f"tools {llm.tool_mode} · {key_state}",
        "no usable API key (set llm.api_key, or enter it under Connections in the app)",
    )
    line(
        None,
        f"sentinel: {settings.sentinel.mode} mode · taint tracking {'on' if settings.sentinel.taint_tracking else 'off'}",
    )
    if app_ is not None and app_.memory is not None:
        emb = app_.embedder
        if emb is None or not emb.enabled:
            line(None, "recall by meaning: off (memory.embeddings = off) · keyword recall only")
        else:
            emb.reset()
            if emb.usable:
                await emb.embed(["probe"])
            st = app_.memory.index.status() if app_.memory.index else {}
            line(
                True if emb.available else (False if settings.memory.embeddings == "on" else None),
                f"recall by meaning: {emb.status}"
                + (
                    f" · {st.get('indexed', 0)}/{st.get('total', 0)} memories indexed"
                    if emb.available
                    else ""
                ),
                "memory.embeddings = on, but the embeddings endpoint cannot be used",
            )
    if app_ is not None:
        from nanomuse.search import WebSearchProvider

        web = WebSearchProvider(settings.connectors.search, vault=app_.vault)
        line(
            None if web.configured else False,
            f"web search: {web.describe()}"
            + ("" if web.configured else " · searches fall back to DuckDuckGo"),
            f"connectors.search.provider = {web.name}, but it is not configured",
        )
    if app_ is not None:
        box = app_.sandbox
        line(
            True if box.active else (False if settings.sandbox.mode == "bwrap" else None),
            f"sandbox: {box.status}",
            (
                "sandbox.mode = bwrap, but bubblewrap does not work here"
                if settings.sandbox.mode == "bwrap"
                else "commands run unboxed; on Linux, `apt install bubblewrap` gives each one its own namespace"
            ),
        )

    if app_ is None:
        _doctor_summary(problems)
        return
    try:
        try:
            await app_.start()
            mcp_ok: bool | None = True if settings.mcp.servers else None
        except Exception as exc:  # noqa: BLE001
            mcp_ok = False
            console.print(f"   [red]MCP: {type(exc).__name__}: {exc}[/red]")
        names = sorted(t.name for t in app_.tools if t.name not in {"terminate", "ask_user"})
        line(True, f"tools ({len(names)}): {', '.join(names)}")
        email = settings.connectors.email
        line(
            None,
            f"email: {'on' if email.enabled else 'off'}"
            + (f" · {email.imap_host} / {email.smtp_host}" if email.enabled else ""),
        )
        cal = settings.connectors.calendar
        if cal.enabled and cal.feeds:
            status = await app_.calendar.refresh()
            broken = [f for f in status["feeds"] if f["error"]]
            line(
                not broken,
                f"calendar: {len(cal.feeds)} feed(s), "
                f"{sum(f['events'] for f in status['feeds'])} events"
                + (
                    " · " + "; ".join(f"{f['name']}: {f['error']}" for f in broken)
                    if broken
                    else ""
                ),
                "a calendar feed could not be read",
            )
        else:
            line(None, "calendar: off")
        contacts = settings.connectors.contacts
        if contacts.enabled:
            status = await app_.contacts.refresh()
            broken = [c for c in status["sources"] if c["error"]]
            line(
                not broken,
                f"contacts: {status['count']} people"
                + (f" · {len(contacts.sources)} source(s)" if contacts.sources else "")
                + (f" · {len(app_.contacts.own)} added by the agent" if app_.contacts.own else "")
                + (
                    " · " + "; ".join(f"{c['name']}: {c['error']}" for c in broken)
                    if broken
                    else ""
                ),
                "an address book could not be read",
            )
        else:
            line(None, "contacts: off")
        if settings.skills.enabled:
            sk = app_.skills.status()
            line(
                not sk["errors"],
                f"skills: {sk['count']} on · {sk['built_in']} built-in, {sk['yours']} yours"
                + (
                    " · " + "; ".join(f"{n}: {e}" for n, e in sk["errors"].items())
                    if sk["errors"]
                    else ""
                ),
                "a skill folder could not be read",
            )
        else:
            line(None, "skills: off")
        triggers = app_.triggers.list("active")
        kinds = app_.trigger_kinds()
        orphans = [tr for tr in triggers if not kinds.get(tr.kind, True)]
        line(
            not orphans,
            f"triggers: {len(triggers)} active"
            + (
                " · "
                + ", ".join(
                    f"{k}: {sum(1 for t in triggers if t.kind == k)}"
                    for k in ("mail", "event", "hook")
                    if any(t.kind == k for t in triggers)
                )
                if triggers
                else ""
            )
            + (f" · {len(orphans)} without their connector" if orphans else ""),
            "a mail/event trigger needs its connector (email / calendar) to fire",
        )
        if settings.browser.enabled:
            line(
                playwright_available(),
                "browser: on"
                + ("" if playwright_available() else " · Playwright is not installed"),
                "browser.enabled but Playwright is missing: pip install 'nanomuse[browser]' && playwright install chromium",
            )
        else:
            line(None, "browser: off")
        line(
            mcp_ok,
            f"MCP servers: {len(settings.mcp.servers)}"
            + (
                f" ({', '.join(s.name for s in settings.mcp.servers)})"
                if settings.mcp.servers
                else ""
            ),
            "an MCP server did not connect",
        )
        line(
            None,
            "push notifications: "
            + (
                "keys ready · needs https:// or localhost"
                if (settings.data_dir / "push-vapid.json").exists()
                else "not set up yet (turned on from Settings in the app)"
            ),
        )
        if check_model:
            loop = asyncio.get_running_loop()
            started = loop.time()
            try:
                reply = await asyncio.wait_for(
                    app_.llm.ask([Message.user("Reply with the single word OK.")], tools=None),
                    timeout=45,
                )
                text = (reply.content or "").strip().replace("\n", " ")[:60]
                line(True, f"model call: {int((loop.time() - started) * 1000)} ms · {text!r}")
            except TimeoutError:
                line(False, "model call: no answer within 45 s", "the model did not answer")
            except Exception as exc:  # noqa: BLE001
                line(
                    False,
                    f"model call: {type(exc).__name__}: {str(exc)[:200]}",
                    "the model call failed",
                )
        else:
            line(None, "model call: skipped (--no-model)")
    finally:
        await app_.close()
    _doctor_summary(problems)


def _doctor_summary(problems: list[str]) -> None:
    if problems:
        console.print("\n[bold red]problems:[/bold red]")
        for p in problems:
            console.print(f" - {p}")
        raise typer.Exit(1)
    console.print("\n[green]all good.[/green]")


@migrate_app.command("account")
def migrate_account(
    to: str = typer.Option(None, help="Copy this installation's data to an account."),
    from_: str = typer.Option(
        None, "--from", help="Copy an account's data back to this installation."
    ),
    list_: bool = typer.Option(
        False, "--list", help="Show the accounts and how much each one holds."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Say what would be copied."),
    yes: bool = typer.Option(False, "--yes", help="Do not ask for confirmation."),
    data_dir: Path = typer.Option(
        ...,
        "--data-dir",
        help="The installation's data directory to work on. Required.",
    ),
    allow_real: bool = typer.Option(
        False,
        "--allow-real",
        help="Write to a real installation's data directory. Refused without this.",
    ),
    config: ConfigOpt = None,
) -> None:
    """Copy an installation's data to an account, and back.

    It copies, it never moves: the source stays where it was, so the way back is
    the same command with the other flag. Nothing is deleted. Every copy is read
    back and compared, and a copy that does not match is reported as failed.

    ``--data-dir`` is required and has no default: a migration that guessed which
    installation to rearrange would be a migration that could rearrange the wrong
    one. A real installation's data directory is refused unless ``--allow-real``
    is given as well.
    """
    from nanomuse.migration import AccountMigrator, ProtectedPath, account_digest

    root = Path(data_dir).expanduser().resolve()
    migrator = AccountMigrator(root)

    if list_:
        accounts = migrator.list_accounts()
        if not accounts:
            console.print("[yellow]no accounts yet[/yellow]")
            return
        for a in accounts:
            console.print(
                f"[bold]{a['account']}[/bold]  {a['files']} files, {a['bytes']} bytes  {a['path']}"
            )
        return

    if (to is None) == (from_ is None):
        console.print("[red]give one of --to or --from[/red]")
        raise typer.Exit(1)

    reverse = from_ is not None
    account = from_ if reverse else to
    assert account is not None
    if account != "local":
        account = account_digest(account)

    if dry_run:
        console.print(migrator.describe(account, reverse=reverse))
        return

    def ask(text: str) -> bool:
        console.print(text)
        return typer.confirm("copy these?")

    try:
        report = migrator.copy(
            account,
            reverse=reverse,
            confirm=None if yes else ask,
            allow_protected=allow_real,
        )
    except ProtectedPath as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    for name in report.copied:
        console.print(f"[green]copied[/green] {name}")
    for name in report.skipped:
        console.print(f"[yellow]skipped[/yellow] {name}")
    for name in report.failed:
        console.print(f"[red]failed[/red] {name}")
    for check in report.checks:
        mark = "[green]ok[/green]" if check.ok else "[red]not ok[/red]"
        console.print(f"{mark} {check.name}: {check.detail}")
    if report.backup:
        console.print(f"[yellow]what was overwritten is in[/yellow] {report.backup}")
    if not report.ok:
        raise typer.Exit(1)


@lab_app.command("status")
def lab_status(
    lab_root: Path = typer.Option(
        ...,
        "--lab-root",
        help="The lab's root directory. Required.",
    ),
) -> None:
    """Say where the lab is and whether it is unlocked."""
    root = Path(lab_root).expanduser().resolve()
    paths = LabPaths.for_root(root)
    # soft_wrap: a path that is wrapped over two lines cannot be copied.
    console.print(f"[bold]lab root:[/bold] {paths.root}", soft_wrap=True)
    console.print(f"[bold]data:[/bold]    {paths.data}", soft_wrap=True)
    console.print(f"[bold]workspace:[/bold] {paths.workspace}", soft_wrap=True)
    console.print(f"[bold]code:[/bold]    {paths.code}", soft_wrap=True)
    boundary = LabBoundary(root)
    if boundary.is_unlocked():
        console.print(
            "\n[green]unlocked.[/green] The lab may do more inside itself.", soft_wrap=True
        )
    else:
        state = boundary.switch_state()
        console.print(f"\n[yellow]locked.[/yellow] {state.get('reason', '')}", soft_wrap=True)


@lab_app.command("unlock")
def lab_unlock(
    lab_root: Path = typer.Option(
        ...,
        "--lab-root",
        help="The lab's root directory. Required.",
    ),
    confirm: str | None = typer.Option(
        None,
        "--confirm",
        help="Type the lab's absolute root path to confirm.",
    ),
) -> None:
    """Unlock the lab, so that it may do more inside itself.

    The lab's absolute root is printed first. A lab outside a temporary
    directory is refused: a lab is only unlocked where it can be thrown away.
    """
    root = Path(lab_root).expanduser().resolve()
    paths = LabPaths.for_root(root)

    # The root is printed before anything else happens, so that whoever runs this
    # sees which lab they are about to touch.
    console.print(f"[bold]lab root:[/bold] {paths.root}", soft_wrap=True)
    console.print(f"[bold]data:[/bold]    {paths.data}", soft_wrap=True)
    console.print(f"[bold]workspace:[/bold] {paths.workspace}", soft_wrap=True)

    preflight = lab_preflight(paths.root)
    if not preflight.allowed:
        console.print("\n[red]refused.[/red]", soft_wrap=True)
        for reason in preflight.reasons:
            console.print(f" - {reason}", soft_wrap=True)
        raise typer.Exit(1)

    typed = confirm
    if typed is None:
        typed = Prompt.ask(f"type the lab's root path to confirm ({paths.root})")
    if Path(typed).expanduser().resolve() != paths.root:
        console.print("\n[red]refused.[/red]", soft_wrap=True)
        console.print(" - the path typed does not match the lab's root", soft_wrap=True)
        raise typer.Exit(1)

    boundary = LabBoundary(paths.root)
    result = boundary.unlock(confirm_path=str(paths.root))
    if not result.allowed:
        console.print("\n[red]refused.[/red]", soft_wrap=True)
        for reason in result.reasons:
            console.print(f" - {reason}", soft_wrap=True)
        raise typer.Exit(1)
    for reason in result.reasons:
        console.print(f"[green]{reason}[/green]", soft_wrap=True)
    console.print(
        "\nThe lab may now do more inside itself. Deleting, sending data out and using a "
        "credential are still approved one at a time."
    )


@lab_app.command("lock")
def lab_lock(
    lab_root: Path = typer.Option(
        ...,
        "--lab-root",
        help="The lab's root directory. Required.",
    ),
) -> None:
    """Take the lab's unlock back."""
    root = Path(lab_root).expanduser().resolve()
    paths = LabPaths.for_root(root)
    console.print(f"[bold]lab root:[/bold] {paths.root}", soft_wrap=True)
    boundary = LabBoundary(paths.root)
    result = boundary.lock()
    for reason in result.reasons:
        console.print(f"[green]{reason}[/green]", soft_wrap=True)


def main() -> None:  # pragma: no cover
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
