"""Packaged startup: the desktop bundle's executable is the CLI itself.

In the packaged runtime ``sys.executable`` is the frozen ``nanomuse``
executable, whose entry point is the Typer CLI. Spawning the gatekeeper as
``<exe> -m nanomuse.sentinel.gatekeeper`` therefore died with ``No such
option: -m`` before the helper ever started. The supervisor now spawns the
hidden ``gatekeeper-serve`` subcommand in a frozen process and keeps ``-m``
for a real Python interpreter.

This machine has no desktop packaging environment, so nothing here builds
the bundle: the tests simulate the packaged argv shape (a shim executable
whose entry point is the CLI, and the bundle's own ``runtime_entry.py``)
and check the PyInstaller spec still collects what the child needs. A real
packaged build on Windows and macOS remains untested here.
"""

from __future__ import annotations

import os
import secrets
import stat
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from nanomuse.cli import app
from nanomuse.config import SentinelSettings
from nanomuse.sentinel.gatekeeper import GatekeeperClient, GatekeeperSupervisor
from tests.fake_keyring import FileKeyring, fake_keychain
from tests.test_gatekeeper import _socket_path, _spawn_key

ROOT = Path(__file__).resolve().parent.parent
_SUPPORTED = sys.platform in ("linux", "darwin", "win32")


@pytest.fixture(autouse=True)
def _fake_keychain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    with fake_keychain(monkeypatch, tmp_path):
        yield


def _supervisor(tmp_path: Path, **kwargs: object) -> GatekeeperSupervisor:
    return GatekeeperSupervisor(
        _socket_path(tmp_path),
        SentinelSettings(),
        tmp_path / "grants.json",
        tmp_path / "audit.jsonl",
        secrets.token_bytes(32),
        **kwargs,  # type: ignore[arg-type]
    )


def test_the_frozen_spawn_argv_uses_the_subcommand_not_dash_m(tmp_path: Path) -> None:
    sup = _supervisor(tmp_path, python="nanomuse", frozen=True)
    args = sup._spawn_args(tmp_path / "gatekeeper-settings.json")
    assert args[:2] == ["nanomuse", "gatekeeper-serve"]
    assert "-m" not in args
    assert args[2:] == [
        "--socket",
        str(sup.socket_path),
        "--settings",
        str(tmp_path / "gatekeeper-settings.json"),
        "--audit",
        str(tmp_path / "audit.jsonl"),
        "--grants",
        str(tmp_path / "grants.json"),
    ]


def test_the_interpreter_spawn_argv_keeps_dash_m(tmp_path: Path) -> None:
    sup = _supervisor(tmp_path, python=sys.executable, frozen=False)
    args = sup._spawn_args(tmp_path / "gatekeeper-settings.json")
    assert args[:3] == [sys.executable, "-m", "nanomuse.sentinel.gatekeeper"]


def test_the_cli_accepts_gatekeeper_serve_and_passes_flags_through() -> None:
    runner = CliRunner()
    # Missing required flags reach the gatekeeper's own argument parser,
    # which names them; the CLI must not reject the flags as its own.
    result = runner.invoke(app, ["gatekeeper-serve"])
    assert result.exit_code == 2
    assert "No such option" not in result.output
    assert "--socket" in result.output


def test_the_packaged_entry_point_accepts_gatekeeper_serve() -> None:
    # The bundle's entry point, run the way the frozen executable runs it:
    # argv[1] is the subcommand the supervisor passes when frozen.
    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/desktop-app/runtime_entry.py"), "gatekeeper-serve"],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=False,
    )
    assert result.returncode == 2, result.stdout + result.stderr
    assert "No such option" not in result.stdout + result.stderr
    assert "--socket" in result.stdout + result.stderr


@pytest.mark.skipif(not _SUPPORTED, reason="the gatekeeper needs a peer-naming channel")
@pytest.mark.skipif(sys.platform == "win32", reason="the shim executable needs a shebang")
async def test_a_frozen_shaped_executable_starts_the_gatekeeper(tmp_path: Path) -> None:
    """Simulate the packaged executable: a file whose entry point is the CLI.

    The supervisor spawns it frozen-shaped (``<shim> gatekeeper-serve ...``)
    and the helper must come up and answer, which is the exact startup that
    used to die with ``No such option: -m``."""
    shim = tmp_path / "nanomuse"
    shim.write_text(
        f"#!{sys.executable}\nfrom nanomuse.cli import main\nmain()\n",
        encoding="utf-8",
    )
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    sup = GatekeeperSupervisor(
        _socket_path(tmp_path),
        SentinelSettings(),
        tmp_path / "grants.json",
        tmp_path / "audit.jsonl",
        _spawn_key(secrets.token_bytes(32)),
        python=str(shim),
        frozen=True,
    )
    await sup.start()
    try:
        assert GatekeeperClient(sup.socket_path).ping() is True
    finally:
        await sup.stop()


def test_the_desktop_spec_collects_the_gatekeeper_and_keyring() -> None:
    spec = (ROOT / "scripts/desktop-app/nanomuse_runtime.spec").read_text("utf-8")
    # The child is this same executable re-entered through the CLI, so the
    # gatekeeper module and the keyring backends it reads its key through
    # must both be inside the bundle.
    assert 'collect_submodules("nanomuse")' in spec
    assert '"keyring"' in spec
    assert "runtime_entry.py" in spec


def test_the_fake_keychain_restores_the_previous_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The fake must not outlive its test: left installed, it points at a
    # tmp file that is gone, so later tests in the process would read an
    # empty keychain and fail to write one instead of reaching the real
    # backend. The autouse fixture has a fake installed already; entering
    # and leaving another must hand that one back, object for object.
    import keyring
    import keyring.core

    before = keyring.core._keyring_backend
    assert isinstance(before, FileKeyring)
    with fake_keychain(monkeypatch, tmp_path):
        assert isinstance(keyring.get_keyring(), FileKeyring)
        assert keyring.get_keyring() is not before
    assert keyring.core._keyring_backend is before
