import json

from treering import cli, init, summary
from treering.hook import run_hook
from treering.policy import DEFAULT_RULES
from treering.ringlog import RingLog
from treering.summary import render_summary, summarize, with_stored_requests

HOME = "/home/u"
CWD = "/home/u/app"


def _event(name, **fields):
    return {"session_id": "s1", "hook_event_name": name, "cwd": CWD, **fields}


def _call(log_path, tool, tool_input, use_id, response=None, error=None):
    call = {"tool_name": tool, "tool_input": tool_input, "tool_use_id": use_id}
    run_hook(_event("PreToolUse", **call), log_path, rules=DEFAULT_RULES, observe=True, home=HOME)
    if error is not None:
        run_hook(_event("PostToolUseFailure", **call, error=error), log_path)
    else:
        run_hook(_event("PostToolUse", **call, tool_response=response), log_path)


def _log(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    run_hook(_event("UserPromptSubmit", prompt="fix the login bug"), log_path)
    _call(log_path, "Read", {"file_path": "src/auth.py"}, "t1")
    _call(log_path, "Read", {"file_path": ".env"}, "t2")
    _call(log_path, "Bash", {"command": "pytest -q"}, "t3", error="exit code 1")
    run_hook(_event("SubagentStart", agent_type="explore"), log_path)
    _call(log_path, "Edit", {"file_path": "src/auth.py"}, "t4")
    _call(log_path, "Bash", {"command": "pytest -q"}, "t5", response={"exit_code": 0})
    run_hook(_event("UserPromptSubmit", prompt="push it"), log_path)
    _call(log_path, "Bash", {"command": "git push -f origin main"}, "t6", response={"stdout": ""})
    return log_path


def test_requests_group_calls_with_outcomes_and_flags(tmp_path):
    (session,) = summarize(RingLog(_log(tmp_path)).rings(), newest_first=False)
    first, second = session["requests"]
    assert (session["agent"], session["run"]) == ("claude-code", "s1")
    assert first["prompt"] == "fix the login bug" and first["calls"] == 5
    assert first["read"] == ["src/auth.py", ".env"] and first["edited"] == ["src/auth.py"]
    assert first["ran"] == [{"command": "pytest -q", "count": 2, "results": ["failed", "ok"]}]
    assert first["subagents"] == 1
    assert [f["rule"] for f in first["flagged"]] == ["dotenv"]
    assert second["prompt"] == "push it" and second["ran"][0]["results"] == []
    assert second["flagged"][0] == {
        "rule": "force-push",
        "outcome": "would ask",
        "tool": "Bash",
        "summary": "git push -f origin main",
    }


def test_rendered_summary_reads_like_a_story(tmp_path):
    text = render_summary(summarize(RingLog(_log(tmp_path)).rings(), newest_first=False))
    lines = [line.strip() for line in text.splitlines()]
    assert lines[0].startswith("claude-code session s1 ·") and lines[0].endswith("2 requests")
    assert any(line.startswith('1. "fix the login bug"') and "5 calls" in line for line in lines)
    assert "read     2 files: src/auth.py, .env" in lines
    assert "ran      pytest -q ×2 (failed, ok)" in lines
    assert "spawned  1 subagent" in lines
    assert "flagged  force-push (would ask): git push -f origin main" in lines


def test_calls_without_a_recorded_request_still_show(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    _call(log_path, "Bash", {"command": "ls"}, None, response='{"exitCode":2}')
    (session,) = summarize(RingLog(log_path).rings(), newest_first=False)
    assert session["requests"][0]["prompt"] is None
    assert session["requests"][0]["ran"][0]["results"] == ["failed"]
    assert "(earlier request, not recorded)" in render_summary([session])
    assert render_summary([]) == "no sessions recorded in this window"


def test_cursor_prompt_and_failure_events(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    base = {"conversation_id": "c1", "cwd": CWD}
    out = run_hook(
        base | {"hook_event_name": "beforeSubmitPrompt", "prompt": "run tests"}, log_path
    )
    assert json.loads(out.stdout) == {"continue": True}
    call = {"tool_name": "Shell", "tool_input": {"command": "npm test"}, "tool_use_id": "u1"}
    run_hook(base | call | {"hook_event_name": "preToolUse"}, log_path)
    failure = {"hook_event_name": "postToolUseFailure", "error_message": "timeout"}
    run_hook(base | call | failure, log_path)
    (session,) = summarize(RingLog(log_path).rings(), newest_first=False)
    request = session["requests"][0]
    assert (session["agent"], request["prompt"]) == ("grok-build", "run tests")
    assert request["ran"] == [{"command": "npm test", "count": 1, "results": ["failed"]}]


def test_cli_summary_json_and_init_registers_the_new_events(tmp_path, capsys):
    assert cli.main(["summary", str(_log(tmp_path)), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)[0]["requests"][0]["prompt"] == "push it"

    home, cwd = tmp_path / "home", tmp_path / "proj"
    home.mkdir()
    cwd.mkdir()
    plan = init.Plan(home=home, cwd=cwd, command=["/opt/bin/treering"])
    init.run(plan, ["claude", "cursor"])
    claude = json.loads(plan.claude_settings.read_text())["hooks"]
    assert set(claude) == {*init.HOOK_EVENTS, "Stop"}
    assert (
        "matcher" in claude["PostToolUseFailure"][0]
        and "matcher" not in claude["UserPromptSubmit"][0]
    )
    assert set(json.loads(plan.cursor_hooks.read_text())["hooks"]) == set(init.CURSOR_HOOK_EVENTS)
    init.run(plan, ["claude", "cursor"], remove=True)
    assert json.loads(plan.claude_settings.read_text()) == {}


def test_files_count_reads_across_requests_and_skip_searches(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    for n, prompt in enumerate(("look", "fix", "check")):
        run_hook(_event("UserPromptSubmit", prompt=prompt), log_path)
        _call(log_path, "Read", {"file_path": f"{CWD}/src/cost.py", "offset": n * 50}, f"r{n}")
        _call(log_path, "Grep", {"pattern": "usd", "path": CWD}, f"g{n}")
    _call(log_path, "Read", {"file_path": "src/cost.py", "offset": 1, "limit": 20}, "r9")
    _call(log_path, "Edit", {"file_path": "src/cost.py"}, "e1")
    _call(log_path, "Write", {"file_path": "/etc/hosts"}, "e2")
    _call(log_path, "apply_patch", {"patchText": "*** Begin Patch\n..."}, "p1")
    (session,) = summarize(RingLog(log_path).rings())
    assert session["files"] == [
        {
            "path": "src/cost.py",
            "full": f"{CWD}/src/cost.py",
            "outside": False,
            "reads": 4,
            "edits": 1,
            "requests": 3,
            "shell": 0,
            "models": [],
        },
        {
            "path": "/etc/hosts",
            "full": "/etc/hosts",
            "outside": True,
            "reads": 0,
            "edits": 1,
            "requests": 0,
            "shell": 0,
            "models": [],
        },
    ]


def test_files_match_windows_paths_regardless_of_case():
    from treering.summary import find_files

    def call(tool, path):
        return {"tool": tool, "summary": path, "cwd": "D:\\Projects\\treering"}

    requests = [
        {"_calls": [call("read", "D:\\Projects\\treering\\src\\Cost.py")]},
        {
            "_calls": [
                call("read", "d:\\projects\\treering\\src\\cost.py"),
                call("read", "D:\\Projects\\treering"),
            ]
        },
    ]
    files = find_files(requests)
    assert files[0] == {
        "path": "src/Cost.py",
        "full": "D:\\Projects\\treering\\src\\Cost.py",
        "outside": False,
        "reads": 2,
        "edits": 0,
        "requests": 2,
        "shell": 0,
        "models": [],
    }


def test_model_runs_show_which_model_ran_when(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    for n, model in enumerate(("gemini-4-neon", "gemini-4-neon", "claude-5", "gemini-4-neon")):
        run_hook(_event("UserPromptSubmit", prompt=f"p{n}", model=model), log_path)
        _call(log_path, "Read", {"file_path": "a.py"}, f"r{n}")
    (session,) = summarize(RingLog(log_path).rings())
    runs = [(r["model"], r["first"], r["last"], r["requests"]) for r in session["model_runs"]]
    assert runs == [("gemini-4-neon", 1, 2, 2), ("claude-5", 3, 3, 1), ("gemini-4-neon", 4, 4, 1)]
    assert session["files"][0]["models"] == [
        {"model": "gemini-4-neon", "calls": 3},
        {"model": "claude-5", "calls": 1},
    ]


def test_shell_commands_count_the_files_they_plainly_touch(tmp_path):
    from treering.summary import shell_files

    assert shell_files("sed -n 1,40p src/a.py; head -5 README.md") == [
        ("src/a.py", False),
        ("README.md", False),
    ]
    assert shell_files("sed -i 's/a/b/' pyproject.toml") == [("pyproject.toml", True)]
    assert shell_files("cat > notes.md <<'EOF'\nx > y.txt\nEOF") == [("notes.md", True)]
    assert shell_files("uv run pytest -q 2>&1 | tail -3") == []
    assert shell_files("python3 - <<'EOF'\nopen('a.py', 'w')\nEOF") == []

    log_path = tmp_path / "rings.jsonl"
    run_hook(_event("UserPromptSubmit", prompt="fix"), log_path)
    _call(log_path, "Bash", {"command": f"cat {CWD}/src/a.py"}, "b1")
    _call(log_path, "Bash", {"command": "sed -i 's/x/y/' src/a.py"}, "b2")
    _call(log_path, "Bash", {"command": "pytest -q"}, "b3")
    (session,) = summarize(RingLog(log_path).rings())
    (entry,) = session["files"]
    assert (entry["path"], entry["reads"], entry["edits"], entry["shell"]) == ("src/a.py", 1, 1, 2)
    assert session["shell_calls"] == 3


def test_shell_files_drop_cut_words_and_variables():
    from treering.summary import SHELL_SUMMARY_LIMIT, shell_files

    cut = ("cat src/a.py && " + "echo x && " * 30)[: SHELL_SUMMARY_LIMIT - 12] + " cat src/treeri"
    cut = cut[:SHELL_SUMMARY_LIMIT]
    assert len(cut) == SHELL_SUMMARY_LIMIT
    assert [p for p, _ in shell_files(cut)] == ["src/a.py"]
    assert shell_files("cat src/treering.py") == [("src/treering.py", False)]
    assert shell_files("for r in a b; do cat out/r_$r.jsonl; done") == []


def test_files_outside_the_project_sort_last(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    run_hook(_event("UserPromptSubmit", prompt="fix"), log_path)
    _call(log_path, "Bash", {"command": "cat /tmp/scratch/a.json /tmp/scratch/a.json"}, "b1")
    _call(log_path, "Bash", {"command": "cat src/a.py"}, "b2")
    (session,) = summarize(RingLog(log_path).rings())
    assert [(f["path"], f["outside"]) for f in session["files"]] == [
        ("src/a.py", False),
        ("/tmp/scratch/a.json", True),
    ]


def test_session_span_adds_dates_when_not_today_or_across_midnight():
    from datetime import datetime, timedelta

    from treering.summary import session_span

    now = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
    today = session_span(now.isoformat(), (now + timedelta(minutes=5)).isoformat())
    assert today == "12:00-12:05"
    old = now - timedelta(days=3)
    assert session_span(old.isoformat(), old.isoformat()) == f"{old.month}/{old.day} 12:00-12:00"
    late = now.replace(hour=23, minute=40) - timedelta(days=1)
    early = now.replace(hour=0, minute=20)
    assert session_span(late.isoformat(), early.isoformat(), "–") == (
        f"{late.month}/{late.day} 23:40–{early.month}/{early.day} 00:20"
    )


def test_a_cleaned_ring_keeps_its_own_hash(tmp_path):
    log = RingLog(tmp_path / "rings.jsonl")
    log.append(run_id="s", module="claude-code", action="prompt", summary="hi")
    ring = log.append(
        run_id="s", module="claude-code", action="tool:Send", summary='{"message":"done"}'
    )
    cleaned = with_stored_requests(log.rings())[1]
    assert cleaned.payload["summary"] == "done"
    assert (cleaned.hash, cleaned.prev_hash) == (ring.hash, ring.prev_hash)


def test_a_session_is_looked_through_for_its_agent_only_once(tmp_path, monkeypatch):
    looked = []
    find = summary.session_agent
    monkeypatch.setattr(summary, "session_agent", lambda rings: looked.append(1) or find(rings))
    rings = RingLog(_log(tmp_path)).rings()
    summarize(rings, days=0)
    assert len(rings) > 1 and len(looked) == len({r.run_id for r in rings})
