"""Codex. The hook events and rollout lines are the shapes Codex 0.180.0 wrote."""

import json
import shlex

import pytest

from treering import init
from treering.codex import codex_responses, exit_code, rollouts
from treering.context import snapshot_context
from treering.cost import codex_turns
from treering.graph import graph_data
from treering.hook import SUMMARY_LIMIT, run_hook, summarize_patch
from treering.policy import DEFAULT_RULES, evaluate
from treering.ringlog import RingLog
from treering.summary import patched_files, summarize

RUN, KID = "01a2-main", "01a2-kid"
PATCH = "*** Begin Patch\n*** Update File: a.py\n@@\n-x\n+y\n*** Add File: b.py\n+z\n*** End Patch"


def event(name, **extra):
    return {
        "session_id": RUN,
        "turn_id": "t1",
        "transcript_path": None,
        "cwd": "/work",
        "hook_event_name": name,
        "model": "gpt-6.2-sol",
        "permission_mode": "default",
        **extra,
    }


def tool(name, command, tool_name="Bash", use="call_1", **extra):
    call = {"tool_name": tool_name, "tool_input": {"command": command}, "tool_use_id": use}
    return event(name, **call, **extra)


def line(kind, payload, ts="2026-12-25T12:00:01.000Z"):
    return json.dumps({"timestamp": ts, "type": kind, "payload": payload})


def usage(sent, cached, out):
    return {"input_tokens": sent, "cached_input_tokens": cached, "output_tokens": out}


def record(thread, tokens, ts):
    body = {"thread_id": thread, "session_id": RUN, "model": "gpt-6.2-sol", "usage": tokens}
    return line("token_usage_record", body, ts)


def token_count(total, last):
    info = {"total_token_usage": total, "last_token_usage": last}
    return line("event_msg", {"type": "token_count", "info": info})


def rollout(base, thread, *lines, session=RUN):
    folder = base / "sessions" / "2026" / "12" / "25"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"rollout-2026-12-25T12-00-00-{thread}.jsonl"
    meta = line("session_meta", {"id": thread, "session_id": session})
    path.write_text("\n".join([meta, *lines]) + "\n", encoding="utf-8")
    return path


def ended(use, code):
    item = {"type": "CommandExecution", "id": use, "exit_code": code}
    return line("event_msg", {"type": "item_completed", "item": item})


def last(log):
    return RingLog(log).rings()[-1].payload


@pytest.mark.parametrize("decision", ["ask", "deny"])
def test_ask_denies_because_codex_runs_the_call_on_ask(tmp_path, decision):
    log = tmp_path / "rings.jsonl"
    result = run_hook(tool("PreToolUse", "git push"), log, module="codex", **{decision: ["push"]})
    out = json.loads(result.stdout)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    assert ("needs a human" in out["permissionDecisionReason"]) == (decision == "ask")
    assert last(log)["decision"] == decision
    assert last(log)["module"] == "codex"


@pytest.mark.parametrize(("code", "ok"), [(0, True), (3, False)])
def test_command_result_comes_from_the_transcript(tmp_path, code, ok):
    path = rollout(tmp_path / "codex", RUN, ended("call_0", 1 - ok), ended("call_1", code))
    log = tmp_path / "rings.jsonl"
    done = tool("PostToolUse", "make", tool_response="out") | {"transcript_path": str(path)}
    run_hook(done, log, module="codex")
    assert last(log)["ok"] is ok


@pytest.mark.parametrize("sign", [{"turn_id": "t1"}, {"transcript_path": "/s/rollout-1.jsonl"}])
def test_codex_running_a_claude_code_hook_is_still_codex(tmp_path, sign):
    log = tmp_path / "rings.jsonl"
    call = {k: v for k, v in tool("PreToolUse", "git push").items() if k != "turn_id"} | sign
    result = run_hook(call, log, ask=["push"])
    out = json.loads(result.stdout)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    run_hook(call, log, module="codex")  # both hooks attached: recorded once
    assert [r.payload["module"] for r in RingLog(log).rings()] == ["codex"]


