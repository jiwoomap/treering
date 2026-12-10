"""Skill fixes: costly repeats in the requests that used a skill, and the lines that avoid them.

A request uses a skill when its prompt names it (`/name`), the agent calls the Skill tool,
or the agent reads its SKILL.md. From that point to the end of the request, TreeRing looks
for three repeats:

- `reread`: the same file read more than once;
- `rerun`: the same shell step run more than once with no failure in between;
- `retry`: a shell step that failed and was run again.

A repeat seen in at least FIX_MIN_SESSIONS runs of the skill (separate requests, in one
session or several) becomes a line in
the skill's "Avoid repeats" section. Each line carries its cost: extra calls, the bytes
they returned and the tokens and dollars that comes to. See docs/suggest.md.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from collections import Counter, defaultdict, deque
from pathlib import Path
from typing import Any

from treering.context import SKILL_GLOBS, _ring_context_items, _ring_prompt_refs, _ring_ref_item
from treering.cost import BYTES_PER_TOKEN, _claude_model_price
from treering.hook import READ_TOOLS, read_size
from treering.policy import SHELL_TOOLS
from treering.ringlog import Ring
from treering.suggest import _day as day
from treering.suggest import steps_of
from treering.summary import FILE_READ_TOOLS, _result_key

FIX_MIN_SESSIONS = 2
BLOCK_START = "<!-- treering fixes -->"
BLOCK_END = "<!-- /treering fixes -->"
BLOCK_HEADING = "## Avoid repeats"
ERROR_WIDTH = 100


def _skill_uses(ring: Ring, known: dict[tuple[str, str], dict[str, Any]]) -> list[dict[str, Any]]:
    uses = [r for r in _ring_prompt_refs(ring, known) if r.get("kind") == "skill"]
    ref = _ring_ref_item(ring)
    if ref and ref.get("kind") == "skill":
        uses.append(ref)
    return uses


def _bytes(call: Ring, result: Ring | None) -> int:
    """What a call returned. A Grok Build read logged before the hook measured reads (a short
    note, not the text) is measured on the file as it is now: close enough to rank repeats."""
    size = int((result.payload.get("output_bytes") if result else 0) or 0)
    tool = call.action.removeprefix("tool:").lower()
    measured = result is not None and result.payload.get("output_measured")
    if (
        call.payload.get("module") in ("grok-build", "cursor")
        and tool in READ_TOOLS
        and not measured
    ):
        found = read_size({"file_path": call.payload.get("summary")}, call.payload.get("cwd"))
        size = max(size, found)
    return size


def skill_runs(rings: list[Ring]) -> list[dict[str, Any]]:
    """Each stretch of a request from the moment it used a skill to the end of the request."""
    results: dict[tuple[Any, ...], deque[Ring]] = defaultdict(deque)
    for ring in rings:
        if ring.action.startswith("result:"):
            results[_result_key(ring)].append(ring)

    runs: list[dict[str, Any]] = []
    known: dict[str | None, dict[tuple[str, str], dict[str, Any]]] = defaultdict(dict)
    open_runs: dict[str | None, list[dict[str, Any]]] = defaultdict(list)
    for ring in rings:
        session = ring.run_id
        for item in _ring_context_items(ring):
            known[session][(str(item["kind"]), str(item["name"]))] = item
        if ring.action == "prompt":
            open_runs[session] = []
        for use in _skill_uses(ring, known[session]):
            name = str(use["name"])
            if any(r["skill"] == name for r in open_runs[session]):
                continue
            item = known[session].get(("skill", name), {})
            run = {
                "skill": name,
                "path": str(use.get("path") or item.get("path") or ""),
                "session": session,
                "cwd": str(ring.payload.get("cwd") or ""),
                "ts": ring.ts,
                "model": str(ring.payload.get("model") or ""),
                "calls": [],
            }
            open_runs[session].append(run)
            runs.append(run)
        if not ring.action.startswith("tool:") or not open_runs[session]:
            continue
        pending = results.get(_result_key(ring))
        result = pending.popleft() if pending else None
        call = {
            "tool": ring.action.removeprefix("tool:").lower(),
            "summary": str(ring.payload.get("summary") or ""),
            "failed": ring.payload.get("decision") == "deny"
            or (result is not None and result.payload.get("ok") is False),
            "bytes": _bytes(ring, result),
            "error": str(result.payload.get("error") or "") if result else "",
            "model": str(ring.payload.get("model") or ""),
        }
        for run in open_runs[session]:
            run["calls"].append(call)
            run["model"] = run["model"] or call["model"]
    return runs


_EXIT_ONLY = re.compile(
    r"^(?:error:\s*)?(?:command )?(?:failed with )?exit(?: code|ed with)?\s*\d+\.?$", re.I
)


def _first_line(text: str) -> str:
    """The first line that says something: not blank and not only an exit code."""
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    line = next((x for x in lines if not _EXIT_ONLY.match(x)), lines[0] if lines else "")
    return line[: ERROR_WIDTH - 1] + "…" if len(line) > ERROR_WIDTH else line


def repeats_in(run: dict[str, Any]) -> list[dict[str, Any]]:
    """The repeats in one run of a skill, each with its extra calls and bytes."""
    found: list[dict[str, Any]] = []
    reads: dict[str, list[dict[str, Any]]] = defaultdict(list)
    shells: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for call in run["calls"]:
        if call["tool"] in FILE_READ_TOOLS:
            if Path(call["summary"]).name != "SKILL.md":
                reads[call["summary"]].append(call)
        elif call["tool"] in SHELL_TOOLS:
            for step in steps_of(call["summary"]):
                shells[step].append(call)
    for path, calls in reads.items():
        if len(calls) > 1:
            found.append(_repeat("reread", path, calls))
    for step, calls in shells.items():
        if len(calls) < 2:
            continue
        failed_before_last = any(c["failed"] for c in calls[:-1])
        found.append(_repeat("retry" if failed_before_last else "rerun", step, calls))
    return found


def _repeat(kind: str, target: str, calls: list[dict[str, Any]]) -> dict[str, Any]:
    errors = [_first_line(c["error"]) for c in calls if c["failed"] and c["error"]]
    return {
        "kind": kind,
        "target": target,
        "calls": len(calls),
        "extra": len(calls) - 1,
        "extra_bytes": sum(c["bytes"] for c in calls[1:]),
        "errors": errors,
    }


def _usd(tokens: float, model: str) -> float:
    return tokens * _claude_model_price(model)["input"] / 1_000_000


def _tokens_text(tokens: float) -> str:
    return f"~{tokens / 1000:.1f}k tokens" if tokens >= 1000 else f"~{round(tokens)} tokens"


def _cost_text(finding: dict[str, Any]) -> str:
    parts = [
        f"{finding['sessions']} session{'s' if finding['sessions'] != 1 else ''}",
        f"{finding['extra']} extra calls",
        _tokens_text(finding["tokens"]),
    ]
    if finding["usd"] >= 0.01:
        parts.append(f"~${finding['usd']:.2f}")
    return ", ".join(parts)


def fix_line(finding: dict[str, Any]) -> str:
    target = finding["target"]
    per_run = finding["calls"] / finding["runs"]
    cost = _cost_text(finding)
    if finding["kind"] == "reread":
        return (
            f"- Read `{target}` once and keep what you need from it; runs of this skill read it "
            f"{per_run:.1f} times each ({cost})."
        )
    if finding["kind"] == "rerun":
        return (
            f"- Run `{target}` once, after all the edits it should check; runs of this skill ran "
            f"it {per_run:.1f} times each ({cost})."
        )
    error = finding["errors"][0] if finding["errors"] else ""
    said = f' with "{error}"' if error else ""
    return (
        f"- `{target}` failed{said} and was run again ({cost}). Before running it, do what "
        "avoids that failure (TreeRing cannot tell what that is: write it here)."
    )


def find_fixes(rings: list[Ring], min_sessions: int = FIX_MIN_SESSIONS) -> list[dict[str, Any]]:
    """Per skill, the repeats seen in runs of it in at least `min_sessions` sessions."""
    by_skill: dict[str, dict[str, Any]] = {}
    for run in skill_runs(rings):
        skill = by_skill.setdefault(
            run["skill"],
            {"skill": run["skill"], "paths": Counter(), "cwds": Counter(), "runs": 0, "found": {}},
        )
        skill["runs"] += 1
        if run["path"]:
            skill["paths"][run["path"]] += 1
        if run["cwd"]:
            skill["cwds"][run["cwd"]] += 1
        for rep in repeats_in(run):
            key = (rep["kind"], rep["target"])
            agg = skill["found"].setdefault(
                key,
                {
                    "kind": rep["kind"],
                    "target": rep["target"],
                    "sessions": set(),
                    "runs": 0,
                    "calls": 0,
                    "extra": 0,
                    "extra_bytes": 0,
                    "usd": 0.0,
                    "errors": Counter(),
                    "first": run["ts"],
                    "last": run["ts"],
                },
            )
            agg["sessions"].add(run["session"])
            agg["runs"] += 1
            agg["calls"] += rep["calls"]
            agg["extra"] += rep["extra"]
            agg["extra_bytes"] += rep["extra_bytes"]
            agg["usd"] += _usd(rep["extra_bytes"] / BYTES_PER_TOKEN, run["model"])
            agg["errors"].update(rep["errors"])
            agg["last"] = run["ts"]

    out: list[dict[str, Any]] = []
    for skill in by_skill.values():
        findings = []
        for agg in skill["found"].values():
            if agg["runs"] < min_sessions:  # separate requests, in one session or several
                continue
            findings.append(
                {
                    **agg,
                    "sessions": len(agg["sessions"]),
                    "session_ids": sorted(str(s) for s in agg["sessions"]),
                    "tokens": agg["extra_bytes"] / BYTES_PER_TOKEN,
                    "errors": [e for e, _ in agg["errors"].most_common(2)],
                    "first": day(agg["first"]),
                    "last": day(agg["last"]),
                }
            )
        if not findings:
            continue
        findings.sort(key=lambda f: (f["extra_bytes"], f["extra"]), reverse=True)
        out.append(
            {
                "skill": skill["skill"],
                "runs": skill["runs"],
                "path": skill["paths"].most_common(1)[0][0] if skill["paths"] else "",
                "cwd": skill["cwds"].most_common(1)[0][0] if skill["cwds"] else "",
                "findings": findings,
            }
        )
    out.sort(key=lambda s: sum(f["extra_bytes"] for f in s["findings"]), reverse=True)
    return out


def locate_skill(name: str, path: str, cwd: str) -> Path | None:
    if path and Path(path).expanduser().is_file():
        return Path(path).expanduser()
    roots = [Path(cwd)] if cwd else []
    roots.append(Path.home())
    for root in roots:
        for pattern in SKILL_GLOBS:
            candidate = root / pattern.replace("*", name, 1)
            if candidate.is_file():
                return candidate
    return None


def _block_lines(text: str) -> tuple[int, int] | None:
    lines = text.splitlines()
    try:
        start = lines.index(BLOCK_START)
        end = lines.index(BLOCK_END, start)
    except ValueError:
        return None
    return start, end


def covered(text: str, finding: dict[str, Any]) -> bool:
    """A line about this target is already in the skill's fixes block."""
    span = _block_lines(text)
    if span is None:
        return False
    lines = text.splitlines()[span[0] : span[1]]
    return any(f"`{finding['target']}`" in line for line in lines)


