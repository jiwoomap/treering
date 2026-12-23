import json
import subprocess
from pathlib import Path

from treering import cli
from treering.hook import run_hook
from treering.instructions import find_repeats, intents, steps_in, units, with_rule
from treering.ringlog import Ring, RingLog
from treering.suggest import accept, render_suggestions, suggest

CWD = "/home/u/app"


def _prompt(log_path, session, prompt, cwd=CWD):
    event = {"session_id": session, "hook_event_name": "UserPromptSubmit", "cwd": cwd}
    run_hook({**event, "prompt": prompt}, log_path)


def _rings(log_path):
    return RingLog(log_path).rings()


def test_units_split_sentences_and_keep_lists_whole():
    assert [u["text"] for u in units("한국어로 답해줘. 이 버그 고쳐줘")] == [
        "한국어로 답해줘",
        "이 버그 고쳐줘",
    ]
    listed = units("1. run tests\n2. bump version\n3. tag it")
    assert units("ship it") == []
    assert [u["text"] for u in units("한국어로 답해줘 문서 업데이트해줘")] == [
        "한국어로 답해줘",
        "문서 업데이트해줘",
    ]
    assert units("release: 1. run tests 2. bump version")[-1]["steps"] == [
        "run tests",
        "bump version",
    ]
    assert listed == [{"text": "run tests; bump version; tag it",
                       "steps": ["run tests", "bump version", "tag it"]}]  # fmt: skip


def test_replies_and_slash_commands_are_no_instruction():
    for prompt in ["continue", "응 좋아", "ok thanks", "/release now please", "ship it now"]:
        assert units(prompt) == []


def test_steps_follow_before_and_then():
    assert steps_in("PR 올리기 전에 lint 돌리고 CHANGELOG 고쳐") == [
        "lint 돌리고",
        "CHANGELOG 고쳐",
        "PR 올리기",
    ]
    assert steps_in("Before opening a PR, run ruff and update the CHANGELOG") == [
        "run ruff",
        "update the CHANGELOG",
        "opening a PR",
    ]
    assert steps_in("run the tests, then push") == ["run the tests", "push"]
    assert steps_in("pnpm 써, npm 말고") == ["pnpm 써, npm 말고"]


def test_a_cut_prompt_drops_its_last_sentence():
    prompt = "Answer in Korean. Use pnpm here. " + "x" * 190 + " and then the rest"
    assert [u["text"] for u in units(prompt[:200])] == ["Answer in Korean", "Use pnpm here"]


