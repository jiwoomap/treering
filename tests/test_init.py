import io
import json
import os
import shlex
import sys

import pytest

from treering import init, sealing
from treering.cli import main
from treering.ringlog import RingLog, key_file_for

FAKE = ["/opt/bin/treering"]


def plan(tmp_path, **kw):
    home = tmp_path / "home"
    cwd = tmp_path / "proj"
    home.mkdir(exist_ok=True)
    cwd.mkdir(exist_ok=True)
    return init.Plan(home=home, cwd=cwd, command=FAKE, **kw)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)


def _as_written(path):
    """On Windows init writes paths with forward slashes, which every shell there reads."""
    return str(path).replace("\\", "/") if sys.platform == "win32" else str(path)


def _commands(settings, event):
    return [h["command"] for g in settings["hooks"][event] for h in g["hooks"]]


def test_claude_install_keeps_existing_settings_and_hooks(tmp_path):
    p = plan(tmp_path)
    path = p.claude_settings
    path.parent.mkdir(parents=True)
    other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "my-linter"}]}
    path.write_text(json.dumps({"model": "opus", "hooks": {"PreToolUse": [other]}}))

    init.run(p, ["claude"])

    settings = json.loads(path.read_text())
    assert settings["model"] == "opus"
    pre = _commands(settings, "PreToolUse")
    assert pre[0] == "my-linter"
    assert shlex.split(pre[1]) == [
        *FAKE,
        "hook",
        "--log",
        _as_written(p.log_path),
        "--policy",
        "default",
    ]
    assert shlex.split(_commands(settings, "PostToolUse")[0]) == [
        *FAKE,
        "hook",
        "--log",
        _as_written(p.log_path),
    ]
    assert json.loads(path.with_name("settings.json.treering-bak").read_text())["model"] == "opus"


def test_install_is_idempotent_and_picks_up_new_options(tmp_path):
    p = plan(tmp_path)
    init.run(p, ["claude"])
    p2 = plan(tmp_path, observe=True, disable=["dotenv"])
    init.run(p2, ["claude"])
    settings = json.loads(p.claude_settings.read_text())
    pre = _commands(settings, "PreToolUse")
    assert len(pre) == 1 and len(_commands(settings, "PostToolUse")) == 1
    assert shlex.split(pre[0])[-3:] == ["--disable", "dotenv", "--observe"]


def test_remove_takes_out_only_our_hooks(tmp_path):
    p = plan(tmp_path)
    path = p.claude_settings
    path.parent.mkdir(parents=True)
    other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "my-linter"}]}
    original = {"model": "opus", "hooks": {"PreToolUse": [other]}}
    path.write_text(json.dumps(original))
    init.run(p, ["claude", "opencode"])
    assert p.opencode_plugin.exists()

    lines = init.run(p, ["claude", "opencode"], remove=True)

    assert json.loads(path.read_text()) == original
    assert not p.opencode_plugin.exists()
    assert all("removed from" in line for line in lines)
    assert "not found" in init.run(p, ["claude"], remove=True)[0]


def test_remove_drops_empty_hooks_key(tmp_path):
    p = plan(tmp_path)
    init.run(p, ["claude"])
    init.run(p, ["claude"], remove=True)
    assert json.loads(p.claude_settings.read_text()) == {}


def test_broken_settings_are_left_untouched(tmp_path):
    p = plan(tmp_path)
    p.claude_settings.parent.mkdir(parents=True)
    p.claude_settings.write_text("{ not json")
    with pytest.raises(init.InitError, match="not valid JSON"):
        init.run(p, ["claude"])
    assert p.claude_settings.read_text() == "{ not json"


def test_opencode_plugin_embeds_commands_and_refuses_foreign_file(tmp_path):
    p = plan(tmp_path)
    init.run(p, ["opencode"])
    text = p.opencode_plugin.read_text()
    assert init.PLUGIN_MARK in text and "__PRE__" not in text and "__POST__" not in text
    assert json.dumps([*FAKE, "hook", "--log", str(p.log_path), "--policy", "default"]) in text
    assert p.opencode_plugin.parent.name == "plugins"

    p.opencode_plugin.write_text("// someone else's plugin")
    with pytest.raises(init.InitError, match="not written by treering"):
        init.run(p, ["opencode"])
    assert not init.remove_opencode(p.opencode_plugin)
    assert p.opencode_plugin.exists()


def test_project_scope_paths(tmp_path):
    p = plan(tmp_path, scope="project")
    assert p.claude_settings == p.cwd / ".claude" / "settings.local.json"
    assert p.opencode_plugin == p.cwd / ".opencode" / "plugins" / "treering.ts"


def test_init_never_creates_a_key_and_points_a_person_to_seal(tmp_path):
    p = plan(tmp_path)
    out = init.run(p, ["claude"])
    assert not key_file_for(p.log_path).exists()
    assert not any("root key" in line for line in out)
    assert any("seal      OFF" in line for line in out) and any(
        "`treering seal`" in line for line in out
    )

    sealing.seal(p.log_path, lambda _prompt: "correct horse battery")
    assert any(line == "seal      on" for line in init.run(p, ["claude"]))


def test_uvx_cache_executable_is_refused(monkeypatch):
    cached = "/Users/u/.cache/uv/archive-v0/abc/bin/treering"
    monkeypatch.setattr(init.shutil, "which", lambda _: cached)
    with pytest.raises(init.InitError, match="uv tool install"):
        init.find_executable()
    monkeypatch.setattr(init.shutil, "which", lambda _: "/Users/u/.local/bin/treering")
    assert init.find_executable() == [os.path.abspath("/Users/u/.local/bin/treering")]


