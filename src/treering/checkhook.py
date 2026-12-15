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
import re
import shlex
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from treering.cost import BYTES_PER_TOKEN, _claude_model_price
from treering.policy import SHELL_TOOLS
from treering.ringlog import Ring
from treering.skillfix import unified
from treering.suggest import RUNNERS, _head, _tool_words, split_chain, steps_of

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
LOCKFILE_RUNNERS = (
    ("uv.lock", ["uv", "run"]), ("poetry.lock", ["poetry", "run"]),
    ("Pipfile.lock", ["pipenv", "run"]),
)  # fmt: skip
MAKEFILES = ("GNUmakefile", "makefile", "Makefile")
PRE_COMMIT = ".pre-commit-config.yaml"
_EXE = re.compile(r"\.(exe|cmd|bat|ps1)$", re.IGNORECASE)
_PYTHON = re.compile(r"python[0-9.]*$")
_DRIVE = re.compile(r"^/([a-zA-Z])/")  # Git Bash: /c/Users/... is C:/Users/...
_TARGET = re.compile(r"^([A-Za-z0-9_.-]+)\s*:(?![:=])")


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


def _is_path(word: str) -> bool:
    return "/" in word or "\\" in word


def _base(word: str) -> str:
    """`/a/.venv/bin/ruff` and `C:\\a\\.venv\\Scripts\\ruff.exe` both give `ruff`."""
    return _EXE.sub("", re.split(r"[\\/]", word)[-1])


def _slashed(path: str) -> str:
    """A path to compare by text across systems: forward slashes, lower case, a drive."""
    path = _DRIVE.sub(lambda m: f"{m.group(1)}:/", path.replace("\\", "/"))
    return path.rstrip("/").lower()


def _inside(path: str, root: str) -> str:
    """`path` relative to `root` with forward slashes, or '' when it is not under it."""
    p, r = _slashed(path), _slashed(root)
    if not r or not p.startswith(r + "/"):
        return ""
    return path.replace("\\", "/")[len(r) + 1 :]


def project_runner(root: str) -> list[str]:
    """How the project runs its Python tools, from its lockfile: `uv run`, `poetry run`, ..."""
    for lockfile, runner in LOCKFILE_RUNNERS:
        if (Path(root) / lockfile).is_file():
            return runner
    return []


def portable(step: str, root: str) -> str:
    """See _portable; anything that is not a check stays as it is."""
    out = _portable(step, root)
    return out if out != step and check_kind(out) else step


def _portable(step: str, root: str) -> str:
    """A check as it runs on any machine: the agent often calls a tool by the absolute path
    of a virtualenv or a pyenv shim (`/Users/me/app/.venv/bin/pytest -q`), which only works
    where it was run. The tool by name, under the project's runner, works everywhere:
    `uv run pytest -q` when the project has a uv.lock, `npx eslint` for node_modules/.bin,
    else the path relative to the project or the bare name."""
    words = step.split()
    if words[:1] == ["&"]:
        words = words[1:]  # PowerShell's call operator: & C:\\...\\pytest.exe
    prefix: list[str] = []
    for runner in RUNNERS:
        if tuple(words[: len(runner)]) == runner and len(words) > len(runner):
            prefix, words = list(runner), words[len(runner) :]
            break
    if not words or not _is_path(words[0]):
        return step
    tool, rest = _base(words[0]), words[1:]
    by_python = bool(_PYTHON.match(tool))
    if by_python:
        if rest[:1] != ["-m"] or len(rest) < 2:
            return step  # a script run by path, not a tool
        tool, rest = rest[1], rest[2:]
    if "node_modules/.bin/" in words[0].replace("\\", "/"):
        return " ".join(["npx", tool, *rest])
    runner = project_runner(root) or prefix
    if runner:
        return " ".join([*runner, tool, *rest])
    inner = _EXE.sub("", _inside(words[0], root))
    if inner:  # .venv/bin/ruff: the project's own copy, from the project folder
        return " ".join([inner, "-m", tool, *rest] if by_python else [inner, *rest])
    return " ".join(["python", "-m", tool, *rest] if by_python else [tool, *rest])