def test_same_instruction_in_three_sessions_becomes_a_rule(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    log = tmp_path / "rings.jsonl"
    cwd = str(tmp_path / "app")
    _prompt(log, "s1", "한국어로 답해줘. 로그인 버그 고쳐줘", cwd)
    _prompt(log, "s2", "한국어로 대답해줘. 테스트 추가해줘", cwd)
    _prompt(log, "s2", "한국어로 답해줘. 린트도 고쳐줘", cwd)  # twice in one session: once
    _prompt(log, "s3", "한국어로 답해줘\n문서 업데이트해줘", cwd)
    _prompt(log, "s4", "한국어로 답해줘", cwd)  # the whole request: no instruction
    _prompt(log, "s4", "ok thanks", cwd)

    data = suggest(_rings(log), limit=5)
    rules = [s for s in data["suggestions"] if s["kind"] == "rule"]
    assert len(rules) == 1
    rule = rules[0]
    assert rule["evidence"]["session_count"] == 3
    assert rule["evidence"]["at_start"] == 3
    assert rule["text"] == "한국어로 답해줘"
    assert rule["target"].startswith(f"{Path(cwd).as_posix()}/.claude/rules/")
    assert "+## Standing instructions" in rule["rule_diff"]
    assert "+- 한국어로 답해줘" in rule["rule_diff"]
    assert rule["title"].startswith('Make it a rule: you wrote "한국어로 답해줘"')
    text = render_suggestions(data)
    assert f"[{rule['id']}] rule  3 sessions, 3 in the first request" in text

    path = accept(rule)
    written = path.read_text(encoding="utf-8")
    assert "- 한국어로 답해줘" in written and rule["id"] in written
    # Kept: not suggested again.
    again = suggest(_rings(log), limit=5)
    assert not [s for s in again["suggestions"] if s["kind"] == "rule"]
    assert again["instructions_kept"] == 1


def test_a_rule_already_in_claude_md_is_not_suggested(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    log = tmp_path / "rings.jsonl"
    app = tmp_path / "app"
    app.mkdir()
    (app / "CLAUDE.md").write_text("# App\n\n- Use pnpm, not npm\n", encoding="utf-8")
    for s, task in zip(
        "abc", ["Fix the login page", "Add a dark theme", "Speed up search"], strict=True
    ):
        _prompt(log, s, f"Use pnpm, not npm. {task}", str(app))
    data = suggest(_rings(log), limit=5)
    assert not [s for s in data["suggestions"] if s["kind"] == "rule"]
    assert data["instructions_kept"] == 1


def test_rule_across_projects_goes_to_the_user_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    log = tmp_path / "rings.jsonl"
    for i, s in enumerate(("a", "b", "c")):
        _prompt(log, s, f"Write commit messages in English. Fix bug {i}", str(tmp_path / f"p{i}"))
    (rule,) = [s for s in suggest(_rings(log))["suggestions"] if s["kind"] == "rule"]
    assert rule["scope"] == "user"
    assert rule["target"] == "~/.claude/rules/write-commit-messages-in.md"
    assert rule["claude_md"] == "~/.claude/CLAUDE.md"


def test_steps_explained_again_become_a_skill(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    log = tmp_path / "rings.jsonl"
    cwd = str(tmp_path / "app")
    tasks = ["Fix the login page", "Add a dark theme", "Speed up search"]
    for s, task in zip("abc", tasks, strict=True):
        _prompt(log, s, f"{task}. Before opening a PR, run ruff and update the CHANGELOG", cwd)
    data = suggest(_rings(log), limit=5)
    (skill,) = [s for s in data["suggestions"] if s.get("source") == "prompts"]
    assert skill["kind"] == "skill"
    assert skill["steps"] == ["run ruff", "update the CHANGELOG", "opening a PR"]
    assert skill["target"] == f"{Path(cwd).as_posix()}/.claude/skills/run-ruff-update-the/SKILL.md"
    assert "1. run ruff" in skill["draft"] and "name: run-ruff-update-the" in skill["draft"]
    assert "from your requests" in render_suggestions(data)
    accept(skill)
    again = suggest(_rings(log), limit=5)
    assert not [s for s in again["suggestions"] if s.get("source") == "prompts"]


def test_two_sessions_are_not_a_habit(tmp_path):
    log = tmp_path / "rings.jsonl"
    for s in ("a", "b"):
        _prompt(log, s, "Answer in Korean please. Fix it.")
    assert find_repeats(_rings(log), 3) == []


def test_with_rule_adds_under_the_heading_and_applies(tmp_path):
    old = "# App\n\n## Standing instructions\n\n- Use pnpm\n\n## Other\n\ntext\n"
    assert with_rule(old, "Answer in Korean") == (
        "# App\n\n## Standing instructions\n\n- Use pnpm\n- Answer in Korean\n\n## Other\n\ntext\n"
    )
    assert with_rule("", "x y") == "## Standing instructions\n\n- x y\n"


def test_cli_show_prints_the_rule_and_a_claude_md_diff_git_can_apply(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    log = tmp_path / "rings.jsonl"
    app = tmp_path / "app"
    app.mkdir()
    (app / "CLAUDE.md").write_text("# App\n", encoding="utf-8")
    for s, task in zip(
        "abc", ["Fix the login page", "Add a dark theme", "Speed up search"], strict=True
    ):
        _prompt(log, s, f"Run tests with pytest -q. {task}", str(app))
    data = suggest(_rings(log))
    (rule,) = [s for s in data["suggestions"] if s["kind"] == "rule"]
    assert cli.main(["suggest", str(log), "--show", rule["id"]]) == 0
    out = capsys.readouterr().out
    assert f"# --accept writes {rule['target']}" in out
    subprocess.run(["git", "apply"], input=out, text=True, cwd=app, check=True)
    assert (app / "CLAUDE.md").read_text() == (
        "# App\n\n## Standing instructions\n\n- Run tests with pytest -q\n"
    )


def test_a_numbered_list_typed_again_becomes_a_skill(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    log = tmp_path / "rings.jsonl"
    cwd = str(tmp_path / "app")
    for s in ("a", "b", "c"):
        _prompt(log, s, "Release it:\n1. run the tests\n2. bump the version\n3. push the tag", cwd)
    (skill,) = [s for s in suggest(_rings(log))["suggestions"] if s.get("source") == "prompts"]
    assert skill["steps"] == ["run the tests", "bump the version", "push the tag"]
    assert skill["title"] == f"New skill '{skill['name']}': steps you explained in 3 sessions"


def test_known_requests_are_found_in_any_wording():
    def keys(prompt):
        return [i["intent"]["key"] for i in intents(prompt)]

    for prompt in [
        "커밋 푸시 해줘",
        "커밋푸시해줘",
        "커밋하고 푸시까지 해줘",
        "이제 커밋 푸시 하고 배포해줘",
        "커밋 푸시",
        "commit and push",
        "no, commit and push",
        "Looks good, commit the changes and push",
        "can you commit & push?",
    ]:
        assert keys(prompt) == ["commit-push"], prompt
    for prompt in [
        "이게 뭔지 쉽게 알려줘",
        "간단하게 설명해줘",
        "차이를 쉽게 좀 설명해 주세요",
        "explain this in simple terms",
        "좀더 알기 쉽게 써줘",
        "간단하게 몇줄만 넘 길다",
        "Fix the bug. Keep it short.",
    ]:
        assert keys(prompt) == ["plain-answers"], prompt
    for prompt in [
        "커밋 푸시 하지마",
        "커밋하고 푸시는 하지 말아줘",
        "커밋 푸시 했어?",
        "커밋 푸시 된거야?",
        "커밋 푸시 하고 있어?",
        "don't commit and push yet",
        "Read only: no commit/push, no settings changes",
        "코드 쉽게 써줘",
        "커밋만 해줘",
        "쉽게 말고 자세히 설명해줘",
        "쉽게 고칠 수 있어?",
        "코드를 간단하게 고쳐줘",
        "/commit and push",
    ]:
        assert keys(prompt) == [], prompt


def test_commit_and_push_asked_again_becomes_a_skill_never_a_rule(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    log = tmp_path / "rings.jsonl"
    cwd = str(tmp_path / "app")
    _prompt(log, "s1", "커밋 푸시 해줘", cwd)
    _prompt(log, "s2", "커밋 푸시 해줘. 로그인 버그도 고쳐줘", cwd)
    _prompt(log, "s3", "좋아 이제 커밋하고 푸시해줘", cwd)
    data = suggest(_rings(log), limit=5)
    (skill,) = data["suggestions"]
    assert (skill["kind"], skill["source"], skill["name"]) == ("skill", "prompts", "commit-push")
    assert skill["steps"] == ["커밋", "푸시"]
    assert skill["evidence"]["session_count"] == 3
    assert "Use it only when the person asks to commit and push." in skill["draft"]
    accept(skill)
    assert suggest(_rings(log), limit=5)["suggestions"] == []


def test_a_commit_push_skill_already_there_is_enough(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    log = tmp_path / "rings.jsonl"
    cwd = tmp_path / "app"
    own = cwd / ".claude" / "skills" / "commit-push" / "SKILL.md"
    own.parent.mkdir(parents=True)
    own.write_text("---\nname: commit-push\n---\nmine\n", encoding="utf-8")
    for s in "abc":
        _prompt(log, s, "commit and push", str(cwd))
    data = suggest(_rings(log), limit=5)
    assert data["suggestions"] == [] and data["instructions_kept"] == 1


def test_plain_answers_in_other_words_become_one_rule(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    log = tmp_path / "rings.jsonl"
    app = tmp_path / "app"
    app.mkdir()
    _prompt(log, "s1", "이 PR이 뭔지 쉽게 알려줘", str(app))
    _prompt(log, "s2", "차이가 뭐야 간단하게 설명해줘", str(app))
    _prompt(log, "s3", "결과를 쉽게 알려줘. 테스트도 돌려줘", str(app))
    (rule,) = suggest(_rings(log), limit=5)["suggestions"]
    assert (rule["kind"], rule["name"], rule["text"]) == ("rule", "plain-answers", "쉽게 알려줘")
    assert "이 PR" not in rule["draft"]  # only the instruction, not what it was asked about
    (app / "CLAUDE.md").write_text("- 짧게 답해줘\n", encoding="utf-8")
    data = suggest(_rings(log), limit=5)
    assert data["suggestions"] == [] and data["instructions_kept"] == 1


def test_notes_from_a_harness_are_not_the_person():
    def ring(run, text):
        payload = {"ts": "2026-12-07T10:00:00+00:00", "module": "claude-code", "run_id": run}
        return Ring(1, "h", "p", {**payload, "action": "prompt", "summary": text})

    for start in ('<relay from="coordinator"> ', "[task] ", "<agent-message> "):
        assert find_repeats([ring(s, f"{start}commit and push") for s in "abc"], 3) == []
    assert len(find_repeats([ring(s, "commit and push") for s in "abc"], 3)) == 1


RELAY = '<relay from="coordinator"><note>commit and push the work</note></relay>'


def test_notes_from_another_agent_do_not_count_as_yours(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    log = tmp_path / "rings.jsonl"
    for s in "abc":
        _prompt(log, s, RELAY)
    assert {r.payload["prompt_from"] for r in _rings(log)} == {"relay"}
    assert find_repeats(_rings(log), 3) == []
    for s in "def":
        _prompt(log, s, "commit and push")
    (found,) = find_repeats(_rings(log), 3)
    assert [s["run"] for s in found["sessions"]] == ["d", "e", "f"]


def test_older_rings_are_looked_up_in_the_transcripts(tmp_path, monkeypatch):
    monkeypatch.setenv("TREERING_CLAUDE_DIR", str(tmp_path / "claude"))
    log = tmp_path / "rings.jsonl"
    folder = tmp_path / "claude" / "projects" / "-app"
    folder.mkdir(parents=True)
    entries = {
        "a": {"type": "user", "message": {"content": RELAY}},
        "b": {"type": "user", "message": {"content": [{"type": "text", "text": RELAY}]}},
        # A note that arrived while the agent was at work.
        "c": {"type": "queue-operation", "operation": "enqueue", "content": RELAY},
        "d": {"type": "attachment", "attachment": {"type": "queued_command", "prompt": RELAY}},
    }
    for s, entry in entries.items():
        (folder / f"{s}.jsonl").write_text(json.dumps(entry) + "\n", encoding="utf-8")
        _prompt(log, s, RELAY)
    for s in "efg":  # typed; no transcript left
        _prompt(log, s, "commit and push")

    def old(ring):
        payload = {k: v for k, v in ring.payload.items() if k != "prompt_from"}
        return Ring(ring.seq, ring.prev_hash, ring.hash, payload, ring.seal)

    (found,) = find_repeats([old(r) for r in _rings(log)], 3)
    assert [s["run"] for s in found["sessions"]] == ["e", "f", "g"]