def test_windows_exe_hook_is_recognized_for_removal(tmp_path):
    p = init.Plan(
        home=tmp_path / "home",
        cwd=tmp_path / "proj",
        command=[r"C:\Users\u\.local\bin\treering.EXE"],
    )
    p.home.mkdir()
    p.cwd.mkdir()
    init.run(p, ["claude", "grok-build"])
    lines = init.run(p, ["claude", "grok-build"], remove=True)
    assert all("removed from" in line for line in lines)


def test_installed_command_blocks_end_to_end(tmp_path, monkeypatch, capsys):
    """The exact argv that init writes, fed back through the CLI, enforces the pack."""
    p = plan(tmp_path)
    init.run(p, ["claude"])
    sealing.seal(p.log_path, lambda _prompt: "correct horse battery")
    settings = json.loads(p.claude_settings.read_text())
    argv = shlex.split(_commands(settings, "PreToolUse")[0])[1:]
    event = {
        "session_id": "s",
        "hook_event_name": "PreToolUse",
        "tool_name": "Read",
        "tool_input": {"file_path": "~/.ssh/id_rsa"},
        "cwd": str(p.cwd),
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    assert main(argv) == 0
    out = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny" and "ssh-key" in out["permissionDecisionReason"]
    log = RingLog(p.log_path)
    assert log.rings()[0].payload["rule"] == "ssh-key" and log.rings()[0].seal


def test_cli_init_reports_errors_and_rules_lists_pack(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(init.shutil, "which", lambda _: None)
    monkeypatch.setattr("sys.argv", ["python"])
    monkeypatch.setattr(init.Path, "home", lambda: tmp_path)
    assert main(["init", "--agent", "claude"]) == 1
    assert "not on PATH" in capsys.readouterr().err
    assert main(["init", "--agent", "claude", "--disable", "nope"]) == 1
    assert "unknown rule" in capsys.readouterr().err

    assert main(["rules"]) == 0
    out = capsys.readouterr().out
    assert "ssh-key" in out and "force-push" in out


WIN_ARGV = [
    "C:\\Users\\u\\.local\\bin\\treering.exe",
    "hook",
    "--log",
    "C:\\Users\\u\\.treering\\rings.jsonl",
    "--policy",
    "default",
]


def test_windows_claude_hook_is_a_plain_line_every_shell_reads_alike():
    handler = init.claude_handler(WIN_ARGV, windows=True)
    assert handler["command"] == (
        "C:/Users/u/.local/bin/treering.exe hook --log C:/Users/u/.treering/rings.jsonl"
        " --policy default"
    )
    assert "args" not in handler
    assert init._is_ours(handler)


def test_windows_claude_hook_with_a_space_uses_exec_form():
    argv = ["C:\\Users\\Kim Lee\\.local\\bin\\treering.exe", *WIN_ARGV[1:]]
    handler = init.claude_handler(argv, windows=True)
    assert handler["command"] == argv[0]
    assert handler["args"] == argv[1:]
    assert init._is_ours(handler)


def test_windows_cursor_hook_quotes_for_powershell_only_when_needed():
    assert init.cursor_command(WIN_ARGV, windows=True).startswith(
        "C:/Users/u/.local/bin/treering.exe hook "
    )
    argv = ["C:\\Users\\Kim's PC\\treering.exe", "hook"]
    line = init.cursor_command(argv, windows=True)
    assert line == "& 'C:/Users/Kim''s PC/treering.exe' 'hook'"
    assert init._is_ours({"command": line})


def test_posix_hooks_are_unchanged():
    argv = ["/opt/bin/treering", "hook", "--log", "/home/u/.treering/rings.jsonl"]
    assert init.claude_handler(argv, windows=False)["command"] == shlex.join(argv)
    assert init.cursor_command(argv, windows=False) == shlex.join(argv)


def test_uvx_cache_on_windows_is_refused(monkeypatch):
    cached = "C:\\Users\\u\\AppData\\Local\\uv\\cache\\archive-v0\\abc\\Scripts\\treering.exe"
    monkeypatch.setattr(init.shutil, "which", lambda _name: cached)
    monkeypatch.setattr(init.os.path, "abspath", lambda p: p)
    with pytest.raises(init.InitError, match="throwaway cache"):
        init.find_executable()


def test_uv_launcher_without_exe_in_argv0_is_found(monkeypatch, tmp_path):
    (tmp_path / "treering.exe").write_text("")
    monkeypatch.setattr(init.shutil, "which", lambda _name: None)
    monkeypatch.setattr(init.sys, "argv", [str(tmp_path / "treering")])
    assert init.find_executable() == [str(tmp_path / "treering.exe")]


@pytest.mark.skipif(os.name == "nt", reason="symlinks need extra rights on Windows")
def test_a_linked_settings_file_stays_a_link(tmp_path):
    real = tmp_path / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_text('{"model": "opus"}')
    link = tmp_path / "home" / ".claude" / "settings.json"
    link.parent.mkdir(parents=True)
    link.symlink_to(real)
    init.install_claude(link, ["treering", "hook"], ["treering", "hook"])
    assert link.is_symlink()
    settings = json.loads(real.read_text())
    assert settings["model"] == "opus" and "Stop" in settings["hooks"]
