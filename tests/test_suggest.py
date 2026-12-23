import json
import os
import subprocess
from pathlib import Path

import pytest

from treering import cli
from treering.checkhook import check_kind, hook_script, portable, pre_commit_checks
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
    assert Path(only["target"]) == Path(CWD) / ".claude/skills/pytest-ruff-git-commit/SKILL.md"
    ev = only["evidence"]
    assert ev["session_count"] == 3 and ev["occurrences"] == 3 and ev["succeeded"] == 3
    assert [s["run"] for s in ev["sessions"]] == ["s1", "s2", "s3"]
    assert ev["prompts"] == ["ship it"]
    assert only["draft"].startswith("---\nname: pytest-ruff-git-commit\n")
    assert "1. `uv run pytest -q`" in only["draft"]
    assert "Replace `<msg>` with" in only["draft"] and "<id>" not in only["draft"]


def test_plain_git_sequences_are_not_suggested(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    for s in ("s1", "s2", "s3"):
        # Not "commit and push": asking for it in words is a request of its own (instructions.py).
        run_hook(_event("UserPromptSubmit", s, prompt="ship it"), log_path)
        _bash(log_path, s, "git add -A", f"{s}-1")
        _bash(log_path, s, f'git commit -m "change {s}"', f"{s}-2")
        _bash(log_path, s, "git push", f"{s}-3")
    assert suggest(RingLog(log_path).rings(), days=0)["suggestions"] == []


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
    first = ["npm run build", "npm run deploy"]
    for s in ("s1", "s2", "s3"):
        _session(log_path, s, cwd, first)
    (new,) = suggest(RingLog(log_path).rings(), days=0)["suggestions"]
    assert new["status"] == "new"
    path = accept(new)
    assert path == Path(cwd) / ".claude/skills/build-deploy/SKILL.md"

    # Later sessions see the skill (v1) and still run the same steps: nothing to suggest.
    _session(log_path, "s4", cwd, first)
    data = suggest(RingLog(log_path).rings(), days=0)
    assert data["suggestions"] == [] and data["already_kept"] == 1

    # The habit grows a step: an update of the same file, v1 -> v2.
    grown = [*first, "npm run smoke"]
    for s in ("s5", "s6", "s7"):
        _session(log_path, s, cwd, grown)
    rings = RingLog(log_path).rings()
    (upd,) = suggest(rings, days=0, limit=1)["suggestions"]
    assert upd["status"] == "update" and upd["name"] == "build-deploy"
    assert upd["existing"]["version"] == "v1" and upd["existing"]["next_version"] == "v2"
    assert upd["existing"]["edited"] is False
    assert "+3. `npm run smoke`" in upd["diff"]
    assert "+ npm run smoke" in render_suggestions(suggest(rings, days=0, limit=1))

    assert accept(upd) == path
    assert read_marker(path.read_text(encoding="utf-8"))["steps"] == grown
    _session(log_path, "s8", cwd, grown)
    rings = RingLog(log_path).rings()
    registry = build_version_registry(rings)
    assert registry[("skill", "build-deploy", _file_sha(path))] == "v2"


def test_hand_edited_skill_gets_a_diff_not_an_overwrite(tmp_path, monkeypatch, capsys):
    cwd = _app(tmp_path, monkeypatch)
    log_path = tmp_path / "rings.jsonl"
    for s in ("s1", "s2", "s3"):
        _session(log_path, s, cwd, ["make build", "make dist"])
    path = accept(suggest(RingLog(log_path).rings(), days=0)["suggestions"][0])
    edited = path.read_text(encoding="utf-8").replace("edit this line", "use before a release")
    path.write_text(edited, encoding="utf-8")

    for s in ("s4", "s5", "s6"):
        _session(log_path, s, cwd, ["make build", "make dist", "make docs"])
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
    mine = tmp_path / "app" / ".claude" / "skills" / "make-build-dist" / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("---\nname: make-build-dist\n---\nmine\n", encoding="utf-8")
    log_path = tmp_path / "rings.jsonl"
    for s in ("s1", "s2", "s3"):
        _session(log_path, s, cwd, ["make build", "make dist"])
    (new,) = suggest(RingLog(log_path).rings(), days=0)["suggestions"]
    assert new["status"] == "new" and new["name"] == "make-build-dist-2"
    assert mine.read_text(encoding="utf-8").endswith("mine\n")


def _read(log_path, session, cwd, path, use_id, size=4000):
    call = {"tool_name": "Read", "tool_input": {"file_path": path}, "tool_use_id": use_id}
    run_hook(_event("PreToolUse", session, cwd, **call), log_path)
    run_hook(_event("PostToolUse", session, cwd, **call, tool_response="x" * size), log_path)


def _skill_session(log_path, session, cwd, skill="release", tag=""):
    run_hook(_event("UserPromptSubmit", session, cwd, prompt=f"/{skill} the patch"), log_path)
    session_tag = session + tag
    _read(log_path, session, cwd, "src/a.py", f"{session_tag}-r1")
    _read(log_path, session, cwd, "src/a.py", f"{session_tag}-r2")
    call = {"tool_name": "Bash", "tool_input": {"command": "uv run pytest -q"}}
    for i, fail in enumerate((True, False)):
        c = call | {"tool_use_id": f"{session_tag}-t{i}"}
        run_hook(_event("PreToolUse", session, cwd, **c), log_path)
        if fail:
            err = "E   assert 1 == 2\nmore"
            run_hook(_event("PostToolUseFailure", session, cwd, **c, error=err), log_path)
        else:
            run_hook(_event("PostToolUse", session, cwd, **c, tool_response="ok"), log_path)


def test_costly_repeats_in_a_persons_skill_become_a_diff_it_can_apply(tmp_path, monkeypatch):
    cwd = _app(tmp_path, monkeypatch)
    skill = tmp_path / "app" / ".claude" / "skills" / "release" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    original = "---\nname: release\ndescription: cut a release\n---\n\n1. Bump the version.\n"
    skill.write_text(original, encoding="utf-8")
    log_path = tmp_path / "rings.jsonl"
    _skill_session(log_path, "s1", cwd)
    assert [s["kind"] for s in suggest(RingLog(log_path).rings(), days=0)["suggestions"]] == []
    _skill_session(log_path, "s2", cwd)

    (fix,) = [s for s in suggest(RingLog(log_path).rings(), days=0)["suggestions"]]
    assert fix["kind"] == "fix" and fix["name"] == "release" and fix["target"] == str(skill)
    by_kind = {f["kind"]: f for f in fix["findings"]}
    assert set(by_kind) == {"reread", "retry"}
    assert by_kind["reread"]["target"] == "src/a.py" and by_kind["reread"]["extra"] == 2
    assert by_kind["reread"]["tokens"] == 2 * 4000 / 4
    assert by_kind["retry"]["errors"] == ["E   assert 1 == 2"]
    assert "+- Read `src/a.py` once" in fix["diff"]
    assert '+- `uv run pytest -q` failed with "E   assert 1 == 2"' in fix["diff"]
    assert fix["diff"].startswith("--- a/.claude/skills/release/SKILL.md")

    # A person wrote this skill: no overwrite, the diff applies with git apply.
    with pytest.raises(HandEdited):
        accept(fix)
    assert skill.read_text(encoding="utf-8") == original
    subprocess.run(["git", "apply"], input=fix["diff"], text=True, cwd=fix["root"], check=True)
    text = skill.read_text(encoding="utf-8")
    assert text.startswith(original) and "## Avoid repeats" in text

    # Once the lines are in, the same repeats are not pointed out again.
    assert suggest(RingLog(log_path).rings(), days=0)["suggestions"] == []


def test_two_requests_in_one_chat_count_as_two_runs(tmp_path, monkeypatch):
    """A person who runs a skill twice in the same chat sees the fix too."""
    cwd = _app(tmp_path, monkeypatch)
    skill = tmp_path / "app" / ".claude" / "skills" / "release" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: release\ndescription: cut\n---\n\n1. Bump.\n", encoding="utf-8")
    log_path = tmp_path / "rings.jsonl"
    _skill_session(log_path, "one-chat", cwd)
    assert suggest(RingLog(log_path).rings(), days=0)["suggestions"] == []
    _skill_session(log_path, "one-chat", cwd, tag="b")
    (fix,) = suggest(RingLog(log_path).rings(), days=0)["suggestions"]
    assert fix["kind"] == "fix" and fix["runs"] == 2
    assert fix["root"] == str(tmp_path / "app")


def test_fix_to_a_skill_treering_wrote_is_applied_and_stays_unedited(tmp_path, monkeypatch):
    cwd = _app(tmp_path, monkeypatch)
    log_path = tmp_path / "rings.jsonl"
    for s in ("s1", "s2", "s3"):
        _session(log_path, s, cwd, ["make build", "make dist"])
    path = accept(suggest(RingLog(log_path).rings(), days=0)["suggestions"][0])
    for s in ("s4", "s5"):
        _skill_session(log_path, s, cwd, skill="make-build-dist")
    (fix,) = [
        s for s in suggest(RingLog(log_path).rings(), days=0)["suggestions"] if s["kind"] == "fix"
    ]
    assert accept(fix) == path
    text = path.read_text(encoding="utf-8")
    assert "<!-- treering fixes -->" in text and text.rstrip().endswith("-->")
    assert read_marker(text)["edited"] is False


def _check_session(log_path, session, cwd):
    run_hook(_event("UserPromptSubmit", session, cwd, prompt="fix the bug"), log_path)
    commands = [
        "uv run pytest -q",
        "uv run pytest -q tests/test_a.py::test_one",
        "uv run pytest -q 2>&1 | tail -20",
        "uv run ruff check .",
        "uv run pytest -q",
    ]
    for i, command in enumerate(commands):
        _bash(log_path, session, command, f"{session}-{i}", cwd=cwd)


def test_checks_run_again_and_again_suggest_a_stop_hook_and_a_rule(tmp_path, monkeypatch, capsys):
    cwd = _app(tmp_path, monkeypatch)
    log_path = tmp_path / "rings.jsonl"
    for s in ("s1", "s2", "s3"):
        _check_session(log_path, s, cwd)

    found = suggest(RingLog(log_path).rings(), days=0)["suggestions"]
    (hook,) = [s for s in found if s["kind"] == "hook"]
    ev = hook["evidence"]
    assert ev["steps"] == ["uv run ruff check .", "uv run pytest -q"]
    assert ev["sessions"] == 3 and ev["runs"] == 15
    assert Path(hook["target"]) == Path(cwd) / ".claude/hooks/treering-checks.sh"
    assert "run 'uv run pytest -q'" in hook["draft"]
    assert '"Stop"' in hook["settings"] and "treering-checks.sh" in hook["settings"]
    assert "Do not run them yourself" in hook["rule_diff"]
    assert hook["rule_diff"].startswith("--- a/CLAUDE.md")

    local = Path(cwd) / ".claude" / "settings.local.json"
    assert Path(hook["settings_target"]) == local
    local.parent.mkdir(parents=True)
    mine = {
        "permissions": {"allow": ["Bash(ls)"]},
        "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}]},
    }
    local.write_text(json.dumps(mine))

    assert cli.main(["suggest", str(log_path), "--days", "0", "--accept", hook["id"]]) == 0
    out = capsys.readouterr().out
    assert "wrote " in out and "turned it on in" in out and "CLAUDE.md" in out
    script = tmp_path / "app" / ".claude" / "hooks" / "treering-checks.sh"
    assert os.name == "nt" or script.stat().st_mode & 0o111  # no exec bit on Windows
    assert not (tmp_path / "app" / "CLAUDE.md").exists()  # the rule is only shown
    settings = json.loads(local.read_text())
    assert settings["permissions"] == mine["permissions"]  # what was there stays
    stop = [h["command"] for g in settings["hooks"]["Stop"] for h in g["hooks"]]
    assert stop == ["say done", '"$CLAUDE_PROJECT_DIR"/.claude/hooks/treering-checks.sh']
    assert json.loads(local.with_name("settings.local.json.treering-bak").read_text()) == mine
    data = suggest(RingLog(log_path).rings(), days=0)
    assert [s for s in data["suggestions"] if s["kind"] == "hook"] == []
    assert data["hooks_kept"] == 1


def test_absolute_tool_paths_become_the_projects_runner_form(tmp_path):
    root = tmp_path / "app"
    root.mkdir()
    app = str(root)
    # No lockfile: the project's own copy by its relative path, a shim by the tool's name.
    assert portable(f"{app}/.venv/bin/ruff check .", app) == ".venv/bin/ruff check ."
    assert portable(f"{app}/.venv/bin/python -m pytest -q", app) == ".venv/bin/python -m pytest -q"
    assert portable("/Users/me/.pyenv/shims/pytest tests", app) == "pytest tests"
    assert portable("/Users/me/.pyenv/shims/python3.12 -m pytest", app) == "python -m pytest"
    assert portable(f"{app}/node_modules/.bin/eslint src", app) == "npx eslint src"
    assert portable("uv run pytest -q", app) == "uv run pytest -q"  # already portable
    assert portable("/usr/bin/env python script.py", app) == "/usr/bin/env python script.py"

    (root / "uv.lock").write_text("")
    assert portable(f"{app}/.venv/bin/ruff check .", app) == "uv run ruff check ."
    assert portable("/Users/me/.pyenv/shims/pytest tests", app) == "uv run pytest tests"
    assert portable(f"{app}/.venv/bin/python3 -m pytest -q", app) == "uv run pytest -q"
    assert portable(f"uv run {app}/.venv/bin/pytest", app) == "uv run pytest"


def test_windows_tool_paths_become_the_projects_runner_form(tmp_path):
    win = r"C:\Users\me\app"
    assert portable(rf"{win}\.venv\Scripts\pytest.exe -q", win) == ".venv/Scripts/pytest -q"
    assert portable(rf"& {win}\.venv\Scripts\ruff.exe check .", win) == ".venv/Scripts/ruff check ."
    assert portable("/c/Users/me/app/.venv/Scripts/pytest.exe -q", win) == ".venv/Scripts/pytest -q"
    assert portable(r"C:\Users\me\.pyenv\pyenv-win\shims\pytest.bat", win) == "pytest"
    assert check_kind(portable(rf"{win}\.venv\Scripts\python.exe -m pytest", win)) == "test"


def test_pre_commit_hooks_that_run_at_commit(tmp_path):
    (tmp_path / ".pre-commit-config.yaml").write_text(
        "repos:\n"
        "  - repo: https://github.com/astral-sh/ruff-pre-commit\n"
        "    rev: v0.8.0\n"
        "    hooks:\n"
        "      - id: ruff\n"
        "      - id: ruff-format\n"
        "  - repo: local\n"
        "    hooks:\n"
        "      - id: tests\n"
        "        entry: uv run pytest\n"
        "        stages: [pre-push]\n"
        "      - id: types\n"
        "        entry: uv run mypy src\n"
    )
    assert pre_commit_checks(str(tmp_path)) == {"ruff", "ruff-format", "types", "mypy"}
    (tmp_path / ".pre-commit-config.yaml").write_text(": not yaml [")
    assert pre_commit_checks(str(tmp_path)) == set()
    assert pre_commit_checks(str(tmp_path / "none")) == set()


def test_hook_uses_make_and_leaves_out_what_pre_commit_runs(tmp_path, monkeypatch, capsys):
    cwd = _app(tmp_path, monkeypatch)
    root = Path(cwd)
    (root / "uv.lock").write_text("")
    (root / "Makefile").write_text(
        ".PHONY: test lint\ntest:\n\tuv run pytest tests\n\nlint:\n\t@$(UV) run ruff check .\n"
    )
    (root / ".pre-commit-config.yaml").write_text(
        "repos:\n  - repo: https://github.com/astral-sh/ruff-pre-commit\n    rev: v0.8.0\n"
        "    hooks:\n      - id: ruff\n      - id: ruff-format\n"
    )
    log_path = tmp_path / "rings.jsonl"
    for s in ("s1", "s2", "s3"):
        run_hook(_event("UserPromptSubmit", s, cwd, prompt="fix the bug"), log_path)
        commands = [
            f"{cwd}/.venv/bin/ruff check .",
            "/Users/me/.pyenv/shims/pytest -q",
            f"{cwd}/.venv/bin/ruff check .",
            "/Users/me/.pyenv/shims/pytest -q",
        ]
        for i, command in enumerate(commands):
            _bash(log_path, s, command, f"{s}-{i}", cwd=cwd)

    data = suggest(RingLog(log_path).rings(), days=0)
    (hook,) = [s for s in data["suggestions"] if s["kind"] == "hook"]
    assert hook["evidence"]["steps"] == ["make test"]
    assert hook["evidence"]["pre_commit"] == ["uv run ruff check ."]
    assert "run 'make test'" in hook["draft"]
    assert "/.venv/" not in hook["draft"] and "shims" not in hook["draft"]
    assert "`make test`" in hook["rule_diff"] and "ruff" not in hook["rule_diff"]
    text = render_suggestions(data)
    assert "checks:  make test" in text
    assert "left out: uv run ruff check . (pre-commit runs it at commit)" in text


def test_formatters_and_fixers_are_not_checks():
    assert check_kind("uv run ruff format .") == ""
    assert check_kind("uv run ruff format --check .") == "lint"
    assert check_kind("npx eslint --fix src") == ""
    assert check_kind("go test ./...") == "test"
    assert check_kind("npm run build") == ""


def test_one_check_run_per_session_is_not_a_habit(tmp_path, monkeypatch):
    cwd = _app(tmp_path, monkeypatch)
    log_path = tmp_path / "rings.jsonl"
    for s in ("s1", "s2", "s3"):
        _session(log_path, s, cwd, ["uv run pytest -q", "uv run ruff check ."])
    # Not a hook (each check ran once) and not a skill (only checks): nothing.
    assert suggest(RingLog(log_path).rings(), days=0)["suggestions"] == []


def _run_hook_script(script, repo):
    return subprocess.run(
        ["bash", str(script)],
        input='{"hook_event_name": "Stop", "stop_hook_active": false}',
        text=True,
        capture_output=True,
        cwd=repo,
        env={
            "PATH": os.environ["PATH"],
            "CLAUDE_PROJECT_DIR": str(repo),
            "TMPDIR": str(repo.parent),
        },
    )


@pytest.mark.skipif(os.name == "nt", reason="the hook script is bash")
def test_stop_hook_is_silent_on_pass_short_on_failure_and_skips_an_unchanged_tree(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "flag").write_text("pass\n")
    check = 'test "$(cat flag)" = pass || { seq 1 100; exit 1; }'
    script = tmp_path / "checks.sh"
    script.write_text(hook_script(["true", check], "hook-test"))

    passed = _run_hook_script(script, repo)
    assert (passed.returncode, passed.stdout, passed.stderr) == (0, "", "")

    (repo / "flag").write_text("fail\n")
    failed = _run_hook_script(script, repo)
    assert failed.returncode == 2 and failed.stdout == ""
    assert failed.stderr.startswith("check failed: ") and failed.stderr.rstrip().endswith("100")
    assert len(failed.stderr.splitlines()) == 1 + 20

    again = _run_hook_script(script, repo)  # nothing changed since: no second run
    assert (again.returncode, again.stderr) == (0, "")


def test_error_line_skips_bare_exit_codes():
    from treering.skillfix import _first_line

    assert _first_line("Exit code 1\nFAILED tests/t.py::x - boom") == "FAILED tests/t.py::x - boom"
    assert _first_line("Exit code 2") == "Exit code 2"


def test_hook_apply_leaves_a_broken_settings_file_and_writes_nothing(tmp_path, monkeypatch, capsys):
    cwd = _app(tmp_path, monkeypatch)
    log_path = tmp_path / "rings.jsonl"
    for s in ("s1", "s2", "s3"):
        _check_session(log_path, s, cwd)
    (hook,) = [
        s for s in suggest(RingLog(log_path).rings(), days=0)["suggestions"] if s["kind"] == "hook"
    ]
    local = Path(cwd) / ".claude" / "settings.local.json"
    local.parent.mkdir(parents=True)
    local.write_text("{ not json")
    assert cli.main(["suggest", str(log_path), "--days", "0", "--accept", hook["id"]]) == 1
    assert "not valid JSON" in capsys.readouterr().err
    assert local.read_text() == "{ not json"
    assert not Path(hook["target"]).exists()


def test_hook_already_on_in_shared_settings_is_not_added_twice(tmp_path, monkeypatch, capsys):
    from treering.checkhook import settings_snippet

    cwd = _app(tmp_path, monkeypatch)
    log_path = tmp_path / "rings.jsonl"
    for s in ("s1", "s2", "s3"):
        _check_session(log_path, s, cwd)
    (hook,) = [
        s for s in suggest(RingLog(log_path).rings(), days=0)["suggestions"] if s["kind"] == "hook"
    ]
    shared = Path(cwd) / ".claude" / "settings.json"
    shared.parent.mkdir(parents=True)
    shared.write_text(settings_snippet())
    assert cli.main(["suggest", str(log_path), "--days", "0", "--accept", hook["id"]]) == 0
    assert "already on" in capsys.readouterr().out
    assert not (Path(cwd) / ".claude" / "settings.local.json").exists()
    assert shared.read_text() == settings_snippet()