def test_session_logged_as_claude_code_before_is_shown_as_codex(tmp_path):
    log = tmp_path / "rings.jsonl"
    for module in ("claude-code", "codex"):
        RingLog(log).append(action="prompt", run_id=RUN, module=module, summary="hi")
    rings = RingLog(log).rings()
    assert summarize(rings, days=0)[0]["agent"] == "codex"
    assert graph_data(rings, days=0)[0]["agent"] == "codex"


def test_app_generated_prompt_is_not_the_persons(tmp_path):
    log = tmp_path / "rings.jsonl"
    text = "This is an app-generated request for a suggested next user message."
    run_hook(event("UserPromptSubmit", prompt=text), log, module="codex")
    assert last(log)["prompt_from"] == "notification"


def test_unknown_result_stays_unknown(tmp_path):
    log = tmp_path / "rings.jsonl"
    run_hook(tool("PostToolUse", "make", tool_response=""), log, module="codex")
    assert "ok" not in last(log)
    broken = tmp_path / "broken.jsonl"
    broken.write_text('{"call_1": \n["call_1"]\n{"payload": {"item": "call_1"}}\n')
    assert exit_code(str(broken), "call_1") is None
    assert exit_code(str(tmp_path / "missing"), "call_1") is None


def test_patch_ring_names_its_files(tmp_path):
    log = tmp_path / "rings.jsonl"
    response = "Exit code: 0\nWall time: 0 seconds\nOutput:\nSuccess."
    run_hook(tool("PreToolUse", PATCH, "apply_patch"), log, module="codex")
    run_hook(tool("PostToolUse", PATCH, "apply_patch", tool_response=response), log, module="codex")
    assert last(log)["ok"] is True
    assert last(log)["summary"] == "a.py, b.py"
    session = summarize(RingLog(log).rings(), days=0)[0]
    assert session["requests"][0]["edited"] == ["a.py", "b.py"]
    assert {(f["path"], f["edits"]) for f in session["files"]} == {("a.py", 1), ("b.py", 1)}


def test_long_patch_summary_keeps_whole_paths():
    paths = [f"src/package/module_{i}.py" for i in range(20)]
    text = summarize_patch(paths)
    shown = patched_files(text)
    assert len(text) <= SUMMARY_LIMIT
    assert shown == paths[: len(shown)]
    assert text.endswith(f", +{20 - len(shown)} more")
    assert patched_files('{"patchText":"*** Begin Patch') == []


@pytest.mark.parametrize(
    ("tool_name", "command", "rule"),
    [
        ("apply_patch", "*** Begin Patch\n*** Add File: .env\n+A=1\n*** End Patch", "dotenv"),
        ("Bash", "cat ~/.codex/auth.json", "credentials"),
        ("Bash", "rm ~/.codex/hooks.json", "agent-config"),
        ("apply_patch", "*** Update File: /home/me/.codex/config.toml", "agent-config"),
    ],
)
def test_rules_see_codex_calls(tool_name, command, rule):
    verdict = evaluate(
        tool_name, {"command": command}, cwd="/work", home="/home/me", rules=DEFAULT_RULES
    )
    assert verdict and verdict.rule == rule


def test_turns_cover_subagents_and_do_not_charge_cached_tokens_twice(tmp_path):
    ts = "2026-12-25T12:00:0{}.000Z"
    context = line("turn_context", {"model": "gpt-6.2-sol", "effort": "medium"})
    rollout(tmp_path, RUN, context, record(RUN, usage(1000, 400, 50), ts.format(1)))
    rollout(
        tmp_path,
        KID,
        record(RUN, usage(9000, 0, 0), ts.format(1)),  # inherited from the parent by a fork
        record(KID, usage(2000, 0, 10), ts.format(2)),
    )
    rollout(tmp_path, "other", record("other", usage(5, 0, 5), ts.format(3)), session="other")
    assert [thread for _, thread in rollouts(RUN, tmp_path)] == [KID, RUN]
    turns = codex_turns(RUN, tmp_path)
    assert [(t["session"], t["context"]) for t in turns] == [(RUN, 1000), (KID, 2000)]
    assert turns[0]["effort"] == "medium"
    assert turns[0]["usd"] == pytest.approx((600 * 3 + 400 * 0.3 + 50 * 15) / 1e6)


