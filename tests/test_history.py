import json
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from treering import cli, cost
from treering.history import (
    claude_payloads,
    collect,
    grok_payloads,
    history_file,
    history_rings,
    import_history,
    opencode_payloads,
    suggest_rings,
)
from treering.hook import run_hook
from treering.ringlog import RingLog
from treering.suggest import suggest

CWD = "/home/u/app"
STEPS = ["uv run pytest -q", "ruff check", 'git commit -am "release"', "git push"]


def _ts(days_ago: float, seconds: int = 0) -> str:
    when = datetime.now(UTC) - timedelta(days=days_ago) + timedelta(seconds=seconds)
    return when.isoformat().replace("+00:00", "Z")


def _claude_transcript(base: Path, session: str, days_ago: float = 1, fail_last=False) -> Path:
    path = base / "projects" / "-home-u-app" / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    common = {"sessionId": session, "cwd": CWD}
    lines = [
        {**common, "type": "user", "timestamp": _ts(days_ago),
         "message": {"role": "user", "content": "ship the release"}},
        {**common, "type": "user", "isMeta": True, "timestamp": _ts(days_ago, 1),
         "message": {"role": "user", "content": "<local-command-caveat>x</local-command-caveat>"}},
    ]  # fmt: skip
    for i, command in enumerate(STEPS):
        use_id = f"{session}-{i}"
        lines.append(
            {**common, "type": "assistant", "timestamp": _ts(days_ago, 10 + i * 2),
             "message": {"role": "assistant", "model": "claude-opus-5-5", "content": [
                 {"type": "text", "text": "running"},
                 {"type": "tool_use", "id": use_id, "name": "Bash",
                  "input": {"command": command, "description": "step"}}]}}
        )  # fmt: skip
        failed = fail_last and i == len(STEPS) - 1
        lines.append(
            {**common, "type": "user", "timestamp": _ts(days_ago, 11 + i * 2),
             "message": {"role": "user", "content": [
                 {"type": "tool_result", "tool_use_id": use_id, "is_error": failed,
                  "content": [{"type": "text", "text": "exit 1" if failed else "ok"}]}]}}
        )  # fmt: skip
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json\n", encoding="utf-8")
    return path


def test_claude_transcript_becomes_hook_payloads(tmp_path):
    path = _claude_transcript(tmp_path, "s1", fail_last=True)
    payloads = list(claude_payloads(path))
    actions = [p["action"] for p in payloads]
    assert actions[0] == "prompt" and payloads[0]["summary"] == "ship the release"
    assert actions.count("prompt") == 1  # the meta line is not a prompt
    assert actions.count("tool:Bash") == 4 and actions.count("result:Bash") == 4
    call = payloads[1]
    assert call["summary"] == "uv run pytest -q" and call["model"] == "claude-opus-5-5"
    assert call["module"] == "claude-code" and call["run_id"] == "s1" and call["cwd"] == CWD
    assert call["ts"].endswith("+00:00")
    last = payloads[-1]
    assert last["ok"] is False and last["error"] == "exit 1" and last["output_bytes"] == 6


def test_imported_history_feeds_suggest_from_day_one(tmp_path, monkeypatch):
    base = Path(os.environ["TREERING_CLAUDE_DIR"])
    for n in range(3):
        _claude_transcript(base, f"sess{n}", days_ago=n + 1)
    log = tmp_path / "rings.jsonl"
    result = import_history(log, ["claude"])
    assert result["sessions"] == 3 and result["agents"]["claude-code"]["calls"] == 12
    assert not log.exists()  # the ring log is not touched
    lines = history_file(log).read_text(encoding="utf-8").splitlines()
    assert all(json.loads(line)["imported"] for line in lines)

    rings, earlier = suggest_rings(log)
    assert earlier == 3
    data = suggest(rings, skill_dirs=[tmp_path / "skills"])
    skills = [s for s in data["suggestions"] if s["kind"] == "skill"]
    assert skills and skills[0]["evidence"]["session_count"] == 3
    assert skills[0]["steps"][-1] == "git push"


def test_old_transcripts_are_left_out(tmp_path):
    base = Path(os.environ["TREERING_CLAUDE_DIR"])
    old = _claude_transcript(base, "old", days_ago=60)
    stamp = (datetime.now() - timedelta(days=60)).timestamp()
    os.utime(old, (stamp, stamp))
    _claude_transcript(base, "new", days_ago=1)
    runs = {p["run_id"] for p in collect(["claude"])}
    assert runs == {"new"}
    assert {p["run_id"] for p in collect(["claude"], days=0)} == {"old", "new"}


