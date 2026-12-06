import json

import pytest

from treering import cli, init
from treering.ringlog import RingLog


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)


@pytest.mark.parametrize("cmd", ["log", "verify", "anchor"])
def test_log_commands_default_to_the_hook_log(cmd, tmp_path, monkeypatch, capsys):
    log_path = tmp_path / "rings.jsonl"
    monkeypatch.setattr(cli, "DEFAULT_LOG", log_path)

    assert cli.main([cmd]) == 1
    err = capsys.readouterr().err
    assert str(log_path) in err and "treering init" in err

    RingLog(log_path).append(action="tool:Bash", decision="allow")
    assert cli.main([cmd]) == 0
    assert capsys.readouterr().out.strip()


def test_first_backup_survives_a_second_init(tmp_path):
    home, cwd = tmp_path / "home", tmp_path / "proj"
    home.mkdir()
    cwd.mkdir()
    plan = init.Plan(home=home, cwd=cwd, command=["/opt/bin/treering"])
    plan.claude_settings.parent.mkdir(parents=True)
    plan.claude_settings.write_text(json.dumps({"model": "opus"}))

    init.run(plan, ["claude"])
    init.run(plan, ["claude"])

    backup = plan.claude_settings.with_name("settings.json.treering-bak")
    assert json.loads(backup.read_text()) == {"model": "opus"}


def test_detect_agents_follows_relocated_config_dirs(tmp_path, monkeypatch):
    monkeypatch.setattr(init.shutil, "which", lambda _: None)
    monkeypatch.setattr(init, "find_cursor_cli", lambda: None)
    home = tmp_path / "home"
    home.mkdir()
    assert init.detect_agents(home) == []

    (tmp_path / "claude-cfg").mkdir()
    (tmp_path / "xdg" / "opencode").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-cfg"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert init.detect_agents(home) == ["claude", "opencode"]


def test_keygen_creates_the_log_directory(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("treering.cli._is_person", lambda: True)
    log_path = tmp_path / "missing" / "dir" / "rings.jsonl"
    assert cli.main(["keygen", str(log_path)]) == 0
    assert (log_path.parent / "rings.jsonl.key").exists()


def test_opencode_sessions_are_named_opencode_even_when_they_arrive_as_claude_code(tmp_path):
    from treering.graph import graph_data
    from treering.hook import run_hook
    from treering.summary import summarize

    log_path = tmp_path / "rings.jsonl"
    for session in ("ses_abc123", "3f2a-uuid"):
        event = {
            "session_id": session,
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "ls"},
            "tool_use_id": session,
            "cwd": "/tmp",
        }
        run_hook(event, log_path)
    rings = RingLog(log_path).rings()
    assert [r.module for r in rings] == ["opencode", "claude-code"]
    assert [s["agent"] for s in summarize(rings, newest_first=False)] == ["opencode", "claude-code"]
    assert [s["agent"] for s in graph_data(rings)] == ["claude-code", "opencode"]


def test_windows_streams_switch_to_utf8(monkeypatch):
    import io

    from treering import cli

    streams = {
        name: io.TextIOWrapper(io.BytesIO(), encoding="cp949")
        for name in ("stdin", "stdout", "stderr")
    }
    for name, stream in streams.items():
        monkeypatch.setattr(cli.sys, name, stream)
    cli.use_utf8_streams(windows=True)
    assert streams["stdin"].encoding == "utf-8-sig"
    assert streams["stdout"].encoding == "utf-8"
    print("⚠ 나이테")
    cli.use_utf8_streams(windows=False)