def test_small_codex_costs_are_shown(tmp_path, monkeypatch):
    monkeypatch.setenv("TREERING_CODEX_DIR", str(tmp_path / "codex"))
    log = tmp_path / "rings.jsonl"
    run_hook(event("UserPromptSubmit", prompt="hi"), log, module="codex")
    later = "2099-01-01T00:00:00.000Z"
    rollout(tmp_path / "codex", RUN, record(RUN, usage(10_000, 0, 0), later))
    session = summarize(RingLog(log).rings(), days=0)[0]
    assert session["requests"][0]["cost_text"] == "~$0.03"
    assert session["cost_text"] == "~$0.03"


def test_older_rollouts_are_counted_from_token_count_once(tmp_path):
    first, second = usage(100, 0, 5), usage(300, 100, 10)
    rollout(
        tmp_path,
        RUN,
        line("turn_context", {"model": "gpt-6.2-sol"}),
        token_count(first, first),
        token_count(first, first),
        token_count(second, usage(200, 100, 5)),
        token_count({"total_tokens": 9}, usage(0, 0, 0)),
    )
    responses = codex_responses(RUN, tmp_path)
    assert [r["usage"]["input"] for r in responses] == [100, 200]
    assert {r["model"] for r in responses} == {"gpt-6.2-sol"}


def test_subagent_calls_stay_in_the_parent_session(tmp_path):
    log = tmp_path / "rings.jsonl"
    kid = {"agent_id": KID, "agent_type": "default"}
    run_hook(event("SubagentStart", **kid), log, module="codex")
    run_hook(tool("PreToolUse", "ls", **kid), log, module="codex")
    rings = RingLog(log).rings()
    assert {r.run_id for r in rings} == {RUN}
    assert {r.payload["agent_id"] for r in rings} == {KID}


def test_context_reads_what_only_codex_loads(tmp_path):
    base = tmp_path / ".codex"
    (base / "skills" / "ship").mkdir(parents=True)
    (base / "skills" / "ship" / "SKILL.md").write_text("ship it")
    (base / "AGENTS.md").write_text("be brief")
    (base / "config.toml").write_text('[mcp_servers.docs]\ncommand = "docs"\n')
    names = {i["name"] for i in snapshot_context(None, str(tmp_path), "codex")["items"]}
    assert names == {"~/.codex/AGENTS.md", "ship", "mcp (1)"}
    assert snapshot_context(None, str(tmp_path), "claude-code")["items"] == []


def make_plan(tmp_path, **extra):
    home, cwd = tmp_path / "home", tmp_path / "proj"
    home.mkdir()
    cwd.mkdir()
    return init.Plan(home=home, cwd=cwd, command=["/opt/bin/treering"], **extra)


def test_init_adds_and_removes_only_our_hooks(tmp_path):
    plan = make_plan(tmp_path)
    path = plan.codex_hooks
    assert path == tmp_path / "home" / ".codex" / "hooks.json"
    path.parent.mkdir()
    mine = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}]}}
    path.write_text(json.dumps(mine))

    lines = init.run(plan, ["codex"])
    init.run(plan, ["codex"])
    hooks = json.loads(path.read_text())["hooks"]
    assert set(hooks) == set(init.CODEX_HOOK_EVENTS)
    assert len(hooks["Stop"]) == 2 and len(hooks["PreToolUse"]) == 1
    handler = hooks["PreToolUse"][0]["hooks"][0]
    assert shlex.split(handler["command"])[-4:] == ["--policy", "default", "--module", "codex"]
    assert any("/hooks" in text for text in lines)

    init.run(plan, ["codex"], remove=True)
    assert json.loads(path.read_text()) == mine