def _tool_key(step: str) -> str:
    """What a check runs, to compare a step, a make recipe and a pre-commit hook:
    `ruff` (ruff check), `ruff-format`, `pytest`, `mypy`, ..."""
    words = _tool_words(step)
    if not words:
        return ""
    head = _EXE.sub("", _head(words))
    if head == "ruff":
        return "ruff-format" if "format" in words[1:2] else "ruff"
    if head in TWO_WORD_CHECKS and len(words) > 1:
        return f"{head}-{words[1]}"
    return head


def make_targets(root: str) -> dict[str, str]:
    """Targets of the project's Makefile whose recipe is one command, by that command."""
    path = next((Path(root) / n for n in MAKEFILES if (Path(root) / n).is_file()), None)
    if path is None:
        return {}
    recipes: dict[str, list[str]] = {}
    current: list[str] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    for line in text.splitlines():
        if line.startswith("\t"):
            command = line.strip().lstrip("@-+").strip()
            if command and not command.startswith("#"):
                current.append(command)
            continue
        m = _TARGET.match(line)
        if m and not m.group(1).startswith("."):
            current = recipes.setdefault(m.group(1), [])
        elif line.strip() and not line.startswith("#"):
            current = []
    return {t: r[0] for t, r in recipes.items() if len(r) == 1 and "$" not in r[0]}


def make_form(step: str, root: str, targets: dict[str, str]) -> str:
    """`make test` when the Makefile has a target that runs the same tool: the project's
    own way to run it, with its own arguments."""
    key, kind = _tool_key(step), check_kind(step)
    for target, recipe in targets.items():
        parts = split_chain(recipe)
        if len(parts) == 1 and _tool_key(parts[0]) == key and check_kind(parts[0]) == kind:
            return f"make {target}"
    return step


def pre_commit_checks(root: str) -> set[str]:
    """Tool keys of the hooks `.pre-commit-config.yaml` runs at commit."""
    import yaml

    path = Path(root) / PRE_COMMIT
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return set()
    if not isinstance(config, dict):
        return set()
    at_commit = {"pre-commit", "commit"}
    default = config.get("default_stages") or ["pre-commit"]
    keys: set[str] = set()
    repos = [r for r in config.get("repos") or [] if isinstance(r, dict)]
    for repo in repos:
        for hook in repo.get("hooks") or []:
            if not isinstance(hook, dict):
                continue
            stages = hook.get("stages") or default
            if not at_commit & set(map(str, stages)):
                continue
            hook_id = str(hook.get("id") or "")
            if hook.get("entry"):
                keys.add(_tool_key(str(hook["entry"])))
            keys.add("ruff" if hook_id == "ruff-check" else hook_id)
    keys.discard("")
    return keys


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
        for raw in steps_of(str(ring.payload.get("summary") or "")):
            step = portable(raw, cwd)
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
        # One command per tool: the full-suite form seen most often, as the Makefile runs
        # it when it has a target for it. Checks pre-commit already runs at commit are
        # left out: the hook would run them twice.
        targets = make_targets(cwd)
        at_commit = pre_commit_checks(cwd)
        chosen: dict[str, str] = {}
        kinds: dict[str, str] = {}
        skipped: list[str] = []
        for step, _ in habit["steps"].most_common():
            tool = "-".join(_tool_words(step)[:2])
            if tool in chosen or step in skipped:
                continue
            if _tool_key(step) in at_commit:
                skipped.append(step)
                chosen[tool] = ""
                continue
            final = make_form(step, cwd, targets)
            if final in chosen.values():
                chosen[tool] = ""
                continue
            chosen[tool] = final
            kinds[final] = habit["kinds"][step]
        steps = sorted((s for s in chosen.values() if s), key=lambda s: (kinds[s] != "lint", s))
        if not steps:
            continue
        out.append(
            {
                "cwd": cwd,
                "steps": steps,
                "pre_commit": sorted(skipped),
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
