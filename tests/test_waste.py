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
    (session,) = summarize(RingLog(_wasteful_log(tmp_path)).rings())
    wasteful, tidy = session["requests"]
    assert wasteful["waste"] == [
        "src/auth.py read 4 times",
        "`pytest -q` run 3 times",
        "3 failed calls in a row",
        "`npm ls --all` returned 180 KB",
    ]
    assert tidy["waste"] == [] and "_calls" not in tidy
    assert ["waste", "src/auth.py read 4 times"] in wasteful["lines"]

    text = render_summary([session])
    assert "   waste    `npm ls --all` returned 180 KB" in text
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

    (result,) = summarize(RingLog(session.log_path).rings())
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
