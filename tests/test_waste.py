from treering.hook import run_hook
from treering.report import render_report
from treering.ringlog import RingLog
from treering.summary import render_summary, summarize

CWD = "/home/u/app"


def _event(name, **fields):
    return {"session_id": "s1", "hook_event_name": name, "cwd": CWD, **fields}


class Session:
    def __init__(self, log_path):
        self.log_path = log_path
        self.count = 0

    def ask(self, prompt):
        run_hook(_event("UserPromptSubmit", prompt=prompt), self.log_path)

    def call(self, tool, tool_input, response="ok", error=None):
        self.count += 1
        call = {"tool_name": tool, "tool_input": tool_input, "tool_use_id": f"t{self.count}"}
        run_hook(_event("PreToolUse", **call), self.log_path)
        if error is not None:
            run_hook(_event("PostToolUseFailure", **call, error=error), self.log_path)
        else:
            run_hook(_event("PostToolUse", **call, tool_response=response), self.log_path)


def _wasteful_log(tmp_path):
    session = Session(tmp_path / "rings.jsonl")
    session.ask("fix the login bug")
    for _ in range(4):
        session.call("Read", {"file_path": "src/auth.py"})
    for _ in range(3):
        session.call("Bash", {"command": "pytest -q"}, error="exit code 1")
    session.call("Bash", {"command": "npm ls --all"}, response="x" * 180_000)
    session.ask("rename a variable")
    session.call("Read", {"file_path": "src/auth.py"})
    session.call("Edit", {"file_path": "src/auth.py"})
    return session.log_path


def test_result_rings_record_the_size_of_the_output(tmp_path):
    rings = RingLog(_wasteful_log(tmp_path)).rings()
    sizes = [r.payload.get("output_bytes") for r in rings if r.action == "result:Bash"]
    assert sizes == [None, None, None, 180_000]
    reads = [r.payload["output_bytes"] for r in rings if r.action == "result:Read"]
    assert set(reads) == {2}


def test_waste_is_found_per_request(tmp_path):
    (session,) = summarize(RingLog(_wasteful_log(tmp_path)).rings(), newest_first=False)
    wasteful, tidy = session["requests"]
    assert wasteful["waste"] == [
        "src/auth.py read 4 times",
        "`pytest -q` run 3 times",
        "3 failed calls in a row",
        "`npm ls --all` returned 180 KB",
    ]
    assert tidy["waste"] == [] and "_calls" not in tidy
    assert ["read", "1 file: src/auth.py", "src/auth.py ×4"] in wasteful["lines"]
    assert ["ran", "npm ls --all", "180 KB output"] in wasteful["lines"]
    assert ["ran", "pytest -q ×3 (failed, failed, failed)", "run 3 times"] in wasteful["lines"]
    assert ["waste", "3 failed calls in a row", ""] in wasteful["lines"]
    assert all(line[2] == "" for line in tidy["lines"])

    text = render_summary([session])
    assert "   ran      npm ls --all   ↯ 180 KB output" in text
    assert "   read     1 file: src/auth.py   ↯ src/auth.py ×4" in text
    assert "waste" not in text.split('2. "rename a variable"')[1]


def test_thresholds_for_many_calls_subagents_and_slow_commands(tmp_path):
    session = Session(tmp_path / "rings.jsonl")
    session.ask("big job")
    for index in range(40):
        session.call("Read", {"file_path": f"src/m{index}.py"})
    for _ in range(3):
        run_hook(_event("SubagentStart", agent_type="explore"), session.log_path)
        run_hook(_event("SubagentStop", agent_type="explore"), session.log_path)
    slow = {"tool_name": "Bash", "tool_input": {"command": "make all"}, "tool_use_id": "slow"}
    run_hook(_event("PreToolUse", **slow), session.log_path)
    run_hook(
        _event("PostToolUse", **slow, tool_response="done", duration_ms=95_000), session.log_path
    )

    (result,) = summarize(RingLog(session.log_path).rings(), newest_first=False)
    waste = result["requests"][0]["waste"]
    assert "`make all` took 95 s" in waste
    assert "41 calls for one request" in waste
    assert "3 subagents" in waste


def test_report_lists_the_requests_with_the_most_waste(tmp_path):
    out = render_report(RingLog(_wasteful_log(tmp_path)).rings())
    lines = [" ".join(line.split()) for line in out.splitlines()]
    assert "requests with waste 1" in lines
    assert '"fix the login bug"' in lines
    assert any("src/auth.py read 4 times · `pytest -q` run 3 times" in line for line in lines)


def test_graph_marks_the_calls_that_waste_and_counts_them_on_the_request(tmp_path):
    from treering.graph import graph_data, render_graph

    rings = RingLog(_wasteful_log(tmp_path)).rings()
    (session,) = graph_data(rings, newest_first=False)
    nodes = session["nodes"]
    assert nodes[0]["kind"] == "request" and len(nodes[0]["waste"]) == 4
    reads = [n for n in nodes if n.get("tool") == "Read"][:4]
    assert [n["waste"] for n in reads] == [[], [], ["same call ×3"], ["same call ×4"]]
    tests = [n for n in nodes if n.get("text") == "pytest -q"]
    assert tests[-1]["waste"] == ["same call ×3", "3 failures in a row"]
    big = next(n for n in nodes if n.get("text") == "npm ls --all")
    assert big["waste"] == ["180 KB output"] and big["output_bytes"] == 180_000

    lines = [
        " ".join(line.split()) for line in render_graph(rings, newest_first=False).splitlines()
    ]
    assert any(line.startswith("● ") and line.endswith("↯ 4 waste") for line in lines)
    assert "│ ○ Bash npm ls --all ↯ 180 KB output" in lines


def test_newest_comes_first_by_default(tmp_path):
    from treering.graph import graph_data

    rings = RingLog(_wasteful_log(tmp_path)).rings()
    (session,) = summarize(rings)
    assert [r["prompt"] for r in session["requests"]] == ["rename a variable", "fix the login bug"]
    assert [r["number"] for r in session["requests"]] == [2, 1]
    text = render_summary([session])
    assert text.index('2. "rename a variable"') < text.index('1. "fix the login bug"')

    (graph,) = graph_data(rings)
    kinds = [(n["kind"], n.get("text", "")) for n in graph["nodes"]]
    assert kinds[0] == ("request", "rename a variable")
    assert [text for kind, text in kinds[1:3]] == ["src/auth.py", "src/auth.py"]
    assert graph["nodes"][1]["tool"] == "Edit" and graph["nodes"][2]["tool"] == "Read"
    assert kinds[3] == ("request", "fix the login bug") and kinds[4][1] == "npm ls --all"


def test_a_subagent_branch_keeps_its_label_on_top_when_newest_first(tmp_path):
    from treering.graph import render_graph

    session = Session(tmp_path / "rings.jsonl")
    session.ask("look around")
    sub = {"agent_id": "a1", "agent_type": "explore"}
    run_hook(_event("SubagentStart", **sub), session.log_path)
    for use_id, pattern in (("g1", "first"), ("g2", "second")):
        call = {"tool_name": "Grep", "tool_input": {"pattern": pattern}, "tool_use_id": use_id}
        run_hook(_event("PreToolUse", **call, **sub), session.log_path)
    run_hook(_event("SubagentStop", **sub), session.log_path)
    lines = [
        " ".join(line.split())
        for line in render_graph(RingLog(session.log_path).rings()).splitlines()
    ]
    assert lines[2:6] == [
        "│ ├─╮ subagent explore",
        "│ │ ○ Grep second",
        "│ │ ○ Grep first",
        "│ ├─╯",
    ]
