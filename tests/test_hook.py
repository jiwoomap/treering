import io
import itertools
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from treering.cli import main
from treering.hook import clean_prompt, clean_tool_summary, prompt_source, run_hook, summarize
from treering.ringlog import RingLog, generate_root_key, init_key_file

_IDS = itertools.count()


def _pre(command="ls", session="sess-1", tool="Bash"):
    return {
        "session_id": session,
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "tool_input": {"command": command},
        "tool_use_id": f"toolu_{next(_IDS)}",
        "cwd": "/work",
    }


def _post(session="sess-1"):
    return {**_pre(session=session), "hook_event_name": "PostToolUse", "tool_response": "ok"}


def test_pre_and_post_land_in_one_run(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    assert run_hook(_pre(), log_path).stdout is None
    assert run_hook(_post(), log_path).stdout is None
    rings = RingLog(log_path).rings()
    assert [r.action for r in rings] == ["tool:Bash", "result:Bash"]
    assert {r.run_id for r in rings} == {"sess-1"}
    assert rings[0].payload["decision"] == "allow"
    assert rings[0].payload["summary"] == "ls"
    assert "command" not in rings[0].payload and len(rings[0].payload["input_hash"]) == 64
    assert len(rings[1].payload["output_hash"]) == 64


def test_deny_rule_emits_permission_decision_and_is_logged(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    result = run_hook(_pre("rm -rf /"), log_path, deny=[r"rm -rf"])
    out = json.loads(result.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse"
    assert out["permissionDecision"] == "deny"
    assert "rm -rf" in out["permissionDecisionReason"]
    ring = RingLog(log_path).rings()[0]
    assert ring.payload["decision"] == "deny" and "reason" in ring.payload


def test_ask_rule(tmp_path):
    result = run_hook(_pre("git push"), tmp_path / "r.jsonl", deny=[], ask=[r"git push"])
    assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_hook_seals_when_key_file_exists(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    root = generate_root_key()
    init_key_file(log_path, root)
    for i in range(3):
        run_hook(_pre(f"cmd{i}"), log_path)
    assert RingLog(log_path).verify_seals(root) == (True, None)


def test_parallel_hooks_do_not_corrupt_sealed_log(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    root = generate_root_key()
    init_key_file(log_path, root)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: run_hook(_pre(f"cmd{i}"), log_path), range(40)))
    log = RingLog(log_path)
    assert len(log) == 40
    assert log.verify() == (True, None) and log.verify_seals(root) == (True, None)


def test_summarize_prefers_known_keys():
    assert summarize({"file_path": "/a/b.py", "content": "x" * 999}) == "/a/b.py"
    assert summarize({"foo": "bar"}) == '{"foo":"bar"}'
    assert len(summarize({"command": "x" * 999})) == 200


def test_cli_hook_reads_stdin_and_never_blocks_on_error(tmp_path, monkeypatch, capsys):
    log_path = tmp_path / "rings.jsonl"
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(_pre("ls"))))
    assert main(["hook", "--log", str(log_path)]) == 0
    assert capsys.readouterr().out == ""
    assert len(RingLog(log_path)) == 1

    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert main(["hook", "--log", str(log_path)]) == 1
    assert "treering hook:" in capsys.readouterr().err


def test_summarize_preserves_unicode_and_extracts_message():
    assert summarize({"message": "확인했습니다"}) == "확인했습니다"
    assert summarize({"payload": "한글"}) == '{"payload":"한글"}'


def test_clean_tool_summary_decodes_legacy_escaped_json():
    truncated = (
        '{"message":"\\ud655\\uc778\\ud588\\uc2b5\\ub2c8\\ub2e4. '
        "v0.0.18 \\ud0dc\\uadf8\\n\\u2713 \\uc644\\ub8"
    )
    assert clean_tool_summary(truncated) == "확인했습니다. v0.0.18 태그 ✓ 완"
    assert clean_tool_summary("echo '\\ud655'") == "echo '\\ud655'"


def test_clean_prompt_unwraps_claude_code_envelopes(tmp_path):
    wake = (
        '@"/tmp/upload.png" <wake reason="mention">'
        '<project id="p"><thread ts="t">'
        '<message from="human">이전 메시지</message>'
        '<message trigger="true" from="human">배포해줘</message>'
        "</thread></project></wake>"
    )
    assert clean_prompt(wake) == "배포해줘"

    relay = '<relay from="coordinator"><note>Release v0.0.18</note></relay>'
    assert clean_prompt(relay) == "Release v0.0.18"

    task = (
        "<task-notification><task-id>abc</task-id>"
        '<summary>Monitor event: "wait for 0.0.16"</summary>'
        "<event>ovsx=0.0.16 vsm=0.0.15</event></task-notification>"
    )
    assert clean_prompt(task) == "[monitor] ovsx=0.0.16 vsm=0.0.15 · wait for 0.0.16"

    cmd = "<command-name>/commit</command-name><command-args>fix bug</command-args>"
    assert clean_prompt(cmd) == "/commit fix bug"

    log_path = tmp_path / "rings.jsonl"
    run_hook(
        {"session_id": "cc-1", "hook_event_name": "UserPromptSubmit", "prompt": wake},
        log_path,
    )
    assert RingLog(log_path).rings()[0].payload["summary"] == "배포해줘"


def test_prompt_source_says_who_wrote_it():
    human = '<message trigger="true" from="human">ship it</message>'
    for text, source in [
        ("commit and push", "person"),
        (f"<wake>{human}</wake>", "person"),
        (f'<relay from="coordinator"></relay><wake>{human}</wake>', "person"),
        ('<wake><message trigger="true" from="system">start</message></wake>', "notification"),
        ('<relay from="coordinator"><note>ship it</note></relay>', "relay"),
        ("<system-reminder>x</system-reminder>\n<relay><note>ship it</note></relay>", "relay"),
        ("<agent-message>done</agent-message>", "relay"),
        ("<task-notification><summary>done</summary></task-notification>", "notification"),
        ("what does <relay> mean here?", "person"),
    ]:
        assert prompt_source(text) == source, text


def test_deny_and_ask_match_past_the_stored_summary(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    long = "echo " + "x" * 300 + "; terraform destroy"
    assert '"deny"' in run_hook(_pre(long), log_path, deny=["terraform destroy"]).stdout
    assert '"ask"' in run_hook(_pre(long), log_path, ask=["terraform destroy"]).stdout
    assert all(len(r.payload["summary"]) == 200 for r in RingLog(log_path).rings())


def test_recording_goes_on_after_a_line_cut_short(tmp_path, capsys):
    log_path = tmp_path / "rings.jsonl"
    root = generate_root_key()
    init_key_file(log_path, root)
    run_hook(_pre("ls"), log_path)
    whole = log_path.read_bytes()
    with open(log_path, "ab") as f:
        f.write(whole[: len(whole) // 2])
    before = log_path.read_bytes()
    run_hook(_pre("pwd"), log_path)
    run_hook(_pre("date"), log_path)
    assert log_path.read_bytes().startswith(before)  # only appended: the log may be protected
    log = RingLog(log_path)
    assert [r.payload["summary"] for r in log.rings()] == ["ls", "pwd", "date"]
    assert log.torn == 1 and log.verify() == (True, None)
    assert log.verify_seals(root) == (True, None)
    assert main(["verify", str(log_path), "--key", root.hex()]) == 0
    assert "torn     1 line cut short" in capsys.readouterr().out


def test_a_last_line_without_its_newline_is_kept(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    run_hook(_pre("ls"), log_path)
    log_path.write_bytes(log_path.read_bytes().rstrip(b"\n"))
    run_hook(_pre("pwd"), log_path)
    log = RingLog(log_path)
    assert len(log) == 2 and log.torn == 0 and log.verify() == (True, None)


def test_a_hook_stopped_before_it_moved_the_key_on_does_not_stop_the_next(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    root = generate_root_key()
    key = init_key_file(log_path, root)
    run_hook(_pre("ls"), log_path)
    old = key.read_bytes()
    run_hook(_pre("pwd"), log_path)
    key.write_bytes(old)
    run_hook(_pre("date"), log_path)
    log = RingLog(log_path)
    assert len(log) == 3 and log.verify_seals(root) == (True, None)


def test_a_deny_stands_when_the_log_cannot_be_written(tmp_path, monkeypatch, capsys):
    log_path = tmp_path / "rings.jsonl"
    log_path.write_text("not a ring\n")
    argv = ["hook", "--log", str(log_path), "--policy", "default"]
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(_pre("rm -rf ~"))))
    assert main(argv) == 0
    done = capsys.readouterr()
    assert '"deny"' in done.out and "not recorded" in done.err
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(_pre("ls"))))
    assert main(argv) == 1


def test_damage_further_up_is_left_to_verify(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    root = generate_root_key()
    init_key_file(log_path, root)
    for command in ("ls", "pwd", "date"):
        run_hook(_pre(command), log_path)
    lines = log_path.read_bytes().splitlines(keepends=True)
    log_path.write_bytes(lines[0] + lines[2])
    run_hook(_pre("whoami"), log_path)  # still recorded
    assert len(log_path.read_bytes().splitlines()) == 3
    assert main(["verify", str(log_path), "--key", root.hex()]) == 1


def test_a_sealed_log_cut_at_the_end_stops_the_hook(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    init_key_file(log_path, generate_root_key())
    for command in ("ls", "pwd", "date"):
        run_hook(_pre(command), log_path)
    lines = log_path.read_bytes().splitlines(keepends=True)
    for left in (lines[:1], []):
        log_path.write_bytes(b"".join(left))
        with pytest.raises(ValueError, match="out of step"):
            run_hook(_pre("whoami"), log_path)
