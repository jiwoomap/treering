import json

from treering import init
from treering.hook import run_hook
from treering.policy import DEFAULT_RULES
from treering.ringlog import RingLog
from treering.timeline import format_ring
from treering.watch import follow, format_call

HOME = "/home/u"
CWD = "/home/u/app"


def cursor_event(tool, tool_input, name="preToolUse"):
    return {
        "hook_event_name": name,
        "conversation_id": "conv-1",
        "cursor_version": "2.0.0",
        "tool_name": tool,
        "tool_input": tool_input,
        "tool_use_id": "t1",
        "cwd": CWD,
    }


def claude_event(tool, tool_input):
    return {
        "session_id": "s",
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "tool_input": tool_input,
        "cwd": CWD,
    }


def test_cursor_events_are_recorded_and_denied_in_cursor_format(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    event = cursor_event("Read", {"file_path": "~/.ssh/id_rsa"})
    out = json.loads(run_hook(event, log_path, rules=DEFAULT_RULES, home=HOME).stdout)
    assert out["permission"] == "deny" and "ssh-key" in out["user_message"]

    ask = cursor_event("Shell", {"command": "git push -f origin main"})
    out = json.loads(run_hook(ask, log_path, rules=DEFAULT_RULES, home=HOME).stdout)
    assert out["permission"] == "deny" and "needs a human" in out["agent_message"]

    post = cursor_event("Shell", {"command": "ls"}, "postToolUse") | {"tool_output": "a b"}
    assert run_hook(post, log_path).stdout is None

    first, _, last = RingLog(log_path).rings()
    assert (first.module, first.run_id, first.action) == ("grok-build", "conv-1", "tool:Read")
    assert last.action == "result:Shell" and last.payload["output_hash"]


def test_cursor_log_only_mode_allows_but_records(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    event = cursor_event("Shell", {"command": "git push -f origin main"})
    assert run_hook(event, log_path, rules=DEFAULT_RULES, observe=True, home=HOME).stdout is None
    assert RingLog(log_path).rings()[0].payload["would"] == "ask"


def test_log_only_mode_still_protects_the_key_and_the_log(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    for tool, tool_input in [
        ("Read", {"file_path": f"{log_path}.key"}),
        ("Write", {"file_path": str(log_path), "content": ""}),
    ]:
        result = run_hook(
            claude_event(tool, tool_input), log_path, rules=DEFAULT_RULES, observe=True, home=HOME
        )
        assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert all(r.payload["decision"] == "deny" for r in RingLog(log_path).rings())


def test_init_installs_and_removes_cursor_hooks(tmp_path):
    home, cwd = tmp_path / "home", tmp_path / "proj"
    home.mkdir()
    cwd.mkdir()
    plan = init.Plan(home=home, cwd=cwd, command=["/opt/bin/treering"], observe=True)
    path = plan.cursor_hooks
    path.parent.mkdir()
    original = {"version": 1, "hooks": {"stop": [{"command": "./notify.sh"}]}}
    path.write_text(json.dumps(original))

    init.run(plan, ["cursor"])
    init.run(plan, ["cursor"])
    hooks = json.loads(path.read_text())["hooks"]
    assert hooks["stop"][0] == original["hooks"]["stop"][0] and len(hooks["stop"]) == 2
    assert len(hooks["preToolUse"]) == 1 and len(hooks["postToolUse"]) == 1
    assert hooks["preToolUse"][0]["command"].endswith("--policy default --observe")

    assert "removed from" in init.run(plan, ["cursor"], remove=True)[0]
    assert json.loads(path.read_text()) == original
    assert (
        init.Plan(home=home, cwd=cwd, scope="project").cursor_hooks
        == cwd / ".cursor" / "hooks.json"
    )


def test_watch_shows_calls_and_marks_flagged_ones(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    for tool, tool_input in [("Bash", {"command": "pytest -q"}), ("Read", {"file_path": ".env"})]:
        event = claude_event(tool, tool_input)
        run_hook(event, log_path, rules=DEFAULT_RULES, observe=True, home=HOME)
        run_hook(event | {"hook_event_name": "PostToolUse"}, log_path)

    plain, flagged = [format_call(r) for r in RingLog(log_path).rings() if format_call(r)]
    assert "pytest -q" in plain and "⚠" not in plain
    assert flagged.rstrip().endswith("⚠ dotenv (would ask)") and "\033[" not in flagged

    seen: list[str] = []
    ticks = iter([True, False])

    def add_one_more_then_stop():
        run_hook(claude_event("Bash", {"command": "git push -f"}), log_path, rules=DEFAULT_RULES)
        return next(ticks)

    follow(log_path, flagged_only=True, out=seen.append, poll=0, keep_going=add_one_more_then_stop)
    assert [line.split("⚠")[1].strip() for line in seen] == [
        "dotenv (would ask)",
        "force-push (ask)",
    ]


def test_timeline_hides_noise_and_shortens_hashes(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    run_hook(claude_event("Read", {"file_path": ".env"}), log_path, rules=DEFAULT_RULES)
    line = format_ring(RingLog(log_path).rings()[0])
    assert "tool_use_id" not in line and "cwd=" not in line
    assert line.index("decision=ask") < line.index("summary=.env") < line.index("input_hash=")
    assert len(line.split("input_hash=")[1].split()[0]) == 12


def test_cursor_subagents_are_linked_to_their_parent_and_drawn_as_a_branch(tmp_path):
    from treering.graph import render_graph

    log_path = tmp_path / "rings.jsonl"
    base = {"conversation_id": "conv-1", "cwd": CWD}
    run_hook(base | {"hook_event_name": "beforeSubmitPrompt", "prompt": "look around"}, log_path)
    start = {
        "hook_event_name": "subagentStart",
        "conversation_id": "child-9",
        "parent_conversation_id": "conv-1",
        "subagent_id": "sub-1",
        "subagent_type": "explore",
        "task": "Explore the\nauthentication flow",
        "cwd": CWD,
    }
    run_hook(start, log_path)
    inside = base | {
        "hook_event_name": "preToolUse",
        "tool_name": "Grep",
        "tool_input": {"pattern": "token"},
        "tool_use_id": "g1",
        "parent_tool_call_id": "task-1",
    }
    run_hook(inside, log_path)
    stop = {
        "hook_event_name": "subagentStop",
        "parent_agent_id": "conv-1",
        "subagent_type": "explore",
    }
    run_hook(stop | {"cwd": CWD, "status": "completed"}, log_path)

    rings = RingLog(log_path).rings()
    assert {r.run_id for r in rings} == {"conv-1"} and {r.module for r in rings} == {"grok-build"}
    started = rings[1]
    assert started.action == "event:SubagentStart"
    assert started.payload["summary"] == "explore: Explore the authentication flow"
    assert rings[2].payload["agent_id"] == "task-1"
    lines = [" ".join(line.split()) for line in render_graph(rings).splitlines()]
    assert lines[2:5] == [
        "│ ├─╮ subagent explore: Explore the authentication flow",
        "│ │ ○ Grep token",
        "│ ├─╯",
    ]


def test_cursor_subagent_calls_under_their_own_conversation_id_join_the_parent(tmp_path):
    from treering.graph import render_graph

    log_path = tmp_path / "rings.jsonl"
    run_hook(
        {"hook_event_name": "beforeSubmitPrompt", "conversation_id": "conv-1", "prompt": "dig"},
        log_path,
    )
    start = {
        "hook_event_name": "subagentStart",
        "conversation_id": "child-9",
        "parent_conversation_id": "conv-1",
        "subagent_id": "sub-1",
        "subagent_type": "explore",
    }
    run_hook(start, log_path)
    inside = {
        "hook_event_name": "preToolUse",
        "conversation_id": "child-9",
        "tool_name": "Read",
        "tool_input": {"file_path": "src/a.py"},
        "tool_use_id": "r1",
        "cwd": CWD,
    }
    run_hook(inside, log_path)
    stop = {
        "hook_event_name": "subagentStop",
        "parent_agent_id": "conv-1",
        "subagent_type": "explore",
    }
    run_hook(stop | {"child_conversation_id": "child-9"}, log_path)

    rings = RingLog(log_path).rings()
    assert {r.run_id for r in rings} == {"conv-1"}
    assert rings[2].payload["agent_id"] == "sub-1" and rings[2].payload["agent_type"] == "explore"
    lines = [" ".join(line.split()) for line in render_graph(rings).splitlines()]
    assert lines[2:5] == ["│ ├─╮ subagent explore", "│ │ ○ Read src/a.py", "│ ├─╯"]


def test_cursor_subagent_tools_without_parent_tool_call_id_and_db_lineage(tmp_path, monkeypatch):
    import sqlite3

    from treering.graph import render_graph
    from treering.summary import summarize

    db = tmp_path / "state.vscdb"
    connection = sqlite3.connect(db)
    connection.execute(
        "create table composerHeaders (composerId text primary key, isSubagent integer, "
        "subagentTypeName text, value text)"
    )
    connection.execute(
        "insert into composerHeaders values (?, 1, ?, ?)",
        (
            "child-9",
            "cursor-guide",
            json.dumps(
                {
                    "name": "Check docs",
                    "subagentInfo": {
                        "parentComposerId": "conv-1",
                        "rootParentConversationId": "conv-1",
                        "subagentTypeName": "cursor-guide",
                    },
                }
            ),
        ),
    )
    connection.commit()
    connection.close()
    monkeypatch.setenv("TREERING_CURSOR_DB", str(db))

    log_path = tmp_path / "rings.jsonl"
    run_hook(
        {"hook_event_name": "beforeSubmitPrompt", "conversation_id": "conv-1", "prompt": "help"},
        log_path,
    )
    child_prompt = run_hook(
        {"hook_event_name": "beforeSubmitPrompt", "conversation_id": "child-9", "prompt": "hidden"},
        log_path,
    )
    assert json.loads(child_prompt.stdout) == {"continue": True}
    run_hook(
        {
            "hook_event_name": "preToolUse",
            "conversation_id": "child-9",
            "parent_conversation_id": "conv-1",
            "tool_name": "WebSearch",
            "tool_input": {"search_term": "cursor hooks"},
            "tool_use_id": "w1",
            "cwd": CWD,
        },
        log_path,
    )
    run_hook(
        {
            "hook_event_name": "preToolUse",
            "conversation_id": "child-9",
            "tool_name": "WebFetch",
            "tool_input": {"url": "https://cursor.com/docs"},
            "tool_use_id": "w2",
            "cwd": CWD,
        },
        log_path,
    )

    rings = RingLog(log_path).rings()
    assert [r.action for r in rings] == ["prompt", "tool:WebSearch", "tool:WebFetch"]
    assert {r.run_id for r in rings} == {"conv-1"}
    assert all(r.payload.get("agent_id") == "child-9" for r in rings[1:])
    assert all(r.payload.get("agent_type") == "cursor-guide: Check docs" for r in rings[1:])
    lines = [
        " ".join(line.split()) for line in render_graph(rings, newest_first=False).splitlines()
    ]
    assert lines[2:] == [
        "│ ├─╮ subagent cursor-guide: Check docs",
        '│ │ ○ WebSearch {"search_term":"cursor hooks"}',
        "│ │ ○ WebFetch https://cursor.com/docs",
        "│ ├─╯",
    ]
    (session,) = summarize(rings, newest_first=False)
    assert session["requests"][0]["subagents"] == 1


def test_grok_build_reads_are_measured_on_the_file(tmp_path):
    """Grok Build hands the hook a short note, not the text it read: measure the file."""
    log_path = tmp_path / "rings.jsonl"
    doc = tmp_path / "CHANGELOG.md"
    doc.write_bytes("".join(f"line {n}\n" for n in range(1, 1001)).encode())
    whole = cursor_event("Read", {"file_path": str(doc)}, "postToolUse") | {"tool_output": "ok"}
    part = cursor_event("Read", {"path": "CHANGELOG.md", "offset": 3, "limit": 2}, "postToolUse")
    part = part | {"tool_output": "ok", "cwd": str(tmp_path)}
    gone = cursor_event("Read", {"file_path": str(tmp_path / "nope")}, "postToolUse")
    gone = gone | {"tool_output": "a short note"}
    for n, event in enumerate((whole, part, gone)):
        run_hook(event | {"tool_use_id": f"t{n}"}, log_path)
    a, b, c = RingLog(log_path).rings()
    assert a.payload["output_bytes"] == doc.stat().st_size and a.payload["output_measured"]
    assert b.payload["output_bytes"] == len("line 3\nline 4\n")
    assert c.payload["output_bytes"] == len("a short note") and "output_measured" not in c.payload


def test_older_grok_build_reads_are_sized_from_the_file_in_skill_fixes(tmp_path):
    from treering.ringlog import Ring
    from treering.skillfix import _bytes

    doc = tmp_path / "big.md"
    doc.write_text("x" * 40_000)
    payload = {"module": "grok-build", "summary": str(doc), "action": "tool:Read"}
    call = Ring(seq=0, prev_hash="", hash="", payload=payload)
    note = Ring(seq=1, prev_hash="", hash="", payload={"output_bytes": 112})
    assert _bytes(call, note) == 40_000
    claude = Ring(seq=0, prev_hash="", hash="", payload={**payload, "module": "claude-code"})
    assert _bytes(claude, note) == 112
