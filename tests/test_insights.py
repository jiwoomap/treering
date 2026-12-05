import json

from treering import cli
from treering.hook import run_hook
from treering.insights import insights_data, render_insights
from treering.ringlog import RingLog
from treering.tui import UiState, _disp_width, build_screen

CWD = "/home/u/app"


def _event(name, session="s1", **fields):
    return {"session_id": session, "hook_event_name": name, "cwd": CWD, **fields}


def _call(log_path, tool, tool_input, use_id, *, error=None, response=None, model=None):
    extra = {"model": model} if model else {}
    call = {"tool_name": tool, "tool_input": tool_input, "tool_use_id": use_id, **extra}
    run_hook(_event("PreToolUse", **call), log_path)
    if error is not None:
        run_hook(_event("PostToolUseFailure", **call, error=error), log_path)
    else:
        run_hook(_event("PostToolUse", **call, tool_response=response or "ok"), log_path)


def test_insights_diagnoses_heavy_search_rework_verification_failures_and_switch(tmp_path, capsys):
    log_path = tmp_path / "rings.jsonl"

    run_hook(_event("UserPromptSubmit", prompt="where is the bug", model="m-a"), log_path)
    for i in range(6):
        _call(log_path, "Read", {"file_path": f"src/f{i}.py"}, f"r{i}", model="m-a")

    run_hook(_event("UserPromptSubmit", prompt="fix auth logic", model="m-a"), log_path)
    _call(log_path, "Read", {"file_path": "src/auth.py"}, "e0", model="m-a")
    _call(log_path, "Edit", {"file_path": "src/auth.py"}, "e1", model="m-a")
    _call(log_path, "Edit", {"file_path": "src/login.py"}, "e2", model="m-a")

    run_hook(_event("UserPromptSubmit", prompt="still broken", model="m-b"), log_path)
    _call(log_path, "Edit", {"file_path": "src/auth.py"}, "f1", model="m-b")
    _call(log_path, "Bash", {"command": "pytest -q"}, "f2", error="exit 1", model="m-b")
    _call(log_path, "Bash", {"command": "pytest -q"}, "f3", error="exit 1", model="m-b")
    _call(log_path, "Bash", {"command": "pytest -q"}, "f4", error="exit 1", model="m-b")

    rings = RingLog(log_path).rings()
    (session,) = insights_data(rings, days=0, newest_first=False)
    r1, r2, r3 = session["requests"]

    assert r1["phases"] == {"read": 6, "edit": 0, "run": 0, "fail": 0, "other": 0, "total": 6}
    assert {f["id"] for f in r1["friction"]} == {"heavy-search"}

    assert r2["phases"]["edit"] == 2 and r2["phases"]["run"] == 0
    assert {f["id"] for f in r2["friction"]} == {"no-verification"}

    r3_ids = {f["id"] for f in r3["friction"]}
    assert {"rework", "correction-chain", "failure-loop", "model-switch"} <= r3_ids
    assert session["rework_files"][0]["short"] == "src/auth.py"

    rendered = render_insights(rings, days=0, newest_first=False)
    assert (
        "heavy search" in rendered and "no verification" in rendered and "failure loop" in rendered
    )

    assert cli.main(["insights", str(log_path), "--days", "0", "--json"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed[0]["phases"]["total"] == 13

    state = UiState(tab="insights", cursor=1)
    rows = build_screen(rings, width=120, height=24, state=state)
    assert all(x + _disp_width(text) <= 120 for row in rows for x, text, _ in row)
    ui_text = "\n".join(" ".join(t for _, t, _ in sorted(r)) for r in rows)
    assert "5 Insights" in ui_text and "INSPECTOR" in ui_text and "rework" in ui_text
