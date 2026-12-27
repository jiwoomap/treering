import os
import re
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from treering import cli, polls
from treering.hook import run_hook
from treering.ringlog import RingLog
from treering.suggest import accept, render_suggestions, suggest

CWD = "/home/u/app"


def _event(name, session, **fields):
    return {"session_id": session, "hook_event_name": name, "cwd": CWD, **fields}


def _call(log_path, session, use_id, tool, tool_input, response="ok", fail=False):
    call = {"tool_name": tool, "tool_input": tool_input, "tool_use_id": use_id}
    run_hook(_event("PreToolUse", session, **call), log_path)
    if fail:
        run_hook(_event("PostToolUseFailure", session, **call, error="exit 1"), log_path)
    else:
        run_hook(_event("PostToolUse", session, **call, tool_response=response), log_path)


def _wait_for_ci(log_path, session, pr="12", looks=4):
    run_hook(_event("UserPromptSubmit", session, prompt="push and wait for CI"), log_path)
    _call(log_path, session, f"{session}-push", "Bash", {"command": "git push"})
    for i in range(looks):
        done = i == looks - 1
        out = "build pass 1m" if done else "build pending 0s"
        command = f"sleep 30 && gh pr checks {pr}" if i else f"gh pr checks {pr}"
        _call(log_path, session, f"{session}-{i}", "Bash", {"command": command}, response=out)


def _fake_turns(log_path, usd=0.12):
    """One model turn right where each tool call was made, as a transcript would have."""
    turns = {}
    for ring in RingLog(log_path).rings():
        if ring.action.startswith("tool:"):
            ms = datetime.fromisoformat(ring.ts).timestamp() * 1000
            turns.setdefault(ring.run_id, []).append({"ms": ms, "usd": usd, "session": ring.run_id})
    return lambda run, agent: turns.get(run, [])


def test_command_for_a_look_strips_sleeps_and_skips_noise():
    assert polls.poll_command("bash", "sleep 20 && gh pr checks 3") == "gh pr checks 3"
    assert polls.poll_command("bash", "sleep 5; sleep 5; curl -s x") == "curl -s x"
    assert polls.poll_command("bash", "sleep 30") == ""
    assert polls.poll_command("bash", "ls -la") == ""
    assert polls.poll_command("read", "/tmp/out.log") == "tail -n 40 /tmp/out.log"
    assert polls.poll_command("edit", "a.py") == ""
    assert polls.group_key("gh pr checks 12") == "gh pr checks <n>"


def test_ci_polls_in_two_sessions_become_a_wait_skill(tmp_path, monkeypatch):
    log_path = tmp_path / "rings.jsonl"
    _wait_for_ci(log_path, "s1", pr="12", looks=4)
    _wait_for_ci(log_path, "s2", pr="15", looks=3)
    monkeypatch.setattr(polls, "_turn_costs", _fake_turns(log_path))

    data = suggest(RingLog(log_path).rings(), days=0, skill_dirs=[])
    (poll,) = [s for s in data["suggestions"] if s["kind"] == "poll"]
    assert poll["key"] == "gh pr checks <n>"
    assert poll["name"] == "wait-gh-pr-checks"
    assert poll["example"] == "gh pr checks 12"
    assert poll["flags"].startswith("--while ")
    ev = poll["evidence"]
    assert (ev["streaks"], ev["runs"], ev["extra"], ev["sessions"]) == (2, 7, 5, 2)
    assert ev["exact"] and round(ev["usd"], 2) == 0.60  # one turn per extra look
    assert Path(poll["target"]) == Path(CWD) / ".claude/skills/wait-gh-pr-checks/SKILL.md"
    assert "bash .claude/skills/wait-gh-pr-checks/poll.sh --while" in poll["draft"]
    assert "~$0.60" in poll["title"]
    text = render_suggestions(data)
    assert "wait in a script: `gh pr checks <n>`" in text and "5 extra turns" in text


