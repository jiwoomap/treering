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
    assert (first.module, first.run_id, first.action) == ("cursor", "conv-1", "tool:Read")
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
    assert hooks["stop"] == original["hooks"]["stop"]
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