def with_fixes(text: str, new_lines: list[str]) -> str:
    """The skill text with these lines added to its fixes block, made if missing."""
    lines = text.splitlines()
    span = _block_lines(text)
    if span is not None:
        lines[span[1] : span[1]] = new_lines
        return "\n".join(lines) + "\n"
    tail: list[str] = []
    if lines and lines[-1].startswith("<!-- treering suggest "):
        tail = [lines.pop()]
    while lines and not lines[-1].strip():
        lines.pop()
    block = [
        "",
        BLOCK_HEADING,
        "",
        "TreeRing saw runs of this skill repeat these calls; each line says what it cost.",
        "",
        BLOCK_START,
        *new_lines,
        BLOCK_END,
    ]
    if tail:
        block.append("")
    return "\n".join(lines + block + tail) + "\n"


def _project_of(path: Path) -> Path | None:
    """The folder a skill belongs to: `<project>/.cursor/skills/<name>/SKILL.md` -> `<project>`."""
    if path.parent.parent.name != "skills":
        return None
    base = path.parents[2]
    return base.parent if base.name.startswith(".") else base


def patch_root(path: Path, cwd: str) -> Path:
    for root in (_project_of(path), Path(cwd) if cwd else None, Path.home()):
        if root is None:
            continue
        try:
            path.resolve().relative_to(root.resolve())
        except ValueError:
            continue
        return root
    return Path("/")


