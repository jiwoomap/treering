import json

import pytest

from treering import cli
from treering.context import _file_sha, build_version_registry
from treering.hook import run_hook
from treering.ringlog import RingLog
from treering.suggest import (
    HandEdited,
    accept,
    find_sequences,
    normalize,
    read_marker,
    render_suggestions,
    skill_name,
    split_chain,
    steps_of,
    suggest,
)

CWD = "/home/u/app"


def _event(name, session, cwd=CWD, **fields):
    return {"session_id": session, "hook_event_name": name, "cwd": cwd, **fields}


def _bash(log_path, session, command, use_id, *, fail=False, cwd=CWD):
    call = {"tool_name": "Bash", "tool_input": {"command": command}, "tool_use_id": use_id}
    run_hook(_event("PreToolUse", session, cwd, **call), log_path)
    if fail:
        run_hook(_event("PostToolUseFailure", session, cwd, **call, error="exit 1"), log_path)
    else:
        run_hook(_event("PostToolUse", session, cwd, **call, tool_response="ok"), log_path)


def _release_session(log_path, session, *, cwd=CWD, prompt="ship it"):
    run_hook(_event("UserPromptSubmit", session, cwd, prompt=prompt), log_path)
    _bash(log_path, session, "ls -la", f"{session}-0", cwd=cwd)
    _bash(log_path, session, "uv run pytest -q 2>&1 | tail -5", f"{session}-1", cwd=cwd)
    _bash(log_path, session, "ruff check && git status", f"{session}-2", cwd=cwd)
    _bash(log_path, session, f'git commit -am "release {session}"', f"{session}-3", cwd=cwd)


def test_split_chain_keeps_quotes_and_or():
    assert split_chain('a && b "x && y"; c || d') == ["a", 'b "x && y"', "c || d"]


def test_normalize_drops_output_trimming_and_message_text():
    assert normalize("uv run pytest -q 2>&1 | tail -20") == "uv run pytest -q"
    assert normalize('git commit -m "fix: thing"') == "git commit -m <msg>"
    assert normalize("python -m pytest") == "python -m pytest"
    assert normalize("git checkout 0eb2d6f1a2b3c4d5") == "git checkout <id>"


def test_normalize_drops_filter_pipes_but_keeps_real_ones():
    cmd = 'uv run ruff check . 2>&1 | grep -E "^[A-Z]|-->|Found" | head -6 | cut -c1-140'
    assert normalize(cmd) == "uv run ruff check ."
    assert normalize("git ls-files | xargs wc -l | tail -1") == "git ls-files | xargs wc -l"


def test_steps_skip_loops_assignments_and_cut_off_tails():
    assert steps_of("for i in 1 2; do make; done") == []
    assert steps_of("export CI=true && DB=x && npm test") == ["npm test"]
    cut = "npm test && " + "x" * 200
    assert steps_of(cut) == ["npm test"]


def test_steps_skip_look_arounds_heredocs_and_cd():
    assert steps_of("cd /x && make test && git status") == ["make test"]
    assert steps_of("cat <<EOF > f\nhi\nEOF") == []
    assert steps_of("ls && pwd") == []


def test_skill_name_uses_tools_not_runners():
    assert skill_name(["uv run pytest -q", "ruff check", "git commit -am <msg>"]) == (
        "pytest-ruff-git-commit"
    )
    assert skill_name(["git add -A", "git commit -m <msg>"]) == "git-add-commit"
    assert skill_name(["uv run --no-sync pytest", "uv run ruff check ."]) == "pytest-ruff"


