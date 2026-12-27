"""Suggestions in a terminal Claude Code: the Stop notice, the status line and `init`."""

import io
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from treering import cli, init, notice
from treering.history import suggest_rings
from treering.suggest import dismiss, state_file, suggest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "docs" / "media"))
from suggest_feed import main as build_demo  # noqa: E402

FAKE = ["/opt/bin/treering"]


@pytest.fixture
def log(tmp_path):
    build_demo(tmp_path / "demo")
    return tmp_path / "demo" / "rings.jsonl"


def _stop(monkeypatch, capsys, args):
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"hook_event_name": "Stop"}'))
    assert cli.main(args) == 0
    return capsys.readouterr()


def test_notice_speaks_once_to_the_person_only(log, monkeypatch, capsys):
    first = _stop(monkeypatch, capsys, ["notice", "--log", str(log)])
    out = json.loads(first.out)
    # only systemMessage: no additionalContext, no decision, nothing on stderr
    assert list(out) == ["systemMessage"]
    assert out["systemMessage"].startswith("💡 TreeRing: Fix skill 'release'")
    assert "treering suggest" in out["systemMessage"]
    assert first.err == ""

    again = _stop(monkeypatch, capsys, ["notice", "--log", str(log)])
    assert again.out == "" and again.err == ""

    saved = json.loads(state_file(log).read_text())
    assert saved["open"] and set(saved["open"]) <= set(saved["notified"])


def test_notice_finds_what_suggest_finds_without_reading_the_old_log(log, monkeypatch):
    recent = log.read_bytes()
    old = b"".join(
        b'{"hash":"","payload":{"action":"a","ts":"2020-01-01T00:00:00+00:00"},'
        b'"prev_hash":"","seal":null,"seq":%d}\n' % n
        for n in range(500)
    )
    log.write_bytes(old + recent)
    everything = suggest(suggest_rings(log)[0], limit=0)["suggestions"]
    looked_at = suggest_rings(log, 30)[0]
    assert len(looked_at) == len(recent.splitlines())
    notice.notice(log)
    saved = json.loads(state_file(log).read_text())
    assert everything and saved["open"] == [s["id"] for s in everything]


def test_notice_is_silent_and_exits_0_without_a_log(tmp_path, monkeypatch, capsys):
    got = _stop(monkeypatch, capsys, ["notice", "--log", str(tmp_path / "none.jsonl")])
    assert got.out == "" and got.err == ""


