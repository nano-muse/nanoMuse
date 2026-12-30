import json
import re
from pathlib import Path
from typing import Any

import typer
from typer.testing import CliRunner

from nanomuse import __version__
from nanomuse import config as config_module
from nanomuse.cli import app

runner = CliRunner()
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def plain(output: str) -> str:
    """CI terminals get colour codes from rich; compare on the text."""
    return _ANSI.sub("", output)


def test_version_flag_and_command_agree():
    for args in (["--version"], ["-V"], ["version"]):
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
        assert plain(result.output).strip() == f"nanomuse {__version__}"


def test_help_lists_the_version_flag():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "--version" in plain(result.output)


def test_a_config_that_cannot_be_decoded_is_named_without_a_traceback(tmp_path, monkeypatch):
    """A config.toml that is not decodable at all (a half-written file, bytes from another
    encoding) raised UnicodeDecodeError past the handler that names TOMLDecodeError, so the
    console showed a traceback from the loader instead of the one line that says which file is
    wrong."""
    cfg = tmp_path / "config.toml"
    cfg.write_bytes(b"data_dir = \x81\x40\n")  # not UTF-8: 0x81 is never a lead byte here
    monkeypatch.setenv("NANOMUSE_DATA_DIR", str(tmp_path / "data"))
    result = runner.invoke(app, ["doctor", "--no-model", "--config", str(cfg)])
    assert result.exit_code == 1
    out = plain(result.output)
    assert "config.toml is not valid TOML" in out and "config.toml" in out
    assert "Traceback" not in out


