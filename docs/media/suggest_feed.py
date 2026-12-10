"""Build the throwaway project and log that suggest.tape records.

    uv run python docs/media/suggest_feed.py /tmp/treering-suggest-demo

Makes <dir>/app (a git repo with a person-written `release` skill) and <dir>/rings.jsonl
with three sessions that used the skill and repeated costly calls in it. Nothing real is read.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from treering.hook import run_hook

SKILL = """---
name: release
description: Cut a patch release. Use when asked to release or bump the version.
---

# release

1. Bump the patch version in `src/app/version.py`.
2. Add the changes to `CHANGELOG.md`.
3. Run the tests and commit.
"""


def _call(log: Path, base: dict, tool: str, tool_input: dict, use_id: str, *, size=0, error=None):
    common = base | {"tool_name": tool, "tool_input": tool_input, "tool_use_id": use_id}
    run_hook(common | {"hook_event_name": "PreToolUse"}, log)
    if error:
        run_hook(common | {"hook_event_name": "PostToolUseFailure", "error": error}, log)
    else:
        response = "x" * size if size else "ok"
        run_hook(common | {"hook_event_name": "PostToolUse", "tool_response": response}, log)


def main(root: Path) -> None:
    shutil.rmtree(root, ignore_errors=True)
    app = root / "app"
    skill = app / ".claude" / "skills" / "release" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(SKILL, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=app, check=True)
    log = root / "rings.jsonl"
    for n, prompt in enumerate(("/release 1.4.1", "/release 1.4.2", "/release a hotfix"), 1):
        base = {"session_id": f"{n}c0ffee{n}demo", "cwd": str(app), "model": "claude-sonnet-4-6"}
        run_hook(base | {"hook_event_name": "UserPromptSubmit", "prompt": prompt}, log)
        i = 0

        def call(tool, tool_input, base=base, n=n, **kw):
            nonlocal i
            i += 1
            _call(log, base, tool, tool_input, f"u{n}-{i}", **kw)

        call("Read", {"file_path": str(skill)}, size=400)
        for _ in range(3):
            call("Read", {"file_path": "CHANGELOG.md"}, size=48_000)
        call("Read", {"file_path": "src/app/version.py"}, size=300)
        call("Edit", {"file_path": "src/app/version.py"})
        call("Edit", {"file_path": "CHANGELOG.md"})
        call(
            "Bash",
            {"command": "uv run pytest -q"},
            error="FAILED tests/test_version.py::test_bump - AssertionError: '1.4.0' != '1.4.1'",
        )
        call("Edit", {"file_path": "tests/test_version.py"})
        call("Bash", {"command": "uv run pytest -q 2>&1 | tail -20"}, size=9_000)
        call("Bash", {"command": "uv run ruff check ."}, size=600)
        call("Bash", {"command": "uv run pytest -q"}, size=9_000)


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/treering-suggest-demo"))