def test_sessions_the_hook_recorded_are_not_imported_twice(tmp_path):
    base = Path(os.environ["TREERING_CLAUDE_DIR"])
    _claude_transcript(base, "seen", days_ago=1)
    _claude_transcript(base, "resumed", days_ago=1)
    log = tmp_path / "rings.jsonl"
    hook_event = {"session_id": "seen", "hook_event_name": "UserPromptSubmit", "cwd": CWD,
                  "prompt": "hi"}  # fmt: skip
    run_hook(hook_event, log)
    result = import_history(log, ["claude"])
    assert result["sessions"] == 1  # only "resumed"
    # "resumed" goes on under the hook: from then on the log has it, not the history.
    run_hook({**hook_event, "session_id": "resumed"}, log)
    rings = history_rings(log)
    assert {r.run_id for r in rings} == {"resumed"}
    assert all(r.ts < RingLog(log).rings()[-1].ts for r in rings)
    assert len(rings) == 9
    run_hook({**hook_event, "session_id": "resumed", "prompt": "later"}, log)
    assert len(history_rings(log)) == 9


def _opencode(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute("create table session (id text, parent_id text, directory text, title text)")
    db.execute("create table message (id text, session_id text, time_created integer, data text)")
    db.execute(
        "create table part (id text, message_id text, session_id text, time_created integer, "
        "data text)"
    )
    db.execute("insert into session values ('ses_top', null, ?, 't')", (CWD,))
    db.execute("insert into session values ('ses_sub', 'ses_top', ?, 'sub')", (CWD,))
    now = int(datetime.now(UTC).timestamp() * 1000)
    rows = [
        ("m1", "ses_top", now, {"id": "m1", "role": "user"},
         [{"type": "text", "text": "run the checks"}, {"type": "text", "text": "x",
                                                       "synthetic": True}]),
        ("m2", "ses_top", now + 5, {"id": "m2", "role": "assistant", "modelID": "gpt-6"},
         [{"type": "tool", "tool": "bash", "callID": "c1", "state": {
             "status": "completed", "input": {"command": "make test"}, "output": "passed",
             "time": {"start": now + 6, "end": now + 9}}},
          {"type": "tool", "tool": "bash", "callID": "c0", "state": {"status": "running"}}]),
        ("m3", "ses_sub", now + 10, {"id": "m3", "role": "assistant"},
         [{"type": "tool", "tool": "read", "callID": "c2", "state": {
             "status": "error", "input": {"filePath": "a.py"}, "error": "no such file"}}]),
    ]  # fmt: skip
    for mid, session, ms, data, parts in rows:
        db.execute("insert into message values (?, ?, ?, ?)", (mid, session, ms, json.dumps(data)))
        for n, part in enumerate(parts):
            db.execute(
                "insert into part values (?, ?, ?, ?, ?)",
                (f"{mid}-{n}", mid, session, ms + n, json.dumps(part)),
            )
    db.commit()
    db.close()


def test_opencode_database_becomes_hook_payloads():
    _opencode(cost.opencode_db())
    payloads = list(opencode_payloads())
    assert [p["action"] for p in payloads] == [
        "prompt", "tool:bash", "result:bash", "tool:read", "result:read",
    ]  # fmt: skip
    assert {p["run_id"] for p in payloads} == {"ses_top"}  # the subagent joins its parent
    assert payloads[0]["summary"] == "run the checks"
    assert payloads[1]["summary"] == "make test" and payloads[1]["model"] == "gpt-6"
    assert payloads[2]["ok"] is True and payloads[2]["output_bytes"] == 6
    assert payloads[4]["ok"] is False and payloads[4]["error"] == "no such file"


def test_grok_build_transcript_and_project_folder(tmp_path):
    project = tmp_path / "my-app"
    project.mkdir()
    slug = "-".join(p for p in project.as_posix().replace(":", "").split("/") if p)
    folder = Path(os.environ["TREERING_CURSOR_PROJECTS"]) / slug / "agent-transcripts" / "c1"
    folder.mkdir(parents=True)
    lines = [
        {"role": "user", "message": {"content": [
            {"type": "text", "text": "<user_query>\nfix it\n</user_query>"}]}},
        {"role": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "run_terminal_cmd", "input": {"command": "npm test"}},
            {"type": "tool_use", "id": "t2", "name": "Read", "input": {"path": "a.ts"}}]}},
        {"role": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "t2", "content": "abc"}]}},
    ]  # fmt: skip
    path = folder / "c1.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
    payloads = list(grok_payloads(path))
    assert [p["action"] for p in payloads] == ["prompt", "tool:Shell", "tool:Read", "result:Read"]
    assert payloads[0]["summary"] == "fix it"
    assert payloads[1]["summary"] == "npm test" and payloads[1]["module"] == "grok-build"
    assert {p["run_id"] for p in payloads} == {"c1"}
    if os.name != "nt":
        assert payloads[1]["cwd"] == project.as_posix()
    assert [p["ts"] for p in payloads] == sorted(p["ts"] for p in payloads)
    assert {p["run_id"] for p in collect(["grok-build"])} == {"c1"}