def test_sequence_in_three_sessions_becomes_one_skill(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    for s in ("s1", "s2", "s3"):
        _release_session(log_path, s)
    # A fourth session runs only part of it: it should not change the suggestion.
    run_hook(_event("UserPromptSubmit", "s4", prompt="lint"), log_path)
    _bash(log_path, "s4", "ruff check", "s4-1")

    data = suggest(RingLog(log_path).rings(), days=0)
    assert data["sessions"] == 4
    (only,) = data["suggestions"]
    assert only["steps"] == ["uv run pytest -q", "ruff check", "git commit -am <msg>"]
    assert only["name"] == "pytest-ruff-git-commit"
    assert only["scope"] == "project"
    assert only["target"] == f"{CWD}/.claude/skills/pytest-ruff-git-commit/SKILL.md"
    ev = only["evidence"]
    assert ev["session_count"] == 3 and ev["occurrences"] == 3 and ev["succeeded"] == 3
    assert [s["run"] for s in ev["sessions"]] == ["s1", "s2", "s3"]
    assert ev["prompts"] == ["ship it"]
    assert only["draft"].startswith("---\nname: pytest-ruff-git-commit\n")
    assert "1. `uv run pytest -q`" in only["draft"]
    assert "Replace `<msg>`" in only["draft"]


def test_two_sessions_are_not_enough(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    for s in ("s1", "s2"):
        _release_session(log_path, s)
    sequences, total = find_sequences(RingLog(log_path).rings())
    assert sequences == [] and total == 2


def test_sequence_that_always_fails_is_not_a_skill(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    for s in ("s1", "s2", "s3"):
        _bash(log_path, s, "make build", f"{s}-1")
        _bash(log_path, s, "make deploy", f"{s}-2", fail=True)
    assert suggest(RingLog(log_path).rings(), days=0)["suggestions"] == []


def test_retries_collapse_and_many_projects_mean_user_scope(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    for i, s in enumerate(("s1", "s2", "s3")):
        cwd = f"/home/u/p{i}"
        _bash(log_path, s, "npm test", f"{s}-1", fail=True, cwd=cwd)
        _bash(log_path, s, "npm test", f"{s}-2", cwd=cwd)
        _bash(log_path, s, "npm run build", f"{s}-3", cwd=cwd)
    (only,) = suggest(RingLog(log_path).rings(), days=0)["suggestions"]
    assert only["steps"] == ["npm test", "npm run build"]
    assert only["scope"] == "user"
    assert only["target"] == "~/.claude/skills/npm-test-build/SKILL.md"


def test_cli_lists_shows_and_accepts_without_overwriting(tmp_path, capsys):
    log_path = tmp_path / "rings.jsonl"
    for s in ("s1", "s2", "s3"):
        _release_session(log_path, s)

    assert cli.main(["suggest", str(log_path), "--days", "0"]) == 0
    out = capsys.readouterr().out
    assert "1 suggestion from 3 sessions" in out and "skill 'pytest-ruff-git-commit'" in out

    assert cli.main(["suggest", str(log_path), "--days", "0", "--json"]) == 0
    sid = json.loads(capsys.readouterr().out)["suggestions"][0]["id"]

    assert cli.main(["suggest", str(log_path), "--days", "0", "--show", sid]) == 0
    assert capsys.readouterr().out.startswith("---\nname: pytest-ruff-git-commit")

    skills = tmp_path / "skills"
    args = ["suggest", str(log_path), "--days", "0", "--accept", sid, "--to", str(skills)]
    assert cli.main(args) == 0
    written = skills / "pytest-ruff-git-commit" / "SKILL.md"
    assert written.read_text(encoding="utf-8").startswith("---\nname: pytest-ruff-git-commit")
    capsys.readouterr()

    # Kept now: listed as kept, not suggested again.
    assert cli.main(["suggest", str(log_path), "--days", "0", "--to", str(skills)]) == 2
    capsys.readouterr()
    assert cli.main(args) == 1
    assert "already cover it" in capsys.readouterr().err
    assert cli.main(["suggest", str(log_path), "--accept", "skill-nope"]) == 1


def _app(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    app = tmp_path / "app"
    app.mkdir()
    return str(app)


def _session(log_path, session, cwd, commands):
    run_hook(_event("UserPromptSubmit", session, cwd, prompt="release"), log_path)
    for i, command in enumerate(commands):
        _bash(log_path, session, command, f"{session}-{i}", cwd=cwd)


def test_kept_skill_is_not_suggested_again_and_a_changed_habit_is_an_update(
    tmp_path, monkeypatch, capsys
):
    cwd = _app(tmp_path, monkeypatch)
    log_path = tmp_path / "rings.jsonl"
    first = ["uv run pytest -q", "ruff check"]
    for s in ("s1", "s2", "s3"):
        _session(log_path, s, cwd, first)
    (new,) = suggest(RingLog(log_path).rings(), days=0)["suggestions"]
    assert new["status"] == "new"
    path = accept(new)
    assert str(path) == f"{cwd}/.claude/skills/pytest-ruff/SKILL.md"

    # Later sessions see the skill (v1) and still run the same steps: nothing to suggest.
    _session(log_path, "s4", cwd, first)
    data = suggest(RingLog(log_path).rings(), days=0)
    assert data["suggestions"] == [] and data["already_kept"] == 1

    # The habit grows a step: an update of the same file, v1 -> v2.
    grown = [*first, "uv run mypy src"]
    for s in ("s5", "s6", "s7"):
        _session(log_path, s, cwd, grown)
    rings = RingLog(log_path).rings()
    (upd,) = suggest(rings, days=0, limit=1)["suggestions"]
    assert upd["status"] == "update" and upd["name"] == "pytest-ruff"
    assert upd["existing"]["version"] == "v1" and upd["existing"]["next_version"] == "v2"
    assert upd["existing"]["edited"] is False
    assert "+3. `uv run mypy src`" in upd["diff"]
    assert "+ uv run mypy src" in render_suggestions(suggest(rings, days=0, limit=1))

    assert accept(upd) == path
    assert read_marker(path.read_text(encoding="utf-8"))["steps"] == grown
    _session(log_path, "s8", cwd, grown)
    rings = RingLog(log_path).rings()
    registry = build_version_registry(rings)
    assert registry[("skill", "pytest-ruff", _file_sha(path))] == "v2"


def test_hand_edited_skill_gets_a_diff_not_an_overwrite(tmp_path, monkeypatch, capsys):
    cwd = _app(tmp_path, monkeypatch)
    log_path = tmp_path / "rings.jsonl"
    for s in ("s1", "s2", "s3"):
        _session(log_path, s, cwd, ["make test", "make lint"])
    path = accept(suggest(RingLog(log_path).rings(), days=0)["suggestions"][0])
    edited = path.read_text(encoding="utf-8").replace("edit this line", "use before a release")
    path.write_text(edited, encoding="utf-8")

    for s in ("s4", "s5", "s6"):
        _session(log_path, s, cwd, ["make test", "make lint", "make docs"])
    (upd,) = suggest(RingLog(log_path).rings(), days=0, limit=1)["suggestions"]
    assert upd["status"] == "update" and upd["existing"]["edited"] is True
    with pytest.raises(HandEdited):
        accept(upd)
    assert path.read_text(encoding="utf-8") == edited

    args = ["suggest", str(log_path), "--days", "0", "--accept", upd["id"]]
    assert cli.main(args) == 1
    out, err = capsys.readouterr()
    assert "+3. `make docs`" in out and "edited by hand" in err
    assert path.read_text(encoding="utf-8") == edited


def test_new_skill_does_not_take_the_name_of_a_skill_a_person_wrote(tmp_path, monkeypatch):
    cwd = _app(tmp_path, monkeypatch)
    mine = tmp_path / "app" / ".claude" / "skills" / "make-test-lint" / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("---\nname: make-test-lint\n---\nmine\n", encoding="utf-8")
    log_path = tmp_path / "rings.jsonl"
    for s in ("s1", "s2", "s3"):
        _session(log_path, s, cwd, ["make test", "make lint"])
    (new,) = suggest(RingLog(log_path).rings(), days=0)["suggestions"]
    assert new["status"] == "new" and new["name"] == "make-test-lint-2"
    assert mine.read_text(encoding="utf-8").endswith("mine\n")
