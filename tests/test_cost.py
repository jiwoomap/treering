import json
import sqlite3
import time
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
    time.sleep(0.005)
    run_hook(_event("UserPromptSubmit", prompt="second") | {"prompt": "second"}, log_path)
    _call(log_path, "pwd", "t2")
    rings = RingLog(log_path).rings()
    first, second = (_ms(r.ts) for r in rings if r.action == "prompt")

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    turns = [(first - 5000, 1.0, 1000), (first + 1, 0.25, 300_000), (second + 1, 0.5, 5000)]
    _opencode_db(cost.opencode_db(), "ses_demo", turns)

    (session,) = summarize(rings, newest_first=False)
    assert session["cost"]["exact"] is True and session["cost_text"] == "$1.75"
    assert session["cost"]["unassigned_usd"] == 1.0
    assigned = sum(request["cost"]["usd"] for request in session["requests"])
    assert session["cost"]["usd"] == assigned + session["cost"]["unassigned_usd"] == 1.75
    one, two = session["requests"]
    assert (one["cost"]["usd"], one["cost"]["exact"], one["cost_text"]) == (0.25, True, "$0.25")
    assert one["cost"]["context"] == 300_012 and two["cost_text"] == "$0.50"
    assert one["waste"][0] == "every turn re-reads 300k tokens of context"

    text = render_summary([session])
    assert "2 requests · $1.75" in text
    assert "includes $1.00 before the first recorded request" in text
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