def test_doctor_reports_the_setup_without_calling_the_model(tmp_path, monkeypatch):
    for var in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "NANOMUSE_CONFIG"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)  # no ./config/config.toml here…
    monkeypatch.setattr(config_module, "DEFAULT_DATA_DIR", tmp_path / "home")  # …nor ~/.nanomuse/
    monkeypatch.setenv("NANOMUSE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NANOMUSE_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("NANOMUSE_LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("NANOMUSE_LLM_MODEL", "qwen3:8b")
    (tmp_path / "ws").mkdir()

    # a local model needs no key: everything checks out
    result = runner.invoke(app, ["doctor", "--no-model"])
    out = plain(result.output)
    assert result.exit_code == 0, out
    assert "qwen3:8b" in out and "all good" in out
    assert "reminders" in out and "shell" in out  # the tool list
    assert "skipped" in out
    assert "web search: DuckDuckGo (no key needed)" in out

    # a search provider without what it needs is a problem, said plainly
    monkeypatch.setenv("NANOMUSE_SEARCH_PROVIDER", "brave")
    out = plain(runner.invoke(app, ["doctor", "--no-model"]).output)
    assert "web search: Brave Search (no key) · searches fall back to DuckDuckGo" in out
    assert "connectors.search.provider = brave, but it is not configured" in out
    monkeypatch.delenv("NANOMUSE_SEARCH_PROVIDER")

    # a hosted endpoint without a key is a problem worth exit code 1
    monkeypatch.setenv("NANOMUSE_LLM_BASE_URL", "https://api.deepseek.com")
    result = runner.invoke(app, ["doctor", "--no-model"])
    out = plain(result.output)
    assert result.exit_code == 1, out
    assert "no usable API key" in out
    # the exit code is the whole message: click's Exit is a RuntimeError, and the
    # async runner's catch-all once printed it as "error: Exit: 1" under the summary
    assert "error:" not in out and "Exit" not in out


def test_the_report_prints_on_a_console_whose_code_page_is_not_utf8(tmp_path: Path) -> None:
    """A Chinese Windows console is code page 936, and the ✓ a report is made of is not in
    GBK: `nanomuse doctor > report.txt` died with a UnicodeEncodeError before printing
    anything. ``PYTHONIOENCODING=gbk`` is that console on any machine, so this runs on CI."""
    import os
    import subprocess
    import sys

    config = tmp_path / "config.toml"
    config.write_text(
        f'data_dir = "{(tmp_path / "data").as_posix()}"\n'
        f'[agent]\nworkspace = "{(tmp_path / "ws").as_posix()}"\n'
        f'[llm]\nbase_url = "http://localhost:11434/v1"\nmodel = "qwen3:8b"\n',
        "utf-8",
    )
    (tmp_path / "ws").mkdir()
    env = {**os.environ, "PYTHONIOENCODING": "gbk", "PYTHONUTF8": "0", "NO_COLOR": "1"}
    result = subprocess.run(
        [sys.executable, "-m", "nanomuse", "doctor", "--no-model", "--config", str(config)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=180,
    )
    assert "UnicodeEncodeError" not in result.stdout + result.stderr
    assert "✓" in result.stdout


def test_config_path_follows_the_data_dir_variable(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config_module, "DEFAULT_DATA_DIR", tmp_path / "home")
    monkeypatch.setenv("NANOMUSE_DATA_DIR", str(tmp_path / "elsewhere"))
    out = plain(runner.invoke(app, ["config", "path"]).output)
    # rich wraps a long path (the macOS runner's temp dir) at 80 columns; compare without
    unwrapped = re.sub(r"\s", "", out)
    assert "nonefound" in unwrapped and re.sub(r"\s", "", str(tmp_path / "elsewhere")) in unwrapped


def test_every_option_has_a_help_text():
    """`--help` of every command and subcommand explains each option; a bare column is a
    gap someone has to guess at. Also catches rich markup eating a `[section]` name."""
    # typer wraps click's classes (typer.core.TyperGroup is not a click.Group under
    # typer 0.27), so groups and options are told apart by shape, not by isinstance
    stack: list[tuple[list[str], Any]] = [([], typer.main.get_command(app))]
    seen = 0
    while stack:
        path, c = stack.pop()
        if isinstance(getattr(c, "commands", None), dict):
            for name, sub in c.commands.items():
                stack.append(([*path, name], sub))
            continue
        seen += 1
        for p in c.params:
            is_option = p.param_type_name == "option"
            if is_option and not getattr(p, "hidden", False) and not getattr(p, "help", None):
                raise AssertionError(f"{' '.join(path)}: option {p.opts} has no help text")
        out = plain(runner.invoke(app, [*path, "--help"]).output)
        assert "default:  proxy" not in out, " ".join(path)
    assert seen > 60


def test_doctor_names_config_keys_nothing_reads(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("NANOMUSE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NANOMUSE_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[llm]\nbase_url = "http://localhost:11434/v1"\nmodel = "qwen3:8b"\nmodle = "typo"\n'
    )
    result = runner.invoke(app, ["doctor", "--no-model", "--config", str(cfg)])
    out = plain(result.output)
    assert result.exit_code == 1, out
    assert "config keys nothing reads (ignored): llm.modle" in out
    assert "a typo" in out  # the problems list under the summary


def test_triggers_commands(tmp_path, monkeypatch):
    for var in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "NANOMUSE_CONFIG"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config_module, "DEFAULT_DATA_DIR", tmp_path / "home")
    monkeypatch.setenv("NANOMUSE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NANOMUSE_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()

    assert "no triggers" in plain(runner.invoke(app, ["triggers", "list"]).output)
    # mail and event triggers need their connector
    result = runner.invoke(app, ["triggers", "add", "mail", "summarise it", "--match", "landlord"])
    assert result.exit_code == 1 and "email connector" in plain(result.output)
    result = runner.invoke(app, ["triggers", "add", "event", "brief me", "--match", "review"])
    assert result.exit_code == 1 and "calendar" in plain(result.output)
    result = runner.invoke(app, ["triggers", "add", "sms", "x"])
    assert result.exit_code == 1 and "kind must be" in plain(result.output)

    result = runner.invoke(
        app, ["triggers", "add", "hook", "check that the site is up", "--match", "deploy"]
    )
    out = plain(result.output)
    assert result.exit_code == 0, out
    assert "when webhook “deploy” → check that the site is up" in out
    assert "POST http://" in out and "/api/hooks/t_" in out and "?key=" in out
    trigger_id = re.search(r"\[(t_[0-9a-f]+)\]", out).group(1)

    out = plain(runner.invoke(app, ["triggers", "list"]).output)
    assert (
        trigger_id in out and "webhook “deploy”" in out and f"/api/hooks/{trigger_id}?key=" in out
    )
    out = plain(runner.invoke(app, ["doctor", "--no-model"]).output)
    assert "triggers: 1 active · hook: 1" in out

    result = runner.invoke(app, ["triggers", "cancel", trigger_id])
    assert result.exit_code == 0 and "(cancelled" in plain(result.output)
    assert runner.invoke(app, ["triggers", "cancel", trigger_id]).exit_code == 1
    assert "no triggers" in plain(runner.invoke(app, ["triggers", "list"]).output)
    assert trigger_id in plain(runner.invoke(app, ["triggers", "list", "--all"]).output)

    # A device trigger needs a signed-in Cloud account as well as the hub: without the
    # key no hub session opens, so the trigger could never fire. The command used to
    # write one anyway, while the app and the server refused the same kind.
    result = runner.invoke(app, ["triggers", "add", "device", "say hi", "--match", "pixel"])
    assert result.exit_code == 1 and "join the hub first" in plain(result.output)
    assert "no triggers" in plain(runner.invoke(app, ["triggers", "list"]).output)

    from nanomuse.cloud import CLOUD_KEY
    from nanomuse.vault import CredentialVault

    CredentialVault(tmp_path / "data" / "vault.enc", tmp_path / "data" / "vault.key").set(
        CLOUD_KEY, "cloud-key-for-the-test"
    )
    result = runner.invoke(app, ["triggers", "add", "device", "say hi", "--match", "pixel"])
    assert result.exit_code == 0, plain(result.output)
    assert "device “pixel” coming online" in plain(result.output)


def test_phone_trace_commands(tmp_path, monkeypatch):
    for var in ("DEEPSEEK_API_KEY", "OPENAI_API_KEY", "NANOMUSE_CONFIG"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config_module, "DEFAULT_DATA_DIR", tmp_path / "home")
    monkeypatch.setenv("NANOMUSE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NANOMUSE_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()

    assert "No phone traces yet" in plain(runner.invoke(app, ["phone", "traces"]).output)
    assert runner.invoke(app, ["phone", "trace", "pt-nope"]).exit_code == 1

    traces = tmp_path / "data" / "phone-traces"
    traces.mkdir(parents=True)
    records = [
        {
            "kind": "task",
            "id": "pt-1",
            "goal": "查明天的高铁",
            "app": "铁路12306",
            "t": 1758600000.0,
        },
        {
            "kind": "step",
            "step": 1,
            "t": 1758600002.0,
            "latency_ms": 1200,
            "screen": {"app": "railway12306", "app_name": "铁路12306", "width": 360, "height": 800},
            "thought": "先点出发地",
            "action": "点击「上海」。",
            "tool_call": {
                "name": "mobile_use",
                "arguments": {"action": "click", "coordinate": [0.1, 0.2]},
            },
            "params": {"action": "tap", "x": 36, "y": 160, "label": "点击「上海」。"},
        },
        {
            "kind": "end",
            "status": "done",
            "message": "G1 06:30",
            "steps": 1,
            "seconds": 3.1,
            "t": 1758600004.0,
        },
    ]
    (traces / "pt-1.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", encoding="utf-8"
    )

    out = plain(runner.invoke(app, ["phone", "traces"]).output)
    assert "pt-1" in out and "done" in out and "查明天的高铁" in out

    out = plain(runner.invoke(app, ["phone", "trace", "pt-1"]).output)
    assert "点击「上海」。" in out and '"x": 36' in out and "G1 06:30" in out

    page = tmp_path / "trace.html"
    assert runner.invoke(app, ["phone", "trace", "pt-1", "-o", str(page)]).exit_code == 0
    html = page.read_text(encoding="utf-8")
    assert "查明天的高铁" in html and "点击「上海」。" in html and "G1 06:30" in html


def test_config_show_hides_custom_mcp_headers_except_complete_references(tmp_path, monkeypatch):
    monkeypatch.setenv("NANOMUSE_DATA_DIR", str(tmp_path / "data"))
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[[mcp.servers]]\nname = "board"\nurl = "https://board.example.org/mcp"\n'
        '[mcp.servers.headers]\nX-Workspace = "private workspace"\n'
        'Authorization = "Bearer local value"\nX-Preview = "{{vault:BOARD}} extra"\n'
        'X-Account = "{{vault:BOARD}}"\n'
    )
    result = runner.invoke(app, ["config", "show", "--config", str(cfg)])
    assert result.exit_code == 0, result.output
    output = plain(result.output)
    for name in ("X-Workspace", "Authorization", "X-Preview"):
        assert f'"{name}": "***"' in output
    assert '"X-Account": "{{vault:BOARD}}"' in output


def test_config_show_masks_every_credential(tmp_path, monkeypatch):
    from nanomuse.cli import mask_secrets

    monkeypatch.setenv("NANOMUSE_DATA_DIR", str(tmp_path / "data"))
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[llm]\napi_key = "sk-chat-0123456789"\n'
        '[image]\napi_key = "sk-image-0123456789"\n'
        '[connectors.email]\npassword = "hunter2-app-password"\n'
        '[connectors.search]\nprovider = "brave"\napi_key = "brave-0123456789"\n'
        '[gui]\napi_key = "{{vault:GUI_KEY}}"\n'
    )
    result = runner.invoke(app, ["config", "show", "--config", str(cfg)])
    out = result.output
    assert result.exit_code == 0, out
    for secret in (
        "sk-chat-0123456789",
        "sk-image-0123456789",
        "hunter2-app-password",
        "brave-0123456789",
    ):
        assert secret not in out, secret
    assert "sk-c…89" in out and "{{vault:GUI_KEY}}" in out  # a placeholder is not a secret
    assert mask_secrets({"a": {"token": "short"}, "b": [{"client_secret": "x" * 20}]}) == {
        "a": {"token": "***"},
        "b": [{"client_secret": "xxxx…xx"}],
    }
    # an MCP server's env, a custom header and a proxy with a password hold secrets too
    masked = mask_secrets(
        {
            "env": {"AMAP_KEY": "amap-0123456789", "HOME": "/home/me"},
            "extra_headers": {"Authorization": "Bearer abcdefghijkl", "X-Api-Key": "xk-0123456789"},
            "proxy": "http://user:hunter2@proxy.example:3128",
        }
    )
    assert masked["env"] == {"AMAP_KEY": "amap…89", "HOME": "/home/me"}
    assert masked["extra_headers"] == {"Authorization": "Bear…kl", "X-Api-Key": "xk-0…89"}
    assert "hunter2" not in masked["proxy"] and "proxy.example:3128" in masked["proxy"]


def _audit_verify(tmp_path, monkeypatch, audit_file):
    """`nanomuse audit --verify` against a config pointing at ``audit_file``."""
    import sys

    cfg = tmp_path / "config.toml"
    cfg.write_text(
        f"data_dir = {json.dumps(str(tmp_path / 'data'))}\n"
        f"[sentinel]\naudit_file = {json.dumps(str(audit_file))}\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("NANOMUSE_CONFIG", raising=False)
    monkeypatch.delenv("NANOMUSE_DATA_DIR", raising=False)
    monkeypatch.setitem(sys.modules, "keyring", None)  # no OS keychain in tests
    return runner.invoke(app, ["audit", "--verify", "--config", str(cfg)])


def _signed_log(tmp_path):
    from nanomuse.sentinel.audit import AuditLog, HmacSigner

    path = tmp_path / "audit.jsonl"
    AuditLog(path, signer=HmacSigner(bytes(range(32)))).record("tool_call", tool="shell")
    return path


def test_audit_verify_names_a_missing_log_instead_of_reporting_success(tmp_path, monkeypatch):
    monkeypatch.delenv("NANOMUSE_AUDIT_KEY", raising=False)
    missing = tmp_path / "nope" / "audit.jsonl"
    result = _audit_verify(tmp_path, monkeypatch, missing)
    out = " ".join(plain(result.output).split())  # rich wraps at CI width
    assert result.exit_code == 2, out
    assert "cannot verify" in out and "not found" in out
    assert str(missing) in out.replace(" ", "")  # rich wraps long paths
    assert "Traceback" not in out


def test_audit_verify_without_a_key_is_a_clear_error_not_a_traceback(tmp_path, monkeypatch):
    monkeypatch.delenv("NANOMUSE_AUDIT_KEY", raising=False)
    result = _audit_verify(tmp_path, monkeypatch, _signed_log(tmp_path))
    out = " ".join(plain(result.output).split())  # rich wraps at CI width
    assert result.exit_code == 2, out
    assert "cannot verify" in out and "no audit signing key" in out
    assert "Traceback" not in out


def test_audit_verify_with_a_malformed_environment_key_names_it(tmp_path, monkeypatch):
    monkeypatch.setenv("NANOMUSE_AUDIT_KEY", "not hex")
    result = _audit_verify(tmp_path, monkeypatch, _signed_log(tmp_path))
    out = " ".join(plain(result.output).split())  # rich wraps at CI width
    assert result.exit_code == 2, out
    assert "cannot verify" in out and "NANOMUSE_AUDIT_KEY" in out and "64 hex" in out
    assert "Traceback" not in out


def test_audit_verify_pointed_at_a_directory_is_a_clear_error(tmp_path, monkeypatch):
    monkeypatch.delenv("NANOMUSE_AUDIT_KEY", raising=False)
    result = _audit_verify(tmp_path, monkeypatch, tmp_path)  # a directory, not a log
    out = " ".join(plain(result.output).split())  # rich wraps at CI width
    assert result.exit_code == 2, out
    assert "cannot verify" in out and str(tmp_path) in out.replace(" ", "")
    assert "Traceback" not in out


def test_audit_verify_still_reports_a_good_chain(tmp_path, monkeypatch):
    monkeypatch.setenv("NANOMUSE_AUDIT_KEY", bytes(range(32)).hex())
    result = _audit_verify(tmp_path, monkeypatch, _signed_log(tmp_path))
    out = " ".join(plain(result.output).split())  # rich wraps at CI width
    assert result.exit_code == 0, out
    assert "checked=1" in out
