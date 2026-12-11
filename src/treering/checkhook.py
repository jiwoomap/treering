"""Check hooks: the agent ran tests or linters itself, again and again, and read every result.

When that happens in a project in at least HOOK_MIN_SESSIONS sessions, TreeRing suggests:

1. a Stop hook script that runs those checks once when the agent stops, prints nothing
   when they pass and only a short tail when they fail (exit 2 hands it to the agent);
2. the settings.json snippet that turns it on (printed, never written);
3. a CLAUDE.md rule telling the agent not to run the checks itself (shown as a diff).

See docs/suggest.md.
"""

from __future__ import annotations

import hashlib
import json
import shlex
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from treering.cost import BYTES_PER_TOKEN, _claude_model_price
from treering.policy import SHELL_TOOLS
from treering.ringlog import Ring
from treering.skillfix import unified
from treering.suggest import _head, _tool_words, steps_of

HOOK_MIN_SESSIONS = 3
HOOK_MIN_RUNS = 2  # runs of the same check in one session for that session to count
SCRIPT = ".claude/hooks/treering-checks.sh"
# Apply turns the hook on here: Claude Code reads it, it is only this person's (not committed),
# so a teammate's checkout does not change.
LOCAL_SETTINGS = ".claude/settings.local.json"
TAIL_LINES = 20
TIMEOUT_SECONDS = 600

LINTERS = frozenset(
    {"ruff", "flake8", "pylint", "black", "isort", "mypy", "pyright", "eslint", "prettier",
     "tsc", "golangci-lint", "rubocop", "shellcheck", "lint", "typecheck"}
)  # fmt: skip
TESTERS = frozenset({"pytest", "jest", "vitest", "mocha", "rspec", "phpunit", "tox", "nox", "test"})
TWO_WORD_CHECKS = {
    "npm": {"test"}, "pnpm": {"test"}, "yarn": {"test"}, "go": {"test", "vet"},
    "cargo": {"test", "clippy", "check"}, "make": {"test", "lint", "check"},
}  # fmt: skip
TARGETED = ("::", " -k ", " --lf", " -x ", "--testNamePattern", " -t ")


def check_kind(step: str) -> str:
    """'lint', 'test' or '' for a normalized step."""
    words = _tool_words(step)
    if not words:
        return ""
    head = _head(words)
    sub = words[1] if len(words) > 1 else ""
    if _rewrites(words):
        return ""  # it changes files: a formatter or a fixer, not a check
    if head in TWO_WORD_CHECKS and sub in TWO_WORD_CHECKS[head]:
        return "test" if sub == "test" else "lint"
    if head in LINTERS:
        return "lint"
    if head in TESTERS:
        return "test"
    return ""


def _rewrites(words: list[str]) -> bool:
    if any(w in ("--fix", "--write", "-w", "--fix-only") for w in words):
        return True
    if "--check" in words:
        return False
    return "format" in words[:2] or _head(words) in ("black", "isort", "gofmt")


def _targeted(step: str) -> bool:
    return any(t in f" {step} " for t in TARGETED)


def find_check_habits(
    rings: list[Ring], min_sessions: int = HOOK_MIN_SESSIONS
) -> list[dict[str, Any]]:
    """Per working directory, the checks the agent kept running itself."""
    results: dict[tuple[Any, Any], int] = {}
    for ring in rings:
        if ring.action.startswith("result:"):
            key = (ring.run_id, ring.payload.get("tool_use_id"))
            results[key] = int(ring.payload.get("output_bytes") or 0)

    per: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"sessions": defaultdict(int), "steps": Counter(), "kinds": {}, "bytes": 0,
                 "usd": 0.0, "runs": 0, "per_tool": Counter()}
    )  # fmt: skip
    for ring in rings:
        if not ring.action.startswith("tool:"):
            continue
        if ring.action.removeprefix("tool:").lower() not in SHELL_TOOLS:
            continue
        cwd = str(ring.payload.get("cwd") or "")
        if not cwd:
            continue
        for step in steps_of(str(ring.payload.get("summary") or "")):
            kind = check_kind(step)
            if not kind:
                continue
            habit = per[cwd]
            habit["sessions"][ring.run_id] += 1
            habit["per_tool"][(ring.run_id, "-".join(_tool_words(step)[:2]))] += 1
            habit["runs"] += 1
            size = results.get((ring.run_id, ring.payload.get("tool_use_id")), 0)
            habit["bytes"] += size
            model = str(ring.payload.get("model") or "")
            habit["usd"] += size / BYTES_PER_TOKEN * _claude_model_price(model)["input"] / 1e6
            if not _targeted(step):
                habit["steps"][step] += 1
                habit["kinds"][step] = kind

    out: list[dict[str, Any]] = []
    for cwd, habit in per.items():
        # A session counts when it ran one check at least HOOK_MIN_RUNS times.
        repeated = {run for (run, _), n in habit["per_tool"].items() if n >= HOOK_MIN_RUNS}
        busy = {s: n for s, n in habit["sessions"].items() if s in repeated}
        if len(busy) < min_sessions or not habit["steps"]:
            continue
        # One command per tool: the full-suite form seen most often.
        chosen: dict[str, str] = {}
        for step, _ in habit["steps"].most_common():
            tool = "-".join(_tool_words(step)[:2])
            chosen.setdefault(tool, step)
        steps = sorted(chosen.values(), key=lambda s: (habit["kinds"][s] != "lint", s))
        out.append(
            {
                "cwd": cwd,
                "steps": steps,
                "sessions": len(busy),
                "runs": sum(busy.values()),
                "runs_per_session": sum(busy.values()) / len(busy),
                "tokens": habit["bytes"] / BYTES_PER_TOKEN,
                "usd": habit["usd"],
                "session_ids": sorted(str(s) for s in busy),
            }
        )
    out.sort(key=lambda h: h["runs"], reverse=True)
    return out