def test_edits_between_runs_are_reruns_not_polls(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    for i in range(4):
        _call(log_path, "s1", f"c{i}", "Bash", {"command": "make build"}, fail=i < 3)
        _call(log_path, "s1", f"e{i}", "Edit", {"file_path": "src/a.py"})
    assert polls.find_streaks(RingLog(log_path).rings()) == []


def test_a_file_that_never_changed_is_a_reread_not_a_poll(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    for i in range(5):
        _call(log_path, "s1", f"r{i}", "Read", {"file_path": "/home/u/app/README.md"})
    assert polls.find_streaks(RingLog(log_path).rings()) == []


def test_a_growing_log_read_again_is_a_poll(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    for i in range(5):
        _call(log_path, "s1", f"r{i}", "Read", {"file_path": "/tmp/train.log"}, "x" * (i + 1))
    (streak,) = polls.find_streaks(RingLog(log_path).rings())
    assert streak["command"] == "tail -n 40 /tmp/train.log" and len(streak["runs"]) == 5
    found = polls.poll_suggestions(RingLog(log_path).rings())
    assert found[0]["name"] == "wait-train" and found[0]["flags"] == "--until-change"


def test_one_wait_with_few_looks_is_not_enough(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    _wait_for_ci(log_path, "s1", looks=3)
    assert polls.poll_suggestions(RingLog(log_path).rings()) == []


def test_tests_run_again_are_left_to_the_check_hook(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    for i in range(6):
        _call(log_path, "s1", f"t{i}", "Bash", {"command": "sleep 5 && uv run pytest -q"})
    assert polls.find_streaks(RingLog(log_path).rings()) == []


def test_failures_that_turn_ok_wait_until_ok(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    for i in range(6):
        cmd = {"command": "curl -sf localhost:3000/health"}
        _call(log_path, "s1", f"h{i}", "Bash", cmd, fail=i < 5)
    (s,) = polls.poll_suggestions(RingLog(log_path).rings())
    assert s["flags"] == "--until-ok" and s["name"] == "wait-curl"


def test_accept_writes_skill_and_script_and_not_twice(tmp_path, monkeypatch):
    log_path = tmp_path / "rings.jsonl"
    _wait_for_ci(log_path, "s1", looks=5)
    (s,) = polls.poll_suggestions(RingLog(log_path).rings())
    path = accept(s, to=str(tmp_path / "skills"))
    script = path.parent / "poll.sh"
    assert path.read_text().startswith("---\nname: wait-gh-pr-checks\n")
    assert os.access(script, os.X_OK)
    try:
        accept(s, to=str(tmp_path / "skills"))
    except FileExistsError:
        pass
    else:
        raise AssertionError("accepted twice")


@pytest.mark.skipif(os.name == "nt", reason="poll.sh is bash")
def test_poll_script_waits_and_prints_only_the_end(tmp_path):
    script = tmp_path / "poll.sh"
    script.write_text(polls.poll_script())
    flag = tmp_path / "count"
    step = f'n=$(cat {flag} 2>/dev/null || echo 0); n=$((n+1)); echo $n > {flag}; echo "run $n"'

    done = subprocess.run(
        ["bash", str(script), "--every", "0", "--until", "run 3", "--", "bash", "-c", step],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0
    # The seconds are wall time, so a slow machine or a clock tick makes them more than 0.
    result, end = done.stdout.splitlines()
    assert result == "run 3"
    assert re.fullmatch(r"\[poll\.sh\] done after 3 runs, \d+s; exit 0", end)

    flag.unlink()
    ok = f"{step}; [ $n -ge 2 ]"
    done = subprocess.run(
        ["bash", str(script), "--every", "0", "--until-ok", "--", "bash", "-c", ok],
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0 and "done after 2 runs" in done.stdout

    stuck = subprocess.run(
        ["bash", str(script), "--every", "1", "--timeout", "1", "--", "echo", "same"],
        capture_output=True,
        text=True,
    )
    assert stuck.returncode == 124 and "gave up" in stuck.stdout


def test_cli_shows_both_files(tmp_path, capsys):
    log_path = tmp_path / "rings.jsonl"
    _wait_for_ci(log_path, "s1", looks=5)
    (s,) = polls.poll_suggestions(RingLog(log_path).rings())
    assert cli.main(["suggest", str(log_path), "--days", "0", "--show", s["id"]]) == 0
    out = capsys.readouterr().out
    assert "SKILL.md" in out and "#!/usr/bin/env bash" in out


def _status_request(log_path, session, n, prompt="check the status again"):
    run_hook(_event("UserPromptSubmit", session, prompt=prompt), log_path)
    _call(log_path, session, f"{session}-k{n}", "Bash", {"command": "kubectl get pods -n live"})
    sqs = {"command": "aws sqs get-queue-attributes --queue-url q1"}
    _call(log_path, session, f"{session}-q{n}", "Bash", sqs)


def test_a_check_asked_for_again_becomes_a_saved_script(tmp_path, capsys):
    log_path = tmp_path / "rings.jsonl"
    for n in range(3):
        _status_request(log_path, "s1", n)
    # A request that edits is work, not a check: it does not count.
    run_hook(_event("UserPromptSubmit", "s1", prompt="fix the config"), log_path)
    _call(log_path, "s1", "e1", "Edit", {"file_path": "/home/u/app/k8s.yaml"})
    _call(log_path, "s1", "k9", "Bash", {"command": "kubectl get pods -n live"})

    found = polls.recheck_suggestions(RingLog(log_path).rings())
    (s,) = found
    assert s["kind"] == "poll" and s["mode"] == "recheck"
    assert s["name"] == "check-kubectl-aws"
    assert s["evidence"]["requests"] == 3 and s["evidence"]["extra"] == 2
    assert s["calls"] == ["kubectl get pods -n live", "aws sqs get-queue-attributes --queue-url q1"]
    assert not s["stub"]
    assert "kubectl get pods -n live\naws sqs get-queue-attributes" in s["script"]
    assert '"check the status again"' in s["draft"]
    path = accept(s, to=str(tmp_path / "skills"))
    assert os.access(path.parent / "check.sh", os.X_OK)
    capsys.readouterr()
    assert (
        cli.main(["suggest", str(log_path), "--accept", s["id"], "--to", str(tmp_path / "b")]) == 0
    )
    out = capsys.readouterr().out
    assert "check.sh" in out and "poll.sh" not in out


def test_checks_in_two_requests_are_not_enough(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    for n in range(2):
        _status_request(log_path, "s1", n)
    assert polls.recheck_suggestions(RingLog(log_path).rings()) == []


def test_long_commands_cut_by_the_hook_are_told_apart_by_hash(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    long = "kubectl get application -n argocd " + "x" * 200
    for n in range(3):
        run_hook(_event("UserPromptSubmit", "s1", prompt="again"), log_path)
        # Same start, different ends: three different commands, not one check run three times.
        _call(log_path, "s1", f"c{n}", "Bash", {"command": f"{long} {n}"})
    assert polls.find_rechecks(RingLog(log_path).rings()) == []
    for n in range(3):
        run_hook(_event("UserPromptSubmit", "s2", prompt="again"), log_path)
        _call(log_path, "s2", f"d{n}", "Bash", {"command": f"{long} same"})
    (s,) = polls.recheck_suggestions(RingLog(log_path).rings())
    assert s["stub"] and "TODO" in s["script"] and s["calls"][0].endswith("…")


def test_sidebar_card_for_waits_and_checks(tmp_path):
    import json
    import shutil

    if shutil.which("node") is None:
        pytest.skip("needs node")
    log_path = tmp_path / "rings.jsonl"
    _wait_for_ci(log_path, "s1", looks=5)
    for n in range(3):
        _status_request(log_path, "s2", n)
    data = suggest(RingLog(log_path).rings(), days=0, skill_dirs=[])
    assert {s.get("mode") for s in data["suggestions"]} == {"wait", "recheck"}
    (tmp_path / "data.json").write_text(json.dumps(data))
    ext = Path(__file__).resolve().parents[1] / "integrations" / "vscode" / "suggestions.js"
    js = (
        f"const S = require({json.dumps(str(ext))});"
        f"const d = require({json.dumps(str(tmp_path / 'data.json'))});"
        "console.log(S.suggestionsHtml(d, '', new Set()));"
        "console.log(S.proposedText(d.suggestions[0]).includes('#!/usr/bin/env bash'));"
    )
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout
    assert 'class="kind wait"' in out and 'class="kind check"' in out
    assert out.count(">Add skill<") == 2 and "gh pr checks &#60;n&#62;" in out
    assert out.rstrip().endswith("true")
