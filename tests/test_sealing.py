import json
import zipfile

import pytest

from treering import cli, init, sealing, sidebar
from treering.hook import run_hook
from treering.policy import DEFAULT_RULES, evaluate
from treering.ringlog import RingLog, key_file_for

PASSPHRASE = "correct horse battery"


def _ask(*answers):
    replies = iter(answers)
    return lambda _prompt: next(replies)


def _event(command):
    return {
        "session_id": "s",
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "cwd": "/home/u/app",
    }


def test_seal_prints_no_secret_and_the_passphrase_verifies(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    lines = sealing.seal(log_path, _ask(PASSPHRASE, PASSPHRASE))
    assert key_file_for(log_path).exists() and sealing.seal_file_for(log_path).exists()
    key_hex = json.loads(key_file_for(log_path).read_text())["key"]
    assert key_hex not in "\n".join(lines) and PASSPHRASE not in "\n".join(lines)

    run_hook(_event("ls"), log_path)
    run_hook(_event("pwd"), log_path)
    log = RingLog(log_path)
    assert log.verify_seals(sealing.root_from_passphrase(log_path, _ask(PASSPHRASE))) == (
        True,
        None,
    )
    assert log.verify_seals(sealing.root_from_passphrase(log_path, _ask("wrong passphrase"))) == (
        False,
        0,
    )


def test_seal_keeps_earlier_rings_aside_and_refuses_bad_input(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    run_hook(_event("ls"), log_path)
    for answers in [("short", "short"), (PASSPHRASE, "something else")]:
        with pytest.raises(sealing.SealError, match="nothing was changed"):
            sealing.seal(log_path, _ask(*answers))
    assert not key_file_for(log_path).exists() and len(RingLog(log_path)) == 1

    lines = sealing.seal(log_path, _ask(PASSPHRASE, PASSPHRASE))
    (archive,) = tmp_path.glob("rings.jsonl.unsealed-*")
    assert str(archive) in lines[0] and len(archive.read_text().splitlines()) == 1
    run_hook(_event("pwd"), log_path)
    assert RingLog(log_path).rings()[0].seal
    with pytest.raises(sealing.SealError, match="already sealed"):
        sealing.seal(log_path, _ask(PASSPHRASE, PASSPHRASE))


def test_seal_and_keygen_refuse_to_run_without_a_person(tmp_path, capsys):
    log_path = tmp_path / "rings.jsonl"
    for command in ("seal", "keygen"):
        assert cli.main([command, str(log_path)]) == 2
        err = capsys.readouterr().err
        assert "has to be run by a person" in err and "open a terminal yourself" in err
    assert not key_file_for(log_path).exists()


def test_agents_are_denied_sealing_even_in_log_only_mode(tmp_path):
    for command in [
        "treering seal",
        "uv run treering keygen x.jsonl",
        "cd /tmp && uvx treering seal",
    ]:
        verdict = evaluate("Bash", {"command": command}, cwd="/home/u/app", home="/home/u")
        assert (verdict.rule, verdict.decision) == ("treering-seal", "deny")
    assert (
        evaluate("Bash", {"command": 'grep "treering seal" README.md'}, cwd="/a", home="/h") is None
    )

    out = run_hook(_event("treering seal"), tmp_path / "r.jsonl", rules=DEFAULT_RULES, observe=True)
    reply = json.loads(out.stdout)["hookSpecificOutput"]
    assert (
        reply["permissionDecision"] == "deny"
        and "ask the user" in reply["permissionDecisionReason"]
    )


def test_verify_asks_a_person_for_the_passphrase(tmp_path, capsys, monkeypatch):
    log_path = tmp_path / "rings.jsonl"
    sealing.seal(log_path, _ask(PASSPHRASE, PASSPHRASE))
    run_hook(_event("ls"), log_path)

    assert cli.main(["verify", str(log_path)]) == 0
    assert "run `treering verify` yourself" in capsys.readouterr().out

    monkeypatch.setattr(cli, "_is_person", lambda: True)
    monkeypatch.setattr(cli.getpass, "getpass", lambda _prompt: PASSPHRASE)
    assert cli.main(["verify", str(log_path)]) == 0
    assert "seals    intact" in capsys.readouterr().out
    monkeypatch.setattr(cli.getpass, "getpass", lambda _prompt: "wrong passphrase")
    assert cli.main(["verify", str(log_path)]) == 1
    assert "or the passphrase is wrong" in capsys.readouterr().out


def test_sidebar_vsix_is_built_from_the_bundled_sources(tmp_path):
    source = sidebar.source_dir()
    assert source is not None
    vsix = sidebar.build_vsix(source, tmp_path / "t.vsix")
    names = set(zipfile.ZipFile(vsix).namelist())
    assert {"[Content_Types].xml", "extension.vsixmanifest", "extension/package.json"} <= names
    assert {"extension/extension.js", "extension/rings.js", "extension/media/icon.svg"} <= names
    manifest = zipfile.ZipFile(vsix).read("extension.vsixmanifest").decode()
    version = json.loads((source / "package.json").read_text())["version"]
    assert f'Id="treering" Version="{version}" Publisher="jiwoomap"' in manifest


def test_init_installs_the_sidebar_only_for_cursor_and_reports_a_missing_cli(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(sidebar, "find_cursor_cli", lambda: "/fake/cursor")

    def fake_run(argv, **_kwargs):
        calls.append(argv)
        return type("Done", (), {"returncode": 0, "stderr": ""})()

    monkeypatch.setattr(sidebar.subprocess, "run", fake_run)
    home, cwd = tmp_path / "home", tmp_path / "proj"
    home.mkdir()
    cwd.mkdir()
    plan = init.Plan(home=home, cwd=cwd, command=["/opt/bin/treering"], sidebar=True)

    assert not any(line.startswith("sidebar") for line in init.run(plan, ["claude"]))
    assert not calls
    lines = init.run(plan, ["grok-build"])
    assert any(line.startswith("sidebar   installed in Grok Build") for line in lines)
    assert calls[0][:2] == ["/fake/cursor", "--install-extension"] and calls[0][-1] == "--force"
    assert any(
        "removed from Grok Build" in line for line in init.run(plan, ["grok-build"], remove=True)
    )
    assert calls[-1] == ["/fake/cursor", "--uninstall-extension", "jiwoomap.treering"]

    monkeypatch.setattr(sidebar, "find_cursor_cli", lambda: None)
    assert any("command-line tool was not found" in line for line in init.run(plan, ["cursor"]))


def test_an_event_that_arrives_twice_is_recorded_once(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    call = _event("ls") | {"tool_use_id": "t1"}
    prompt = {"session_id": "s", "hook_event_name": "UserPromptSubmit", "prompt": "continue"}
    for event in (prompt, prompt, call, call, call | {"hook_event_name": "PostToolUse"}):
        run_hook(event, log_path)
    assert [r.action for r in RingLog(log_path).rings()] == ["prompt", "tool:Bash", "result:Bash"]
    run_hook(_event("ls") | {"tool_use_id": "t2"}, log_path)
    assert len(RingLog(log_path)) == 4


def test_wrapping_seal_in_a_fake_terminal_is_still_denied():
    for command in ["script -q /dev/null treering seal", "echo x; treering  keygen a.jsonl"]:
        verdict = evaluate("Bash", {"command": command}, cwd="/home/u/app", home="/home/u")
        assert (verdict.rule, verdict.decision) == ("treering-seal", "deny")


def test_sidebar_command_installs_into_every_editor_found(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(sidebar, "find_vscode_cli", lambda: "/fake/code")
    monkeypatch.setattr(sidebar, "find_cursor_cli", lambda: None)

    def fake_run(argv, **_kwargs):
        calls.append(argv)
        return type("Done", (), {"returncode": 0, "stderr": ""})()

    monkeypatch.setattr(sidebar.subprocess, "run", fake_run)
    assert cli.main(["sidebar"]) == 0
    assert "installed in VS Code" in capsys.readouterr().out
    assert calls[0][:2] == ["/fake/code", "--install-extension"] and calls[0][-1] == "--force"
    assert cli.main(["sidebar", "--remove"]) == 0
    assert "removed from VS Code" in capsys.readouterr().out
    assert calls[-1] == ["/fake/code", "--uninstall-extension", "jiwoomap.treering"]

    monkeypatch.setattr(sidebar, "find_vscode_cli", lambda: None)
    assert cli.main(["sidebar"]) == 1
    assert "found neither" in capsys.readouterr().err


def test_bundled_vsix_carries_the_icon_and_skips_dotfiles(tmp_path):
    source = sidebar.source_dir()
    vsix = sidebar.build_vsix(source, tmp_path / "t.vsix")
    archive = zipfile.ZipFile(vsix)
    names = set(archive.namelist())
    assert "extension/media/icon.png" in names
    assert not any(name.rsplit("/", 1)[-1].startswith(".") for name in names)
    assert 'Extension=".png"' in archive.read("[Content_Types].xml").decode()
    package = json.loads((source / "package.json").read_text())
    assert package["icon"] == "media/icon.png" and (source / package["icon"]).exists()