def test_notice_swallows_errors(log, monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("broken")

    monkeypatch.setattr(notice, "notice", boom)
    got = _stop(monkeypatch, capsys, ["notice", "--log", str(log)])
    assert got.out == "" and got.err == ""


def test_os_notification_only_when_asked(log, monkeypatch):
    fired = []
    monkeypatch.setattr(notice, "os_notify", lambda text: fired.append(text) or True)
    notice.notice(log)
    assert fired == []
    state_file(log).unlink()
    notice.notice(log, use_os=True)
    assert len(fired) == 1 and fired[0].startswith("TreeRing: ")


def test_os_notify_on_mac_uses_osascript(monkeypatch):
    seen = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(notice.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(notice.subprocess, "Popen", lambda argv, **kw: seen.append(argv))
    assert notice.os_notify('say "hi"')
    assert seen[0][:2] == ["osascript", "-e"]
    assert 'display notification "say \\"hi\\"" with title "TreeRing"' == seen[0][2]


def test_dismiss_keeps_what_was_announced(log):
    notice.notice(log)
    state = state_file(log)
    before = json.loads(state.read_text())
    dismiss(state, before["open"][0])
    after = json.loads(state.read_text())
    assert after["notified"] == before["notified"]
    assert after["dismissed"] == [before["open"][0]]
    assert notice.open_count(log) == len(before["open"]) - 1


def test_statusline_counts_after_the_persons_own_line(log, monkeypatch, capsys):
    assert notice.statusline(log, None, "") == ""
    notice.notice(log)
    n = notice.open_count(log)
    assert n >= 1
    plain = notice.statusline(log, None, "", colour=False)
    assert plain == f"💡 {n} TreeRing suggestion{'s' if n != 1 else ''}"

    own = "python3 -c \"import json,sys; print('~/app ' + json.load(sys.stdin)['model'])\""
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"model": "opus"}'))
    assert cli.main(["statusline", "--log", str(log), "--wrap", own, "--plain"]) == 0
    assert capsys.readouterr().out == f"~/app opus  {plain}\n"


def test_statusline_survives_a_broken_own_command(log):
    notice.notice(log)
    assert notice.statusline(log, "exit 3", "", colour=False).startswith("💡 ")


def _log_arg(p):
    """`init` writes forward slashes on Windows."""
    return str(p.log_path).replace("\\", "/") if os.name == "nt" else str(p.log_path)


def _plan(tmp_path, **kw):
    home, cwd = tmp_path / "home", tmp_path / "proj"
    home.mkdir(exist_ok=True)
    cwd.mkdir(exist_ok=True)
    return init.Plan(home=home, cwd=cwd, command=FAKE, **kw)


def test_init_wraps_the_existing_statusline_and_remove_restores_it(tmp_path):
    p = _plan(tmp_path)
    path = p.claude_settings
    path.parent.mkdir(parents=True)
    mine = {"type": "command", "command": "~/.claude/my status.sh", "padding": 0}
    path.write_text(json.dumps({"statusLine": mine}))

    lines = init.run(p, ["claude"])
    assert any(line.startswith("notice") for line in lines)
    settings = json.loads(path.read_text())
    stop = [h["command"] for g in settings["hooks"]["Stop"] for h in g["hooks"]]
    assert [shlex.split(c) for c in stop] == [
        [*FAKE, "hook", "--log", _log_arg(p)],
        [*FAKE, "notice", "--log", _log_arg(p)],
    ]
    line = settings["statusLine"]
    assert line["padding"] == 0
    assert "statusline" in line["command"] and "my status.sh" in line["command"]
    assert json.loads(path.with_name(path.name + ".treering-statusline").read_text()) == mine
    if os.name != "nt":  # Windows quotes it for PowerShell
        _posix_wrap(line["command"], p)

    init.run(p, ["claude"])  # again: no second notice, no wrapping of our own line
    settings = json.loads(path.read_text())
    assert len(settings["hooks"]["Stop"]) == 2
    assert settings["statusLine"]["command"].count("statusline") == 1
    assert "my status.sh" in settings["statusLine"]["command"]

    init.run(p, ["claude"], remove=True)
    settings = json.loads(path.read_text())
    assert settings == {"statusLine": mine}
    assert not path.with_name(path.name + ".treering-statusline").exists()


def _posix_wrap(command, p):
    assert shlex.split(command) == [
        *FAKE,
        "statusline",
        "--log",
        _log_arg(p),
        "--wrap",
        "~/.claude/my status.sh",
    ]


def test_init_without_a_statusline_and_with_os_notify(tmp_path):
    p = _plan(tmp_path, os_notify=True)
    init.run(p, ["claude"])
    settings = json.loads(p.claude_settings.read_text())
    assert shlex.split(settings["statusLine"]["command"]) == [
        *FAKE,
        "statusline",
        "--log",
        _log_arg(p),
    ]
    stop = settings["hooks"]["Stop"][-1]["hooks"][0]["command"]
    assert shlex.split(stop)[-1] == "--os"
    init.run(p, ["claude"], remove=True)
    assert "statusLine" not in json.loads(p.claude_settings.read_text())


def test_init_opt_outs_leave_only_the_log_hook(tmp_path):
    p = _plan(tmp_path, notice=False, statusline=False)
    init.run(p, ["claude"])
    settings = json.loads(p.claude_settings.read_text())
    stop = [h["command"] for g in settings["hooks"]["Stop"] for h in g["hooks"]]
    assert len(stop) == 1 and "notice" not in shlex.split(stop[0])
    assert "statusLine" not in settings


def test_real_cli_statusline_is_fast_enough(log):
    notice.notice(log)
    done = subprocess.run(
        [sys.executable, "-m", "treering.cli", "statusline", "--log", str(log), "--plain"],
        capture_output=True,
        text=True,
        timeout=20,
        input="{}",
    )
    assert done.returncode == 0 and "TreeRing suggestion" in done.stdout


def test_applying_takes_it_off_the_status_line_at_once(log, capsys):
    notice.notice(log)
    before = notice.open_count(log)
    fix = next(i for i in json.loads(state_file(log).read_text())["open"] if i.startswith("fix-"))
    assert cli.main(["suggest", str(log), "--apply", fix]) == 0
    capsys.readouterr()
    assert notice.open_count(log) == before - 1


def test_off_switch_silences_the_notice_and_status_line(log, monkeypatch, capsys):
    assert cli.main(["suggest", str(log), "--off"]) == 0
    assert "off" in capsys.readouterr().out
    got = _stop(monkeypatch, capsys, ["notice", "--log", str(log)])
    assert got.out == ""
    assert notice.statusline(log, None, "", colour=False) == ""
    assert cli.main(["suggest", str(log), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["off"] is True and data["suggestions"]  # still there when asked

    assert cli.main(["suggest", str(log), "--on"]) == 0
    capsys.readouterr()
    got = _stop(monkeypatch, capsys, ["notice", "--log", str(log)])
    assert json.loads(got.out)["systemMessage"].startswith("💡 TreeRing")


def test_sidebar_says_when_suggestions_are_off(tmp_path):
    script = tmp_path / "off.js"
    module = ROOT / "integrations" / "vscode" / "suggestions.js"
    script.write_text(
        f"const S = require({json.dumps(str(module))});"
        "process.stdout.write(S.suggestionsHtml({off: true, suggestions: [{id: 'x', kind: 'fix',"
        " name: 'n', findings: [], title: 't'}]}, ''));"
    )
    done = subprocess.run(["node", str(script)], capture_output=True, text=True, check=True)
    assert "Suggestions are off" in done.stdout and 'data-act="apply"' not in done.stdout