def _opencode_sessions(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.execute("create table if not exists session (id text, parent_id text, title text)")
    connection.executemany("insert into session values (?, ?, ?)", rows)
    connection.commit()
    connection.close()


def test_opencode_child_sessions_become_a_subagent_branch_of_their_root(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    rows = [("ses_root", None, "main"), ("ses_kid", "ses_root", "explore: find the bug")]
    _opencode_sessions(cost.opencode_db(), rows + [("ses_grandkid", "ses_kid", "look_at")])
    assert cost.opencode_lineage("ses_root") is None
    assert cost.opencode_lineage("ses_kid") == ("ses_root", "explore: find the bug")
    assert cost.opencode_lineage("ses_grandkid") == ("ses_root", "look_at")
    assert cost.opencode_lineage("not-opencode") is None

    log_path = tmp_path / "rings.jsonl"
    run_hook(
        _event("UserPromptSubmit", "ses_root", prompt="fix it") | {"agent": "opencode"}, log_path
    )
    run_hook(_event("UserPromptSubmit", "ses_kid", prompt="task from the parent"), log_path)
    run_hook(_event("SubagentStart", "ses_kid") | {"agent": "opencode"}, log_path)
    call = {"tool_name": "bash", "tool_input": {"command": "ls"}, "tool_use_id": "toolu_1"}
    run_hook(_event("PreToolUse", "ses_kid", **call) | {"agent": "opencode"}, log_path)
    twin = call | {"tool_name": "Bash", "tool_input": {"command": "ls", "description": "list"}}
    run_hook(_event("PreToolUse", "ses_kid", **twin), log_path)

    rings = RingLog(log_path).rings()
    assert [r.action for r in rings] == ["prompt", "event:SubagentStart", "tool:bash"]
    assert {r.run_id for r in rings} == {"ses_root"} and {r.module for r in rings} == {"opencode"}
    assert rings[1].payload["summary"] == "explore: find the bug"
    assert rings[2].payload["agent_id"] == "ses_kid"
    lines = [" ".join(line.split()) for line in render_graph(rings).splitlines()]
    assert lines[2:5] == ["│ ├─╮ subagent explore: find the bug", "│ │ ○ bash ls", "│ ├─╯"]


def test_opencode_sessions_without_recorded_requests_take_them_from_its_history(
    tmp_path, monkeypatch
):
    log_path = tmp_path / "rings.jsonl"
    _call(log_path, "ls", "t1", session="ses_demo")
    time.sleep(0.005)
    _call(log_path, "pytest -q", "t2", session="ses_demo")
    rings = RingLog(log_path).rings()
    began = _ms(rings[0].ts)
    middle = _ms(rings[1].ts) + 1

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    db = cost.opencode_db()
    db.parent.mkdir(parents=True)
    connection = sqlite3.connect(db)
    connection.execute(
        "create table message (id text, session_id text, time_created integer, data text)"
    )
    connection.execute(
        "create table part (id text, message_id text, time_created integer, data text)"
    )
    banner = "[analyze-mode]\nANALYSIS MODE. Gather context.\n---\nrun the tests"
    messages = [
        ("m0", began - 9000, "user", "an earlier request"),
        ("m1", began - 500, "user", "list the files"),
        ("m2", began - 400, "assistant", "sure"),
        ("m3", middle, "user", banner),
        ("m4", middle + 1, "user", "<system-reminder>tasks finished</system-reminder>"),
    ]
    for message_id, created, role, text in messages:
        connection.execute(
            "insert into message values (?, 'ses_demo', ?, ?)",
            (message_id, created, json.dumps({"role": role})),
        )
        part = json.dumps({"type": "text", "text": text})
        connection.execute(
            "insert into part values (?, ?, ?, ?)", (f"p{message_id}", message_id, created, part)
        )
    connection.commit()
    connection.close()

    assert [text for _, text in cost.opencode_prompts("ses_demo")] == [
        "an earlier request",
        "list the files",
        "run the tests",
    ]
    (session,) = summarize(rings, newest_first=False)
    assert session["agent"] == "opencode"
    assert [r["prompt"] for r in session["requests"]] == ["list the files", "run the tests"]
    assert [r["calls"] for r in session["requests"]] == [1, 1]

    (graph,) = graph_data(rings, newest_first=False)
    requests = [n for n in graph["nodes"] if n["kind"] == "request"]
    assert [n["text"] for n in requests] == ["list the files", "run the tests"]
    assert all(n.get("stored") and "seq" not in n for n in requests)
    assert "(earlier request, not recorded)" not in render_graph(rings)


def test_opencode_child_session_costs_roll_up_to_root(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    log_path = tmp_path / "rings.jsonl"
    run_hook(
        _event("UserPromptSubmit", "ses_root", prompt="audit") | {"agent": "opencode"}, log_path
    )
    _call(log_path, "ls", "t1", session="ses_root")
    rings = RingLog(log_path).rings()
    start = _ms(rings[0].ts)

    db = cost.opencode_db()
    _opencode_sessions(
        db,
        [
            ("ses_root", None, "main"),
            ("ses_kid", "ses_root", "explore"),
            ("ses_gk", "ses_kid", "deep"),
        ],
    )
    connection = sqlite3.connect(db)
    connection.execute(
        "create table message (id text, session_id text, time_created integer, "
        "time_updated integer, data text)"
    )
    for idx, (sid, offset, usd) in enumerate(
        [("ses_root", 1, 0.20), ("ses_kid", 2, 0.35), ("ses_gk", 3, 0.15)]
    ):
        data = {"role": "assistant", "cost": usd, "tokens": {"input": 10, "cache": {"read": 100}}}
        connection.execute(
            "insert into message values (?, ?, ?, ?, ?)",
            (f"m{idx}", sid, start + offset, start + offset, json.dumps(data)),
        )
    connection.commit()
    connection.close()

    (session,) = summarize(rings, newest_first=False)
    assert session["cost"] == {"usd": 0.7, "exact": True}
    assert session["requests"][0]["cost"]["usd"] == 0.7

    run_hook(
        _event(
            "PreToolUse",
            "ses_gk",
            tool_name="read",
            tool_input={"file_path": "a.py"},
            tool_use_id="gk1",
            parent_session_id="ses_kid",
            agent="opencode",
        ),
        log_path,
    )
    last = RingLog(log_path).rings()[-1]
    assert last.run_id == "ses_root" and last.payload["agent_id"] == "ses_gk"


def test_cursor_lineage_reads_composer_headers_and_kv_fallback(tmp_path, monkeypatch):
    db = tmp_path / "state.vscdb"
    connection = sqlite3.connect(db)
    connection.execute(
        "create table composerHeaders (composerId text primary key, isSubagent integer, "
        "subagentTypeName text, value text)"
    )
    connection.execute("create table cursorDiskKV (key text unique, value blob)")
    headers = [
        ("root-1", 0, None, json.dumps({"name": "Main chat"})),
        (
            "child-1",
            1,
            "explore",
            json.dumps(
                {
                    "name": "Find auth bug",
                    "subagentInfo": {
                        "parentComposerId": "root-1",
                        "rootParentConversationId": "root-1",
                        "subagentTypeName": "explore",
                    },
                }
            ),
        ),
        (
            "nested-1",
            1,
            "cursor-guide",
            json.dumps({"subagentInfo": {"parentComposerId": "child-1"}}),
        ),
    ]
    connection.executemany("insert into composerHeaders values (?, ?, ?, ?)", headers)
    legacy = {
        "name": "Legacy worker",
        "subagentInfo": {"parentComposerId": "root-1", "subagentTypeName": "general"},
    }
    connection.execute(
        "insert into cursorDiskKV values (?, ?)", ("composerData:kv-1", json.dumps(legacy))
    )
    connection.commit()
    connection.close()

    monkeypatch.setenv("TREERING_CURSOR_DB", str(db))
    assert cost.cursor_lineage("root-1") is None
    assert cost.cursor_lineage("child-1") == ("root-1", "explore: Find auth bug")
    assert cost.cursor_lineage("nested-1") == ("root-1", "cursor-guide")
    assert cost.cursor_lineage("kv-1") == ("root-1", "general: Legacy worker")
    assert cost.cursor_lineage("unknown") is None
    assert cost.cursor_lineage("child-1", tmp_path / "missing.vscdb") is None


def test_short_model_trims_provider_and_default_suffix():
    assert cost.short_model("google-vertex-anthropic/claude-opus-4-8@default") == "claude-opus-4-8"
    assert cost.short_model("claude-fable-5-2@default") == "claude-fable-5-2"
    assert cost.short_model(None) == "" and cost.short_model("gpt-5") == "gpt-5"


def test_opencode_session_shows_the_model_from_its_own_store(tmp_path, monkeypatch):
    log_path = tmp_path / "rings.jsonl"
    run_hook(_event("UserPromptSubmit", "ses_demo", prompt="hi") | {"agent": "opencode"}, log_path)
    _call(log_path, "ls", "t1", session="ses_demo")
    rings = RingLog(log_path).rings()
    start = _ms(rings[0].ts)

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    db = cost.opencode_db()
    db.parent.mkdir(parents=True)
    connection = sqlite3.connect(db)
    connection.execute(
        "create table message (id text, session_id text, time_created integer, data text)"
    )
    for index, model in enumerate(("sonnet-4@default", "anthropic/claude-opus-4-8@default")):
        data = {"role": "assistant", "cost": 0.1, "tokens": {"input": 1}, "modelID": model}
        connection.execute(
            "insert into message values (?, 'ses_demo', ?, ?)",
            (f"m{index}", start + index, json.dumps(data)),
        )
    connection.commit()
    connection.close()

    (session,) = summarize(rings, newest_first=False)
    assert session["model"] == "claude-opus-4-8"
    assert "claude-opus-4-8" in render_graph(rings, newest_first=False).splitlines()[0]
    (graph,) = graph_data(rings, newest_first=False)
    assert graph["model"] == "claude-opus-4-8"


def test_cursor_tool_calls_record_the_model_from_the_hook(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    event = {
        "hook_event_name": "preToolUse",
        "conversation_id": "conv-7",
        "tool_name": "Read",
        "tool_input": {"file_path": "a.py"},
        "tool_use_id": "r1",
        "model_id": "claude-opus-4-7",
        "model": "claude-opus-4-7-thinking-max",
        "cwd": "/home/u/app",
    }
    run_hook(event, log_path)
    assert RingLog(log_path).rings()[0].payload["model"] == "claude-opus-4-7"
    (session,) = summarize(RingLog(log_path).rings())
    assert session["model"] == "claude-opus-4-7"


def _multi_model_store(tmp_path, monkeypatch, rings):
    prompts = [_ms(r.ts) for r in rings if r.action == "prompt"]
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    db = cost.opencode_db()
    db.parent.mkdir(parents=True)
    connection = sqlite3.connect(db)
    connection.execute(
        "create table message (id text, session_id text, time_created integer, data text)"
    )
    connection.execute("create table session (id text, parent_id text, title text)")
    connection.execute("insert into session values ('ses_demo', null, 'main')")
    connection.execute("insert into session values ('ses_kid', 'ses_demo', 'explore: dig')")
    turns = [
        ("ses_demo", prompts[0] + 1, "claude-fable-5-2@default", 1.00),
        ("ses_demo", prompts[0] + 2, "claude-fable-5-2@default", 0.50),
        ("ses_kid", prompts[0] + 3, "claude-haiku-4-5", 0.02),
        ("ses_demo", prompts[1] + 1, "anthropic/claude-opus-4-8@default", 4.00),
        ("ses_demo", prompts[1] + 2, "claude-fable-5-2@default", 0.25),
        ("ses_demo", prompts[2] + 1, "anthropic/claude-opus-4-8@default", 2.00),
    ]
    for index, (owner, created, model, usd) in enumerate(turns):
        data = json.dumps(
            {"role": "assistant", "cost": usd, "tokens": {"input": 1}, "modelID": model}
        )
        connection.execute(
            "insert into message values (?, ?, ?, ?)", (f"m{index}", owner, created, data)
        )
    connection.commit()
    connection.close()


def test_cost_is_split_by_model_per_session_request_and_subagent(tmp_path, monkeypatch):
    log_path = tmp_path / "rings.jsonl"
    for index, prompt in enumerate(("first", "second", "third")):
        time.sleep(0.03)
        run_hook(_event("UserPromptSubmit", prompt=prompt) | {"agent": "opencode"}, log_path)
        _call(log_path, f"echo {index}", f"t{index}")
        if index == 0:
            inside = {"tool_name": "grep", "tool_input": {"pattern": "x"}, "tool_use_id": "k1"}
            child = _event("PreToolUse", "ses_kid", **inside) | {"agent": "opencode"}
            run_hook(
                child | {"parent_session_id": "ses_demo", "agent_type": "explore: dig"}, log_path
            )
    rings = RingLog(log_path).rings()
    _multi_model_store(tmp_path, monkeypatch, rings)

    (session,) = summarize(rings, newest_first=False)
    assert [(m["model"], m["text"]) for m in session["models"]] == [
        ("claude-fable-5-2", "$1.75"),
        ("claude-haiku-4-5", "$0.02"),
        ("claude-opus-4-8", "$6.00"),
    ]
    assert session["cost_text"] == "$7.77" and session["model"] == "claude-opus-4-8"
    first, second, third = session["requests"]
    assert [r["main_model"] for r in (first, second, third)] == [
        "claude-fable-5-2",
        "claude-opus-4-8",
        "claude-opus-4-8",
    ]
    assert [r["switched"] for r in (first, second, third)] == [False, True, False]
    assert first["sub_models"] == {
        "ses_kid": [{"model": "claude-haiku-4-5", "usd": 0.02, "exact": True, "text": "$0.02"}]
    }
    assert ["model", "claude-fable-5-2 $1.50 · claude-haiku-4-5 $0.02", ""] in first["lines"]
    assert ["model", "⇄ claude-opus-4-8 $4.00 · claude-fable-5-2 $0.25", ""] in second["lines"]
    assert not any(line[0] == "model" for line in third["lines"])

    text = render_summary([session])
    assert (
        "   models   claude-fable-5-2 $1.75 · claude-haiku-4-5 $0.02 · claude-opus-4-8 $6.00"
        in text
    )

    lines = [
        " ".join(line.split()) for line in render_graph(rings, newest_first=False).splitlines()
    ]
    assert "claude-fable-5-2 $1.75 · claude-haiku-4-5 $0.02 · claude-opus-4-8 $6.00" in lines[0]
    assert any(line.endswith('"second" $4.25 ⇄ claude-opus-4-8') for line in lines)
    assert "│ ├─╮ subagent explore: dig claude-haiku-4-5 $0.02" in lines

    (graph,) = graph_data(rings)
    branch = next(n for n in graph["nodes"] if n["kind"] == "open")
    assert (
        branch["text"] == "subagent explore: dig"
        and branch["models"][0]["model"] == "claude-haiku-4-5"
    )
    requests = [n for n in graph["nodes"] if n["kind"] == "request"]
    assert [n["switched"] for n in requests] == [False, True, False]


def test_models_seen_on_hook_events_are_estimated_per_model(tmp_path):
    log_path = tmp_path / "rings.jsonl"

    def cursor(name, model, **fields):
        return {"hook_event_name": name, "conversation_id": "c1", "model_id": model, **fields}

    run_hook(cursor("beforeSubmitPrompt", "gpt-5", prompt="one"), log_path)
    big = {"tool_name": "Shell", "tool_input": {"command": "cat big"}, "tool_use_id": "a"}
    run_hook(cursor("preToolUse", "gpt-5", **big), log_path)
    run_hook(cursor("postToolUse", "gpt-5", **big, tool_output="x" * 400_000), log_path)
    run_hook(cursor("beforeSubmitPrompt", "sonnet-4", prompt="two"), log_path)
    small = {"tool_name": "Shell", "tool_input": {"command": "ls"}, "tool_use_id": "b"}
    run_hook(cursor("preToolUse", "sonnet-4", **small), log_path)

    (session,) = summarize(RingLog(log_path).rings(), newest_first=False)
    one, two = session["requests"]
    assert (one["main_model"], two["main_model"], two["switched"]) == ("gpt-5", "sonnet-4", True)
    assert one["models"][0]["model"] == "gpt-5" and one["models"][0]["text"].startswith("~$")
    assert [m["model"] for m in session["models"]] == ["gpt-5", "sonnet-4"]
    assert ["model", "⇄ sonnet-4", ""] in two["lines"]


DAY_MS = 86_400_000


def _grok_build_rings(log_path, **usage):
    def event(name, **fields):
        return {"hook_event_name": name, "conversation_id": "c1", "model_id": "gem-1", **fields}

    calls = [
        {"tool_name": "Read", "tool_input": {"file_path": f"{name}.py"}, "tool_use_id": name}
        for name in ("a", "b", "c")
    ]
    run_hook(event("beforeSubmitPrompt", prompt="go"), log_path)
    for call in calls[:2]:
        run_hook(event("preToolUse", **call), log_path)
    for call in calls[:2]:
        run_hook(event("postToolUse", **call, tool_output="ok"), log_path)
    for call in (calls[2], calls[2] | {"tool_name": "Write"}):
        run_hook(event("preToolUse", **call), log_path)
        run_hook(event("postToolUse", **call, tool_output="ok"), log_path)
    if usage:
        _stop(log_path, **usage)
    run_hook(event("beforeSubmitPrompt", prompt="thanks"), log_path)
    return RingLog(log_path).rings()


def _grok_build_state(tmp_path, monkeypatch, rings, category, cents, tokens, complete=False):
    started = next(r.ts for r in rings if r.action == "prompt")
    day = _ms(started) // DAY_MS * DAY_MS
    spend = {"day": str(day), "category": category, "spendCents": cents, "totalTokens": str(tokens)}
    chart = {
        "fetchedAt": day + (DAY_MS if complete else 1),
        "response": json.dumps({"dailySpend": [spend]}),
    }
    bubble = {
        "type": 1,
        "createdAt": started.replace("+00:00", "Z"),
        "contextWindowStatusAtCreation": {"tokensUsed": 100_000},
    }
    db = tmp_path / "state.vscdb"
    connection = sqlite3.connect(db)
    connection.execute("create table cursorDiskKV (key text unique, value blob)")
    connection.execute("create table ItemTable (key text unique, value blob)")
    connection.execute(
        "insert into cursorDiskKV values ('bubbleId:c1:b1', ?)", (json.dumps(bubble),)
    )
    connection.execute(
        "insert into ItemTable values (?, ?)", (cost.USAGE_KEY, json.dumps({"charts": [chart]}))
    )
    connection.commit()
    connection.close()
    monkeypatch.setenv("TREERING_CURSOR_DB", str(db))


def test_grok_build_uses_the_stored_context_and_the_billed_rate(tmp_path, monkeypatch):
    rings = _grok_build_rings(tmp_path / "rings.jsonl")
    _grok_build_state(tmp_path, monkeypatch, rings, "gem-1-high", 1000, 10_000_000)

    assert cost.cursor_contexts("c1")[0][0][1] == 100_000
    (session,) = summarize(rings, newest_first=False)
    request = session["requests"][0]
    assert session["agent"] == "grok-build" and request["calls"] == 4
    assert 0.2 <= request["cost"]["usd"] < 0.201 and request["cost"]["exact"] is False
    assert request["cost_text"] == "~$0.20" and session["models"][0]["model"] == "gem-1"


def test_grok_build_day_total_never_exceeds_what_was_billed(tmp_path, monkeypatch):
    rings = _grok_build_rings(tmp_path / "rings.jsonl")
    _grok_build_state(tmp_path, monkeypatch, rings, "gem-1-high", 5, 50_000, complete=True)
    (session,) = summarize(rings, newest_first=False)
    assert session["cost"] == {"usd": 0.05, "exact": False}

    (tmp_path / "open").mkdir()
    _grok_build_state(tmp_path / "open", monkeypatch, rings, "gem-1-high", 5, 50_000)
    (session,) = summarize(rings, newest_first=False)
    assert 0.2 <= session["cost"]["usd"] < 0.201


def test_grok_build_falls_back_to_the_price_table_for_unbilled_models(tmp_path, monkeypatch):
    rings = _grok_build_rings(tmp_path / "rings.jsonl")
    _grok_build_state(tmp_path, monkeypatch, rings, "another-model", 1000, 10_000_000)
    table = {
        "one": {"models": {"vendor/gem-1": {"cost": {"input": 10, "output": 50, "cache_read": 2}}}},
        "two": {"models": {"gem-1@default": {"cost": {"input": 30, "output": 70}}}},
        "free": {"models": {"gem-1": {"cost": {"input": 0, "output": 0}}}},
    }
    path = cost.price_table_path()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(table))

    assert cost.table_price("gem-1") == {"input": 20.0, "output": 60.0, "cache_read": 2.0}
    assert cost.table_price("unknown") is None
    (session,) = summarize(rings, newest_first=False)
    assert 0.4 <= session["cost"]["usd"] < 0.41


def _stop(log_path, **usage):
    event = {"hook_event_name": "stop", "conversation_id": "c1", "model_id": "gem-1"}
    return run_hook(event | {"generation_id": "g1", "status": "completed"} | usage, log_path)


def test_grok_build_stop_hook_records_the_turns_reported_tokens(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    result = _stop(log_path, input_tokens=44_457, output_tokens=44, cache_read_tokens=6_784)
    assert result.stdout == "{}"
    (ring,) = RingLog(log_path).rings()
    assert ring.action == "event:Stop" and ring.payload["model"] == "gem-1"
    assert ring.payload["usage"] == {"input": 44_457, "output": 44, "cache_read": 6_784}


def test_grok_build_prices_the_main_agent_from_reported_tokens(tmp_path, monkeypatch):
    usage = {"input_tokens": 900_000, "output_tokens": 100_000, "cache_read_tokens": 800_000}
    rings = _grok_build_rings(tmp_path / "rings.jsonl", **usage)
    _grok_build_state(tmp_path, monkeypatch, rings, "gem-1-high", 1000, 10_000_000)

    (session,) = summarize(rings, newest_first=False)
    request = session["requests"][0]
    assert request["cost"]["usd"] == 1.0 and request["cost"]["reported"] is True
    assert request["main_model"] == "gem-1" and request["cost_text"] == "~$1.00"


def test_grok_build_reported_tokens_fall_back_to_list_prices(tmp_path, monkeypatch):
    log_path = tmp_path / "rings.jsonl"
    prompt = {"hook_event_name": "beforeSubmitPrompt", "conversation_id": "c1", "prompt": "hi"}
    run_hook(prompt, log_path)
    _stop(log_path, input_tokens=1_000_000, output_tokens=100_000, cache_read_tokens=500_000)
    rings = RingLog(log_path).rings()
    _grok_build_state(tmp_path, monkeypatch, rings, "another-model", 1000, 10_000_000)

    (session,) = summarize(rings, newest_first=False)
    expected = (500_000 * 3.0 + 500_000 * 0.30 + 100_000 * 15.0) / 1_000_000
    assert abs(session["requests"][0]["cost"]["usd"] - expected) < 1e-4
    assert "assumed rates" in session["cost"]["note"]


def test_grok_build_reprices_stop_without_calls_when_daily_billing_arrives(tmp_path, monkeypatch):
    log_path = tmp_path / "rings.jsonl"
    _stop(log_path, input_tokens=1_000_000, output_tokens=0)
    rings = RingLog(log_path).rings()
    day = _ms(rings[0].ts) // DAY_MS * DAY_MS
    billing = {(day - DAY_MS, "gem-1"): {"tokens": 1_000_000, "usd": 8, "complete": True}}
    monkeypatch.setattr(cost, "cursor_billing", lambda: billing)
    prices = {"input": 5, "output": 10, "cache_read": 1}
    monkeypatch.setattr(cost, "table_price", lambda model: prices)

    (before,) = summarize(rings)
    assert before["cost_text"] == "~$5.00"
    assert "list rates" in before["requests"][0]["cost"]["note"]

    billing[day, "gem-1-high"] = {"tokens": 1_000_000, "usd": 2, "complete": False}
    (after,) = summarize(rings)
    assert after["cost_text"] == "~$2.00"
    assert "daily billed rate" in after["requests"][0]["cost"]["note"]


def test_claude_code_transcript_supplies_exact_cost_model_and_clean_prompts(tmp_path, monkeypatch):
    claude_home = tmp_path / "claude"
    monkeypatch.setenv("TREERING_CLAUDE_DIR", str(claude_home))
    log_path = tmp_path / "rings.jsonl"
    session_id = "cc-session-1"

    log = RingLog(log_path)
    t0 = "2026-12-07T14:51:41.000000+00:00"
    t1 = "2026-12-07T14:51:43.000000+00:00"
    t2 = "2026-12-07T14:51:44.000000+00:00"
    log.append(
        ts=t0,
        run_id=session_id,
        module="claude-code",
        action="prompt",
        summary='<wake reason="mention" current-time="2026-12-07T14:51:40Z"><project><thread><m',
    )
    log.append(
        ts=t1,
        run_id=session_id,
        module="claude-code",
        action="tool:mcp__remote__send_message",
        tool_use_id="u1",
        summary='{"message":"\\ud655\\uc778\\ud588\\uc2b5\\ub2c8\\ub2e4"}',
        decision="allow",
        input_bytes=40,
    )
    log.append(
        ts=t2,
        run_id=session_id,
        module="claude-code",
        action="result:mcp__remote__send_message",
        tool_use_id="u1",
        summary='{"message":"\\ud655\\uc778\\ud588\\uc2b5\\ub2c8\\ub2e4"}',
        ok=True,
        output_bytes=12,
    )

    proj = claude_home / "projects" / "-work-app"
    proj.mkdir(parents=True)
    transcript = proj / f"{session_id}.jsonl"
    records = [
        {
            "type": "user",
            "timestamp": "2026-12-07T14:51:41.200Z",
            "message": {
                "content": (
                    '<wake reason="mention" current-time="2026-12-07T14:51:40Z">'
                    '<project><thread><message trigger="true" from="human">했다</message>'
                    "</thread></project></wake>"
                )
            },
        },
        {
            "type": "assistant",
            "timestamp": "2026-12-07T14:51:42.500Z",
            "message": {
                "id": "msg_1",
                "model": "claude-opus-5-5",
                "usage": {
                    "input_tokens": 10,
                    "output_tokens": 50,
                    "cache_read_input_tokens": 50000,
                    "cache_creation_input_tokens": 1000,
                },
            },
        },
        {
            "type": "assistant",
            "timestamp": "2026-12-07T14:51:42.900Z",
            "message": {
                "id": "msg_1",
                "model": "claude-opus-5-5",
                "usage": {
                    "input_tokens": 10,
                    "output_tokens": 200,
                    "cache_read_input_tokens": 50000,
                    "cache_creation_input_tokens": 1000,
                },
            },
        },
        {
            "type": "cost-state",
            "sessionId": session_id,
            "totalCostUSD": 0.42,
            "hasUnknownModelCost": False,
            "modelUsage": {"claude-opus-5-5": {"costUSD": 0.42}},
        },
    ]
    transcript.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

    rings = log.rings()
    (session,) = summarize(rings, days=0, newest_first=False)
    assert session["model"] == "claude-opus-5-5"
    assert session["cost"] == {"usd": 0.42, "exact": True}
    assert session["cost_text"] == "$0.42"
    assert session["requests"][0]["prompt"] == "했다"

    (graph,) = graph_data(rings, days=0, newest_first=False)
    req_node = next(n for n in graph["nodes"] if n["kind"] == "request")
    call_node = next(n for n in graph["nodes"] if n["kind"] == "call")
    assert req_node["text"] == "했다"
    assert req_node["cost_text"] == "~$0.42"
    assert req_node["cost"]["exact"] is False
    assert req_node["models"][0]["exact"] is False
    assert call_node["text"] == "확인했습니다"


def test_claude_keeps_background_spend_separate_and_ignores_synthetic_turns(tmp_path, monkeypatch):
    monkeypatch.setenv("TREERING_CLAUDE_DIR", str(tmp_path))
    project = tmp_path / "projects" / "app"
    project.mkdir(parents=True)
    path = project / "cc.jsonl"
    log = RingLog(tmp_path / "rings.jsonl")
    rows = []
    for index in (1, 2):
        ts = f"2026-12-10T00:0{index}:00+00:00"
        log.append(ts=ts, run_id="cc", module="claude-code", action="prompt", summary=str(index))
        rows.append(
            {
                "type": "assistant",
                "timestamp": ts,
                "message": {
                    "id": str(index),
                    "model": "opus",
                    "usage": {"input_tokens": index * 100_000},
                },
            }
        )
    rows.append(
        {
            "type": "cost-state",
            "totalCostUSD": 3.25,
            "modelUsage": {"opus": {"costUSD": 3}, "haiku": {"costUSD": 0.25}},
        }
    )
    synthetic = {"id": "s", "model": "<synthetic>", "usage": {"input_tokens": 100}}
    rows.append({"type": "assistant", "timestamp": ts, "message": synthetic})
    path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    (session,) = summarize(log.rings(), days=0, newest_first=False)
    assert session["cost_text"] == "$3.25"
    assert session["cost"]["unassigned_usd"] == 0.25
    assert session["models_text"] == "opus $3.00 · haiku $0.25"
    assert [r["cost_text"] for r in session["requests"]] == ["~$1.00", "~$2.00"]
    assert all(r["main_model"] == "opus" for r in session["requests"])

    rows.append(rows[0] | {"message": rows[0]["message"] | {"id": "new"}})
    path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    (resumed,) = summarize(log.rings(), days=0)
    assert resumed["cost"]["exact"] is False
    assert resumed["cost_text"] == "~$2.00"


def test_effort_is_captured_from_state_and_shown_in_insights(tmp_path, monkeypatch):
    from treering.insights import insights_data, render_insights

    db = tmp_path / "state.vscdb"
    connection = sqlite3.connect(db)
    connection.execute("create table cursorDiskKV (key text unique, value blob)")
    composer = {
        "modelConfig": {
            "modelName": "gemini-4-neon",
            "selectedModels": [
                {
                    "modelId": "gemini-4-neon",
                    "parameters": [{"id": "reasoning_effort", "value": "medium"}],
                }
            ],
        }
    }
    connection.execute(
        "insert into cursorDiskKV values (?, ?)", ("composerData:c-eff", json.dumps(composer))
    )
    connection.commit()
    connection.close()
    monkeypatch.setenv("TREERING_CURSOR_DB", str(db))

    assert cost.cursor_effort("c-eff") == "medium"
    assert cost.effort_from_model("claude-opus-4-7-thinking-max") == "max"
    assert cost.effort_from_model("gemini-4-neon") == ""

    log_path = tmp_path / "rings.jsonl"
    run_hook(
        {
            "hook_event_name": "beforeSubmitPrompt",
            "conversation_id": "c-eff",
            "model_id": "gemini-4-neon",
            "prompt": "check effort",
        },
        log_path,
    )
    run_hook(
        {
            "hook_event_name": "preToolUse",
            "conversation_id": "c-eff",
            "model_id": "gemini-4-neon",
            "tool_name": "Read",
            "tool_input": {"file_path": "a.py"},
            "tool_use_id": "r1",
        },
        log_path,
    )
    rings = RingLog(log_path).rings()
    assert rings[0].payload["effort"] == "medium"
    (session,) = insights_data(rings, days=0, newest_first=False)
    assert session["requests"][0]["effort"] == "medium"
    assert "gemini-4-neon · medium" in render_insights(rings, days=0, newest_first=False)


def test_claude_estimate_counts_subagent_transcripts(tmp_path):
    def line(mid, tokens):
        usage = {"input_tokens": tokens, "output_tokens": 10}
        message = {"id": mid, "model": "claude-opus-4-8", "usage": usage}
        at = "2026-12-01T10:00:00Z"
        return json.dumps({"type": "assistant", "timestamp": at, "message": message}) + "\n"

    project = tmp_path / "projects" / "app"
    (project / "s1" / "subagents").mkdir(parents=True)
    (project / "s1.jsonl").write_text(line("m1", 1000))
    # A forked subagent repeats a response of its parent; it counts once, for the parent.
    (project / "s1" / "subagents" / "agent-a1.jsonl").write_text(line("m1", 1000) + line("m2", 9))
    turns, totals = cost.claude_turns("s1", tmp_path)
    assert totals is None
    assert sorted((t["session"], t["context"]) for t in turns) == [("a1", 9), ("s1", 1000)]