def test_init_follows_codex_home_and_project_scope(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "moved"))
    plan = make_plan(tmp_path)
    assert plan.codex_hooks == tmp_path / "moved" / "hooks.json"
    plan.scope = "project"
    assert plan.codex_hooks == tmp_path / "proj" / ".codex" / "hooks.json"


def test_detects_codex(tmp_path, monkeypatch):
    monkeypatch.setattr(init.shutil, "which", lambda name: None)
    monkeypatch.setattr(init, "find_cursor_cli", lambda: None)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert init.detect_agents(tmp_path) == []
    (tmp_path / ".codex").mkdir()
    assert init.detect_agents(tmp_path) == ["codex"]


PRICED = {
    "cost": {
        "input": 8,
        "output": 40,
        "cache_read": 0.4,
        "cache_write": 10,
        "tiers": [
            {
                "input": 16,
                "output": 60,
                "cache_read": 0.8,
                "cache_write": 20,
                "tier": {"type": "context", "size": 272_000},
            }
        ],
    },
    "experimental": {"modes": {"fast": {"cost": {"input": 20, "output": 100}}}},
}


@pytest.fixture
def prices(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    table = tmp_path / "cache" / "opencode" / "models.json"
    table.parent.mkdir(parents=True)
    reseller = {"models": {"gpt-6.2-sol": {"cost": {"input": 99, "output": 99}}}}
    openai = {"models": {"gpt-6.2-sol": PRICED}}
    table.write_text(json.dumps({"openai": openai, "a": reseller, "b": reseller}))


def spent(base, tokens, tier="default", plan="ent26"):
    settings = {"type": "thread_settings_applied", "thread_settings": {"service_tier": tier}}
    limits = {"type": "token_count", "info": None, "rate_limits": {"plan_type": plan}}
    row = record(RUN, tokens, "2026-12-25T12:00:01.000Z")
    context = line("turn_context", {"model": "gpt-6.2-sol"})
    rollout(base, RUN, context, line("event_msg", settings), row, line("event_msg", limits))
    return codex_turns(RUN, base)[0]["usd"] * 1e6


def test_codex_is_priced_at_openais_own_rate(tmp_path, prices):
    assert spent(tmp_path, usage(1000, 400, 50)) == pytest.approx(600 * 8 + 400 * 0.4 + 50 * 40)


def test_long_input_costs_more_for_the_whole_response(tmp_path, prices):
    at_limit = spent(tmp_path, usage(272_000, 0, 10))
    assert at_limit == pytest.approx(272_000 * 8 + 10 * 40)
    over = spent(tmp_path, usage(272_001, 1, 10))
    assert over == pytest.approx(272_000 * 16 + 0.8 + 10 * 60)


@pytest.mark.parametrize(("tier", "times"), [("priority", 2.5), ("ultrafast", 6), ("flex", 1)])
def test_faster_modes_multiply_the_price(tmp_path, prices, tier, times):
    normal = spent(tmp_path, usage(1000, 400, 50))
    assert spent(tmp_path, usage(1000, 400, 50), tier) == pytest.approx(normal * times)


def test_only_an_api_key_pays_for_cache_writes(tmp_path, prices):
    tokens = usage(1000, 400, 50) | {"cache_write_input_tokens": 500}
    api = spent(tmp_path, tokens, plan=None)
    assert api == pytest.approx(100 * 8 + 500 * 10 + 400 * 0.4 + 50 * 40)
    assert spent(tmp_path, tokens) == pytest.approx(600 * 8 + 400 * 0.4 + 50 * 40)