def hook_script(steps: list[str], suggestion_id: str) -> str:
    runs = "\n".join(f"run {shlex.quote(s)}" for s in steps)
    return f"""#!/usr/bin/env bash
# Written by `treering suggest` ({suggestion_id}).
# Runs this project's checks once when the agent stops. Prints nothing when they pass.
# When one fails, prints its last {TAIL_LINES} lines to stderr and exits 2, which hands
# them to the agent so it can fix the failure before it stops.
set -u
input=$(cat)
cd "${{CLAUDE_PROJECT_DIR:-$PWD}}" || exit 0

# Skip when nothing changed since the last run: no edits means nothing new to check,
# and it ends a fix-and-stop loop once the tree is as it was.
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  state="${{TMPDIR:-/tmp}}/treering-checks-$(printf '%s' "$PWD" | cksum | cut -d' ' -f1)"
  now=$({{ git diff HEAD; git ls-files --others --exclude-standard -z | xargs -0 cat; }} \\
    2>/dev/null | cksum)
  [ -f "$state" ] && [ "$(cat "$state")" = "$now" ] && exit 0
  printf '%s' "$now" >"$state"
else
  case "$input" in *'"stop_hook_active":true'* | *'"stop_hook_active": true'*) exit 0 ;; esac
fi

failed=0
run() {{
  out=$(sh -c "$1" 2>&1) && return 0
  failed=1
  {{ echo "check failed: $1"; printf '%s\\n' "$out" | tail -n {TAIL_LINES}; }} >&2
}}
{runs}
[ "$failed" = 0 ] && exit 0
exit 2
"""


def hook_handler() -> dict[str, Any]:
    return {
        "type": "command",
        "command": f'"$CLAUDE_PROJECT_DIR"/{SCRIPT}',
        "timeout": TIMEOUT_SECONDS,
    }


def settings_snippet() -> str:
    return json.dumps({"hooks": {"Stop": [{"hooks": [hook_handler()]}]}}, indent=2) + "\n"


def _has_hook(settings: dict[str, Any]) -> bool:
    hooks = settings.get("hooks")
    groups = hooks.get("Stop") if isinstance(hooks, dict) else None
    for group in groups if isinstance(groups, list) else []:
        for h in group.get("hooks", []) if isinstance(group, dict) else []:
            if isinstance(h, dict) and SCRIPT in str(h.get("command", "")):
                return True
    return False


def turned_on(root: Path) -> Path | None:
    """The settings file of the project that already runs the check hook, if any."""
    from treering.init import InitError, _read_settings

    for name in (LOCAL_SETTINGS, ".claude/settings.json"):
        path = root / name
        try:
            if path.is_file() and _has_hook(_read_settings(path)):
                return path
        except InitError:
            continue
    return None


def turn_on(root: Path, check_only: bool = False) -> Path | None:
    """Add the check hook to the project's `.claude/settings.local.json`.

    Everything already in the file stays; only one Stop entry is added, never twice, and the
    file is backed up the first time (`.treering-bak`). Returns the file changed, or None when
    the hook was already on. Raises InitError, writing nothing, when the file is not valid JSON.
    `check_only` reads and validates without writing.
    """
    from treering.init import InitError, _read_settings, _write_json

    if turned_on(root):
        return None
    path = root / LOCAL_SETTINGS
    settings = _read_settings(path)
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict) or not isinstance(hooks.setdefault("Stop", []), list):
        raise InitError(f"{path}: `hooks` is not in the expected shape; left untouched")
    if check_only:
        return path
    hooks["Stop"].append({"hooks": [hook_handler()]})
    _write_json(path, settings)
    return path


def claude_rule(steps: list[str]) -> list[str]:
    listed = ", ".join(f"`{s}`" for s in steps)
    return [
        "## Checks",
        "",
        f"A Stop hook runs {listed} once when you finish and tells you only if something "
        "fails. Do not run them yourself to check your work: that reads the same output "
        "twice. To debug one failing test, run only that test.",
    ]


def hook_suggestions(
    rings: list[Ring], min_sessions: int = HOOK_MIN_SESSIONS
) -> tuple[list[dict[str, Any]], int]:
    """Hook suggestions, and how many projects already have the hook."""
    out: list[dict[str, Any]] = []
    have = 0
    for habit in find_check_habits(rings, min_sessions):
        root = Path(habit["cwd"])
        script = root / SCRIPT
        if script.exists():
            have += 1
            continue
        sid = (
            "hook-"
            + hashlib.sha1((habit["cwd"] + "\n" + "\n".join(habit["steps"])).encode()).hexdigest()[
                :8
            ]
        )
        claude_md = root / "CLAUDE.md"
        old = claude_md.read_text(encoding="utf-8") if claude_md.is_file() else ""
        new = (
            old.rstrip("\n")
            + ("\n\n" if old.strip() else "")
            + "\n".join(claude_rule(habit["steps"]))
            + "\n"
        )
        out.append(
            {
                "id": sid,
                "kind": "hook",
                "name": "treering-checks",
                "target": str(script),
                "root": str(root),
                "evidence": habit,
                "draft": hook_script(habit["steps"], sid),
                "settings": settings_snippet(),
                "settings_target": str(root / LOCAL_SETTINGS),
                "rule_diff": unified(old, new, claude_md, root),
            }
        )
    return out, have