def unified(old: str, new: str, path: Path, root: Path) -> str:
    try:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        rel = path.as_posix().lstrip("/")
    return "".join(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"a/{rel}",
            tofile=f"b/{rel}",
        )
    )


def fix_suggestions(
    rings: list[Ring], min_sessions: int = FIX_MIN_SESSIONS
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for skill in find_fixes(rings, min_sessions):
        path = locate_skill(skill["skill"], skill["path"], skill["cwd"])
        text = path.read_text(encoding="utf-8") if path else ""
        findings = [f for f in skill["findings"] if not (text and covered(text, f))]
        if not findings:
            continue
        for f in findings:
            f["line"] = fix_line(f)
        key = skill["skill"] + "\n" + "\n".join(f"{f['kind']}:{f['target']}" for f in findings)
        suggestion: dict[str, Any] = {
            "id": "fix-" + hashlib.sha1(key.encode()).hexdigest()[:8],
            "kind": "fix",
            "name": skill["skill"],
            "target": str(path) if path else "",
            "runs": skill["runs"],
            "findings": findings,
            "tokens": sum(f["tokens"] for f in findings),
            "usd": sum(f["usd"] for f in findings),
        }
        if path:
            root = patch_root(path, skill["cwd"])
            new = with_fixes(text, [f["line"] for f in findings])
            suggestion |= {
                "draft": new,
                "base_sha": hashlib.sha256(text.encode()).hexdigest()[:16],
                "root": str(root),
                "diff": unified(text, new, path, root),
            }
        out.append(suggestion)
    return out
