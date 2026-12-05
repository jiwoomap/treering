import json
import sqlite3
from datetime import datetime

from treering import cost
from treering.graph import graph_data, render_graph
from treering.hook import run_hook
from treering.report import render_report
from treering.ringlog import RingLog
from treering.summary import render_summary, summarize

CWD = "/home/u/app"


def _event(name, session="ses_demo", **fields):
    return {"session_id": session, "hook_event_name": name, "cwd": CWD, **fields}


def _call(log_path, command, use_id, response="ok", session="ses_demo"):
    call = {"tool_name": "Bash", "tool_input": {"command": command}, "tool_use_id": use_id}
    run_hook(_event("PreToolUse", session, **call), log_path)
    run_hook(_event("PostToolUse", session, **call, tool_response=response), log_path)


def _opencode_db(path, session, turns):
    path.parent.mkdir(parents=True)
    connection = sqlite3.connect(path)
    connection.execute(
        "create table message (id text, session_id text, time_created integer, "
        "time_updated integer, data text)"
    )
    for index, (ms, usd, read) in enumerate(turns):
        tokens = {"input": 2, "output": 100, "cache": {"read": read, "write": 10}}
        data = {"role": "assistant", "cost": usd, "tokens": tokens}
        connection.execute(
            "insert into message values (?, ?, ?, ?, ?)",
            (f"m{index}", session, ms, ms, json.dumps(data)),
        )
    connection.execute(
        "insert into message values ('u', ?, 1, 1, ?)", (session, json.dumps({"role": "user"}))
    )
    connection.commit()
    connection.close()


def _ms(ts):
    return int(datetime.fromisoformat(ts).timestamp() * 1000)


def test_opencode_sessions_use_the_agents_own_figures(tmp_path, monkeypatch):
    log_path = tmp_path / "rings.jsonl"
    run_hook(_event("UserPromptSubmit", prompt="first"), log_path)
    _call(log_path, "ls", "t1")
    run_hook(_event("UserPromptSubmit", prompt="second") | {"prompt": "second"}, log_path)
    _call(log_path, "pwd", "t2")
    rings = RingLog(log_path).rings()
    first, second = (_ms(r.ts) for r in rings if r.action == "prompt")

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    turns = [(first - 5000, 1.0, 1000), (first + 1, 0.25, 300_000), (second + 1, 0.5, 5000)]
    _opencode_db(cost.opencode_db(), "ses_demo", turns)

    (session,) = summarize(rings, newest_first=False)
    assert session["cost"] == {"usd": 1.75, "exact": True} and session["cost_text"] == "$1.75"
    one, two = session["requests"]
    assert (one["cost"]["usd"], one["cost"]["exact"], one["cost_text"]) == (0.25, True, "$0.25")
    assert one["cost"]["context"] == 300_012 and two["cost_text"] == "$0.50"
    assert one["waste"][0] == "every turn re-reads 300k tokens of context"

    text = render_summary([session])
    assert "2 requests · $1.75" in text
    first_line = next(line for line in text.splitlines() if line.startswith('1. "first"'))
    assert first_line.endswith("1 call, $0.25)")
    assert "spend (API-equivalent)" in render_report(rings) and "$1.75" in render_report(rings)

    (graph,) = graph_data(rings, newest_first=False)
    requests = [n for n in graph["nodes"] if n["kind"] == "request"]
    assert [n["cost_text"] for n in requests] == ["$0.25", "$0.50"] and graph[
        "cost_text"
    ] == "$1.75"
    assert '"first"  $0.25' in render_graph(rings, newest_first=False).splitlines()[1]


def test_other_agents_get_a_marked_estimate_from_sizes(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    run_hook(_event("UserPromptSubmit", "s1", prompt="dump it"), log_path)
    _call(log_path, "npm ls --all", "t1", response="x" * 400_000, session="s1")
    (session,) = summarize(RingLog(log_path).rings(), newest_first=False)
    request = session["requests"][0]
    assert request["cost"]["exact"] is False and request["cost_text"].startswith("~$")
    assert 0.25 < request["cost"]["usd"] < 0.40
    assert session["cost_text"].startswith("~$")


def test_no_figure_when_nothing_is_known(tmp_path):
    assert cost.money(None) == "" and cost.estimate([{"bytes": None, "in_bytes": None}]) is None
    assert cost.money({"usd": 0.001, "exact": True}) == "<$0.01"
    assert cost.money({"usd": 0.04, "exact": False}) == ""
    assert cost.money({"usd": 1234.5, "exact": False}) == "~$1,234.50"
    assert cost.opencode_turns("ses_missing", tmp_path / "nope.db") == []
    broken = tmp_path / "broken.db"
    broken.write_text("not a database")
    assert cost.opencode_turns("ses_x", broken) == []