def test_grok_build_current_transcript_shape(tmp_path):
    # As current Grok Build writes them: tool_use without ids, no tool_result, a stamped
    # <user_query>, capitalized tool names, an ApplyPatch string and turn_ended lines.
    folder = Path(os.environ["TREERING_CURSOR_PROJECTS"]) / "x" / "agent-transcripts" / "c2"
    folder.mkdir(parents=True)
    text = ("<timestamp>Thursday, Aug 6, 2026, 9:41 PM (UTC+9)</timestamp>\n"
            "<user_query>\nrun the tests\n</user_query>")  # fmt: skip
    lines = [
        {"role": "user", "message": {"content": [{"type": "text", "text": text}]}},
        {"role": "assistant", "message": {"content": [
            {"type": "text", "text": "ok"},
            {"type": "tool_use", "name": "Shell", "input": {"command": "uv run pytest -q",
                                                           "description": "tests"}},
            {"type": "tool_use", "name": "StrReplace", "input": {"path": "a.py"}},
            {"type": "tool_use", "name": "ApplyPatch", "input": "*** Begin Patch"},
            {"type": "tool_use", "name": "ReadFile", "input": {"path": "a.py"}},
            {"type": "tool_use", "name": "rg", "input": {"pattern": "x"}}]}},
        {"type": "turn_ended", "status": "success"},
    ]  # fmt: skip
    path = folder / "c2.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
    payloads = list(grok_payloads(path))
    assert [p["action"] for p in payloads] == [
        "prompt",
        "tool:Shell",
        "tool:Write",
        "tool:Write",
        "tool:Read",
        "tool:Grep",
    ]
    assert payloads[0]["summary"] == "run the tests"
    assert payloads[0]["ts"].startswith("2026-08-06T12:41:00")
    assert payloads[1]["summary"] == "uv run pytest -q"
    assert [p["ts"] for p in payloads] == sorted(p["ts"] for p in payloads)


def test_cli_history_imports_and_clears(tmp_path, capsys):
    base = Path(os.environ["TREERING_CLAUDE_DIR"])
    for n in range(3):
        _claude_transcript(base, f"sess{n}", days_ago=n + 1)
    log = tmp_path / "rings.jsonl"
    assert cli.main(["history", "--log", str(log)]) == 0
    out = capsys.readouterr().out
    assert "Claude Code 3 sessions (12 calls)" in out and "treering suggest" in out
    assert cli.main(["suggest", str(log)]) == 0
    out = capsys.readouterr().out
    assert "3 of them from before TreeRing" in out and "New skill" not in out
    assert "skill '" in out
    assert cli.main(["history", "--log", str(log), "--clear"]) == 0
    assert not history_file(log).exists()


def test_cli_history_with_nothing_to_read(tmp_path, capsys):
    log = tmp_path / "rings.jsonl"
    assert cli.main(["history", "--log", str(log), "--agent", "opencode"]) == 0
    assert "no earlier sessions found" in capsys.readouterr().out


def test_init_imports_history_unless_told_not_to(tmp_path, monkeypatch, capsys):
    from treering import init

    base = Path(os.environ["TREERING_CLAUDE_DIR"])
    _claude_transcript(base, "s1")
    monkeypatch.setattr(init, "run", lambda plan, agents, remove=False: ["hook", "Restart"])
    monkeypatch.setattr(init.Path, "home", lambda: tmp_path)
    log = tmp_path / ".treering" / "rings.jsonl"
    assert cli.main(["init", "--agent", "claude", "--no-history"]) == 0
    assert "history" not in capsys.readouterr().out and not history_file(log).exists()
    assert cli.main(["init", "--agent", "claude"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1].startswith("history   Claude Code 1 sessions") and out[-1] == "Restart"
    assert history_file(log).exists()
    assert cli.main(["init", "--agent", "claude", "--remove"]) == 0
