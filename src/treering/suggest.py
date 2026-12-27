"""`treering suggest`: turn patterns that repeat across sessions into drafts a person can accept.

Phase 1 covers one kind of suggestion: a sequence of shell commands that the agent runs
in the same order in several sessions becomes a draft SKILL.md. See docs/suggest.md for
the detection rules, the thresholds and the later phases.
"""

from __future__ import annotations

import base64
import difflib
import hashlib
import json
import posixpath
import re
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

from treering.context import _file_sha, build_version_registry
from treering.policy import SHELL_TOOLS
from treering.ringlog import Ring
from treering.summary import _result_key, agent_of

MIN_SESSIONS = 3
MIN_STEPS = 2
MAX_STEPS = 8
DEFAULT_DAYS = 30
DEFAULT_LIMIT = 5
PROMPT_WIDTH = 80
PROMPTS_SHOWN = 3
SESSIONS_SHOWN = 5
UPDATE_OVERLAP = 0.5  # share of steps an old skill and a new sequence must have in common
MARKER_PREFIX = "<!-- treering suggest "

# Commands that only look around or set up the shell: they say nothing about a workflow.
NOISE = frozenset(
    {
        "ls", "pwd", "cd", "cat", "echo", "printf", "head", "tail", "less", "more", "grep",
        "rg", "find", "fd", "which", "type", "wc", "tree", "true", "false", "sleep", "clear",
        "date", "env", "printenv", "file", "stat", "du", "df", "bat", "nl", "sed", "awk",
        "sort", "uniq", "whoami", "hostname", "open", "export", "unset", "set", "source",
        ".", "mkdir", "touch", "break", "continue", "done", "do", "then", "fi", "else",
        "esac", "exit", "wait",
    }
)  # fmt: skip
NOISE_GIT = frozenset({"status", "diff", "log", "show", "branch", "rev-parse", "remote"})
# Everyday git an agent already does unasked: a sequence of only these is no skill.
PLAIN_GIT = NOISE_GIT | frozenset(
    {"add", "commit", "push", "pull", "fetch", "checkout", "switch", "stash", "restore",
     "reset", "merge", "rebase", "tag", "rm", "mv", "init", "clone", "cherry-pick"}
)  # fmt: skip
# A call that loops or branches is a one-off script, not a step to repeat as written.
CONTROL = frozenset({"for", "while", "until", "if", "case", "select", "function"})
# Pipe stages that only trim or filter what a person reads.
FILTERS = frozenset(
    {"head", "tail", "grep", "rg", "cut", "sort", "uniq", "wc", "sed", "awk", "tr", "less", "jq"}
)
RUNNERS = (
    ("uv", "run"), ("poetry", "run"), ("pipenv", "run"), ("pnpm", "exec"), ("npm", "run"),
    ("pnpm",), ("yarn",), ("npx",), ("bunx",), ("python", "-m"), ("python3", "-m"),
)  # fmt: skip
TWO_WORD_TOOLS = frozenset(
    {"git", "gh", "docker", "kubectl", "cargo", "go", "make", "npm", "terraform", "helm"}
)
SHELL_SUMMARY_LIMIT = 200  # hook.SUMMARY_LIMIT: the hook stores commands cut to this length

_MESSAGE = re.compile(r"""(\s(?:-[A-Za-z]*m|--message|--title|--body))\s+("[^"]*"|'[^']*')""")
_REDIRECT = re.compile(r"\s*(?:2>&1|[12]?>\s*/dev/null)")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_HEX = re.compile(r"\b[0-9a-f]{12,64}\b")
_SLUG_BAD = re.compile(r"[^a-z0-9-]+")


def _split_top(command: str, chain: bool) -> list[str]:
    """Split outside quotes: on `&&` and `;` when chain, else on single `|` (not `||`)."""
    if not ("&&" in command or ";" in command if chain else "|" in command):
        return [command.strip()] if command.strip() else []
    parts: list[str] = []
    buf: list[str] = []
    quote = ""
    i = 0
    while i < len(command):
        ch = command[i]
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif chain and (command.startswith("&&", i) or ch == ";"):
            parts.append("".join(buf))
            buf = []
            i += 2 if ch == "&" else 1
            continue
        elif not chain and ch == "|":
            if command.startswith("||", i):
                buf.append("||")
                i += 2
                continue
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


def split_chain(command: str) -> list[str]:
    """Split `a && b ; c` into its parts, leaving quoted text and `||` alone."""
    return _split_top(command, chain=True)


def _head(words: list[str]) -> str:
    """The command's name: `ruff` also for `.venv/bin/ruff` and `.venv\\Scripts\\ruff.exe`."""
    if not words:
        return ""
    return re.sub(
        r"\.(exe|cmd|bat)$", "", posixpath.basename(words[0].replace("\\", "/")), flags=re.I
    )


def normalize(command: str) -> str:
    """One step as it is matched across sessions: placeholders where runs naturally differ."""
    stages = _split_top(" ".join(command.split()), chain=False)
    while len(stages) > 1 and _head(stages[-1].split()) in FILTERS:
        stages.pop()
    step = " | ".join(stages)
    step = " ".join(_REDIRECT.sub("", step).split())
    step = _MESSAGE.sub(r"\1 <msg>", step)
    return _HEX.sub("<id>", step)


def is_noise(step: str) -> bool:
    words = step.split()
    while words and _ASSIGNMENT.match(words[0]):
        words = words[1:]
    if not words:
        return True  # only variable assignments
    head = _head(words)
    if head in NOISE:
        return True
    return head == "git" and len(words) > 1 and words[1] in NOISE_GIT


def steps_of(command: str) -> list[str]:
    """The workflow steps in one shell call; empty for heredocs, scripts and pure look-arounds."""
    return list(_steps_of(command))


@lru_cache(maxsize=1 << 16)  # each kind of suggestion asks for the steps of the same calls
def _steps_of(command: str) -> tuple[str, ...]:
    if "\n" in command.strip() or "<<" in command:
        return ()
    parts = split_chain(command)
    if any(_head(p.split()) in CONTROL for p in parts):
        return ()
    if len(command) >= SHELL_SUMMARY_LIMIT and parts:
        parts = parts[:-1]  # the stored command was cut: its last part is not whole
    return tuple(s for s in (normalize(p) for p in parts) if not is_noise(s))


def _tool_words(step: str) -> list[str]:
    words = step.split()
    for runner in RUNNERS:
        if tuple(words[: len(runner)]) == runner and len(words) > len(runner):
            words = words[len(runner) :]
            break
    else:
        if len(words) > 2 and words[1] == "-m" and re.fullmatch(r"python[0-9.]*", _head(words)):
            words = words[2:]  # .venv/bin/python -m pytest
    while words and words[0].startswith("-"):
        words = words[1:]  # runner flags such as `uv run --no-sync`
    return words


def skill_name(steps: list[str]) -> str:
    heads: list[str] = []
    for step in steps:
        words = _tool_words(step)
        if not words:
            continue
        tool = _head(words)
        sub = words[1] if len(words) > 1 and not words[1].startswith("-") else ""
        if tool in TWO_WORD_TOOLS and sub:
            # `git add`, `git commit` -> git-add-commit
            same_tool = any(h == tool or h.startswith(f"{tool}-") for h in heads)
            part = sub if same_tool else f"{tool}-{sub}"
        else:
            part = tool
        if part not in heads:
            heads.append(part)
    slug = _SLUG_BAD.sub("-", "-".join(heads[:3]).lower()).strip("-")
    return slug[:48].rstrip("-") or "repeated-steps"


def _suggestion_id(steps: list[str]) -> str:
    return "skill-" + hashlib.sha1("\n".join(steps).encode()).hexdigest()[:8]


def _session_steps(rings: list[Ring]) -> dict[str | None, dict[str, Any]]:
    """Per session, the ordered workflow steps with whether their call failed."""
    results: dict[tuple[Any, ...], deque[Ring]] = defaultdict(deque)
    for ring in rings:
        if ring.action.startswith("result:"):
            results[_result_key(ring)].append(ring)

    sessions: dict[str | None, dict[str, Any]] = {}
    for ring in rings:
        session = sessions.setdefault(
            ring.run_id,
            {"run": ring.run_id, "agent": agent_of(ring), "start": ring.ts, "steps": []},
        )
        session["end"] = ring.ts
        if ring.action == "prompt":
            session["_prompt"] = str(ring.payload.get("summary") or "")
            continue
        if not ring.action.startswith("tool:"):
            continue
        if ring.action.removeprefix("tool:").lower() not in SHELL_TOOLS:
            continue
        pending = results.get(_result_key(ring))
        result = pending.popleft() if pending else None
        failed = ring.payload.get("decision") == "deny" or (
            result is not None and result.payload.get("ok") is False
        )
        for step in steps_of(str(ring.payload.get("summary") or "")):
            steps = session["steps"]
            if steps and steps[-1]["step"] == step:
                # A retry of the same step: keep one, remember the latest outcome.
                steps[-1]["failed"] = failed
                continue
            steps.append(
                {
                    "step": step,
                    "failed": failed,
                    "ts": ring.ts,
                    "cwd": str(ring.payload.get("cwd") or ""),
                    "prompt": session.get("_prompt", ""),
                }
            )
    return sessions


def _windows(steps: list[dict[str, Any]]):
    n = len(steps)
    for length in range(MIN_STEPS, MAX_STEPS + 1):
        for start in range(0, n - length + 1):
            window = steps[start : start + length]
            key = tuple(s["step"] for s in window)
            if len(set(key)) >= MIN_STEPS:
                yield key, window


def _plain_git(steps: list[str]) -> bool:
    for step in steps:
        words = step.split()
        if len(words) < 2 or words[0] != "git" or words[1] not in PLAIN_GIT:
            return False
    return True


def find_sequences(
    rings: list[Ring], min_sessions: int = MIN_SESSIONS
) -> tuple[list[dict[str, Any]], int]:
    """Repeated step sequences and the number of sessions looked at."""
    sessions = _session_steps(rings)
    found: dict[tuple[str, ...], dict[str, Any]] = {}
    for session in sessions.values():
        seen_here: set[tuple[str, ...]] = set()
        for key, window in _windows(session["steps"]):
            entry = found.setdefault(
                key, {"steps": list(key), "sessions": {}, "occurrences": 0, "succeeded": 0}
            )
            entry["occurrences"] += 1
            if not any(s["failed"] for s in window):
                entry["succeeded"] += 1
            if key in seen_here:
                continue
            seen_here.add(key)
            entry["sessions"][session["run"]] = {
                "run": session["run"],
                "agent": session["agent"],
                "start": window[0]["ts"],
                "cwd": window[0]["cwd"],
                "prompt": window[0]["prompt"],
            }

    candidates = [
        e
        for e in found.values()
        if len(e["sessions"]) >= min_sessions and e["succeeded"] > 0 and not _plain_git(e["steps"])
    ]
    candidates.sort(
        key=lambda e: (len(e["sessions"]) * len(e["steps"]), e["occurrences"], len(e["steps"])),
        reverse=True,
    )
    kept: list[dict[str, Any]] = []
    covered: list[tuple[set[str | None], set[str]]] = []  # sessions and steps of each kept one
    for cand in candidates:
        runs = set(cand["sessions"])
        steps = set(cand["steps"])
        # The same habit seen through a shorter or shifted window: the kept one covers it.
        # A longer sequence seen in fewer sessions is a habit that grew, and stays.
        if any(
            k_runs >= runs and (steps <= k_steps or (len(k_runs) == len(runs) and steps & k_steps))
            for k_runs, k_steps in covered
        ):
            continue
        kept.append(cand)
        covered.append((runs, steps))
    return kept, len(sessions)


def _day(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts).astimezone().strftime("%Y-%m-%d")
    except ValueError:
        return ts[:10]


def _target(name: str, cwds: list[str]) -> tuple[str, str]:
    if len(cwds) == 1 and cwds[0]:
        return "project", (Path(cwds[0]) / ".claude" / "skills" / name / "SKILL.md").as_posix()
    return "user", f"~/.claude/skills/{name}/SKILL.md"


def render_skill(suggestion: dict[str, Any]) -> str:
    name = suggestion["name"]
    steps = suggestion["steps"]
    ev = suggestion["evidence"]
    order = ", then ".join(f"`{s}`" for s in steps)
    lines = [
        "---",
        f"name: {name}",
        f"description: Run {order}. TreeRing saw this sequence in {ev['session_count']} "
        "sessions; edit this line to say when to use it.",
        "---",
        "",
        f"# {name}",
        "",
        f"An agent ran these steps in this order in {ev['session_count']} sessions "
        f"between {ev['first']} and {ev['last']}.",
        "",
    ]
    lines += [f"{i}. `{step}`" for i, step in enumerate(steps, 1)]
    lines += [
        "",
        "Run them in order from the project root. Stop at the first step that fails and "
        "report its output instead of going on.",
    ]
    holes = [h for h in ("<msg>", "<id>") if any(h in s for s in steps)]
    if holes:
        named = " and ".join(f"`{h}`" for h in holes)
        lines += ["", f"Replace {named} with the values for this run."]
    if ev["prompts"]:
        lines += ["", "Asked for when the request was like:", ""]
        lines += [f"- {p}" for p in ev["prompts"]]
    lines.append("")
    body = "\n".join(lines) + "\n"
    meta = {"id": suggestion["id"], "steps": steps, "sha": _body_sha(body)}
    packed = base64.urlsafe_b64encode(json.dumps(meta).encode()).decode()
    marker = (
        f"{MARKER_PREFIX}{suggestion['id']}: {ev['session_count']} sessions, "
        f"{ev['occurrences']} runs, {ev['succeeded']} without a failed step; meta {packed} -->"
    )
    return body + marker + "\n"


def _body_sha(body: str) -> str:
    return hashlib.sha256(body.encode()).hexdigest()[:12]


def read_marker(text: str) -> dict[str, Any] | None:
    """What `render_skill` left at the end of a file it wrote, and whether a person edited it."""
    lines = text.splitlines(keepends=True)
    for i in range(len(lines) - 1, -1, -1):
        line = lines[i].strip()
        if not line.startswith(MARKER_PREFIX):
            continue
        m = re.search(r"; meta (\S+) -->$", line)
        if not m:
            return None
        try:
            meta = json.loads(base64.urlsafe_b64decode(m.group(1)))
        except ValueError:
            return None
        if not isinstance(meta, dict) or not isinstance(meta.get("steps"), list):
            return None
        body = "".join(lines[:i] + lines[i + 1 :])
        meta["edited"] = _body_sha(body) != meta.get("sha")
        return meta
    return None


def kept_skills(dirs: list[Path]) -> list[dict[str, Any]]:
    """SKILL.md files under these skills folders that `treering suggest` wrote."""
    found: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for folder in dirs:
        for path in sorted(folder.expanduser().glob("*/SKILL.md")):
            resolved = path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            meta = read_marker(text)
            if meta:
                found.append({"path": str(path), "name": path.parent.name, "text": text, **meta})
    return found


def _overlap(a: list[str], b: list[str]) -> float:
    sa, sb = set(a), set(b)
    return len(sa & sb) / len(sa | sb) if sa | sb else 0.0


def _version(registry: dict[tuple[str, str, str], str], name: str, path: str) -> tuple[str, str]:
    """(current, next) version labels as `insights` shows them; empty when unseen."""
    current = registry.get(("skill", name, _file_sha(Path(path))), "")
    if not current:
        return "", ""
    known = sum(1 for kind, n, _ in registry if kind == "skill" and n == name)
    return current, f"v{known + 1}"


def skill_suggestions(
    rings: list[Ring],
    registry: dict[tuple[str, str, str], str],
    min_sessions: int = MIN_SESSIONS,
    limit: int = DEFAULT_LIMIT,
    skill_dirs: list[Path] | None = None,
) -> tuple[list[dict[str, Any]], int, int]:
    """New skills from repeated command sequences, the number of kept skills that still match,
    and the number of sessions. Skills `suggest` wrote before are matched, not suggested
    again: unchanged ones are left out, changed ones come back as updates of the same file."""
    from treering.checkhook import check_kind

    sequences, session_total = find_sequences(rings, min_sessions)
    # Only tests and linters: a check hook does that better than a skill.
    sequences = [q for q in sequences if not all(check_kind(s) for s in q["steps"])]
    if skill_dirs is None:
        cwds = {s["cwd"] for seq in sequences for s in seq["sessions"].values() if s["cwd"]}
        skill_dirs = [Path(c) / ".claude" / "skills" for c in sorted(cwds)]
        skill_dirs.append(Path("~/.claude/skills"))
    kept = kept_skills(skill_dirs)
    out: list[dict[str, Any]] = []
    names: list[str] = []
    current = 0
    for seq in sequences:
        if limit and len(out) >= limit:
            break
        runs = sorted(seq["sessions"].values(), key=lambda s: s["start"])
        cwds = sorted({s["cwd"] for s in runs})
        prompts: list[str] = []
        for s in reversed(runs):
            text = " ".join(s["prompt"].split())[:PROMPT_WIDTH]
            if text and text not in prompts:
                prompts.append(text)
        same = next((k for k in kept if k["steps"] == seq["steps"]), None)
        if same is not None:
            # Still the habit as written. Left in `kept`: a grown variant may update it.
            current += 1
            continue
        old = max(
            (k for k in kept if _overlap(k["steps"], seq["steps"]) >= UPDATE_OVERLAP),
            key=lambda k: _overlap(k["steps"], seq["steps"]),
            default=None,
        )
        if old is not None:
            kept.remove(old)
            name, target = old["name"], old["path"]
            scope = (
                "user"
                if Path(target).parent.parent == Path("~/.claude/skills").expanduser()
                else "project"
            )
        else:
            name = skill_name(seq["steps"])
            if name in names:
                name = f"{name}-{sum(n.startswith(name) for n in names) + 1}"
            scope, target = _target(name, cwds)
            if Path(target).expanduser().exists():
                name = f"{name}-2"
                scope, target = _target(name, cwds)
        names.append(name)
        suggestion = {
            "id": _suggestion_id(seq["steps"]),
            "kind": "skill",
            "status": "update" if old else "new",
            "name": name,
            "steps": seq["steps"],
            "scope": scope,
            "target": target,
            "evidence": {
                "session_count": len(runs),
                "occurrences": seq["occurrences"],
                "succeeded": seq["succeeded"],
                "first": _day(runs[0]["start"]),
                "last": _day(runs[-1]["start"]),
                "cwds": cwds,
                "sessions": runs,
                "prompts": prompts[:PROMPTS_SHOWN],
            },
        }
        suggestion["draft"] = render_skill(suggestion)
        if old is not None:
            version, next_version = _version(registry, name, target)
            suggestion["existing"] = {
                "path": target,
                "steps": old["steps"],
                "edited": old["edited"],
                "version": version,
                "next_version": next_version,
            }
            suggestion["diff"] = "".join(
                difflib.unified_diff(
                    old["text"].splitlines(keepends=True),
                    suggestion["draft"].splitlines(keepends=True),
                    fromfile=f"{target} (now)",
                    tofile=f"{target} (suggested)",
                )
            )
        out.append(suggestion)
    return out, current, session_total


def state_file(log_path: str | Path) -> Path:
    """Where `--dismiss` remembers suggestions a person turned down: next to the log."""
    return Path(str(log_path) + ".suggest.json")


def dismissed(state: Path | None) -> set[str]:
    if state is None or not state.is_file():
        return set()
    try:
        data = json.loads(state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    return {str(x) for x in data.get("dismissed", [])} if isinstance(data, dict) else set()


def dismiss(state: Path, suggestion_id: str) -> None:
    """Remember a turned-down id; whatever else the file holds (what the terminal notice
    already announced) stays."""
    from treering.notice import load_state, save_state

    data = load_state(state)
    data["dismissed"] = sorted(dismissed(state) | {suggestion_id})
    save_state(state, data)


def suggest(
    rings: list[Ring],
    days: int = DEFAULT_DAYS,
    min_sessions: int = MIN_SESSIONS,
    limit: int = DEFAULT_LIMIT,
    skill_dirs: list[Path] | None = None,
    state: Path | None = None,
) -> dict[str, Any]:
    """Every suggestion from the log: fixes to skills in use first, then waits to move into
    a script, then check hooks, then rules from instructions a person keeps writing, then new
    skills. `limit` applies to each kind."""
    from treering.checkhook import hook_suggestions
    from treering.instructions import instruction_suggestions
    from treering.polls import poll_suggestions, recheck_suggestions
    from treering.skillfix import FIX_MIN_SESSIONS, fix_suggestions

    registry = build_version_registry(rings)
    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat() if days else ""
    rings = [r for r in rings if r.ts >= cutoff]
    fixes = fix_suggestions(rings, min(FIX_MIN_SESSIONS, min_sessions))
    polls = poll_suggestions(rings, limit) + recheck_suggestions(rings, limit)
    polls.sort(key=lambda s: s["usd"], reverse=True)
    hooks, hooks_kept = hook_suggestions(rings, min_sessions)
    skills, current, session_total = skill_suggestions(
        rings, registry, min_sessions, limit, skill_dirs
    )
    rules, asked_skills, instructions_kept = instruction_suggestions(
        rings, min_sessions, limit, skill_dirs
    )
    taken = {sk["id"] for sk in skills}
    asked_skills = [sk for sk in asked_skills if sk["id"] not in taken]
    cap = limit or None
    turned_down = dismissed(state)
    found = fixes[:cap] + polls + hooks[:cap] + rules[:cap] + skills + asked_skills[:cap]
    shown = [s for s in found if s["id"] not in turned_down]
    for s in shown:
        s["title"] = title(s)
    return {
        "days": days,
        "min_sessions": min_sessions,
        "already_kept": current,
        "hooks_kept": hooks_kept,
        "instructions_kept": instructions_kept,
        "dismissed": len(found) - len(shown),
        "sessions": session_total,
        "suggestions": shown,
    }


def title(s: dict[str, Any]) -> str:
    """One line for a notification or a sidebar card."""
    if s["kind"] == "fix":
        n = len(s["findings"])
        usd = f", ~${s['usd']:.2f} spent on them" if s["usd"] >= 0.01 else ""
        return f"Fix skill '{s['name']}': {n} costly repeat{'s' if n != 1 else ''}{usd}"
    if s["kind"] == "poll":
        from treering.polls import title as poll_title

        return poll_title(s)
    if s["kind"] == "hook":
        ev = s["evidence"]
        return f"Run checks once at Stop: the agent ran them {ev['runs']} times itself"
    if s["kind"] == "rule":
        n = s["evidence"]["session_count"]
        text = s["text"] if len(s["text"]) <= 48 else s["text"][:47] + "…"
        return f'Make it a rule: you wrote "{text}" in {n} sessions'
    if s.get("status") == "update":
        return f"Update skill '{s['name']}': the steps changed"
    if s.get("source") == "prompts":
        n = s["evidence"]["session_count"]
        return f"New skill '{s['name']}': steps you explained in {n} sessions"
    seen = s["evidence"]["session_count"]
    return f"New skill '{s['name']}': {len(s['steps'])} steps seen in {seen} sessions"


class Stale(Exception):
    """The file changed since the suggestion was made; make it again before applying."""


def apply_fix(suggestion: dict[str, Any]) -> Path:
    """Apply a fix's diff as shown, like `git apply`, to the skill as it was when the
    suggestion was made: it only adds lines, so a person's text stays as it is."""
    if suggestion["kind"] != "fix" or not suggestion.get("diff"):
        raise ValueError("only a skill fix with a file can be applied this way")
    path = Path(suggestion["target"])
    now = path.read_text(encoding="utf-8")
    if hashlib.sha256(now.encode()).hexdigest()[:16] != suggestion["base_sha"]:
        raise Stale(f"{path} changed since this suggestion was made")
    meta = read_marker(now)
    draft = suggestion["draft"]
    path.write_text(remark(draft) if meta and not meta["edited"] else draft, encoding="utf-8")
    return path


def _here(path: str) -> str:
    """The path relative to the current folder when it is under it."""
    try:
        return str(Path(path).resolve().relative_to(Path.cwd().resolve()))
    except (ValueError, OSError):
        return path


def apply_command(s: dict[str, Any]) -> str:
    show = f"treering suggest --show {s['id']} | git apply"
    try:
        here = Path(s["root"]).resolve() == Path.cwd().resolve()
    except OSError:
        here = False
    return show if here else f"cd {s['root']} && {show}"


def _fix_lines(s: dict[str, Any]) -> list[str]:
    cost = f"~{s['tokens'] / 1000:.1f}k tokens" if s["tokens"] >= 1000 else ""
    usd = f", ~${s['usd']:.2f}" if s["usd"] >= 0.01 else ""
    lines = [
        "",
        f"[{s['id']}] fix skill '{s['name']}'  {len(s['findings'])} repeat"
        f"{'s' if len(s['findings']) != 1 else ''} in {s['runs']} runs"
        f"{f' ({cost}{usd} spent on them)' if cost else ''}",
    ]
    for f in s["findings"]:
        what = {"reread": "read again", "rerun": "run again", "retry": "failed, run again"}
        lines.append(
            f"  {what[f['kind']]:<18} {f['target']}  {f['calls'] / f['runs']:.1f}x per run, "
            f"{f['sessions']} session{'s' if f['sessions'] != 1 else ''}, +{f['extra']} calls"
            + (f", ~{f['tokens'] / 1000:.1f}k tokens" if f["tokens"] >= 1000 else "")
        )
        for e in f["errors"][:1]:
            lines.append(f"  {'':<18} error: {e}")
    if s.get("diff"):
        lines.append(f"  changes:  {_here(s['target'])} (its 'Avoid repeats' section)")
        lines.append(f"  see it:   treering suggest --show {s['id']}")
        lines.append(f"  apply it: {apply_command(s)}")
    else:
        lines.append("  skill file not found: add these lines to it yourself")
    return lines


def _hook_lines(s: dict[str, Any]) -> list[str]:
    ev = s["evidence"]
    cost = f", ~{ev['tokens'] / 1000:.1f}k tokens of output" if ev["tokens"] >= 1000 else ""
    lines = [
        "",
        f"[{s['id']}] hook: run checks once at Stop in {ev['cwd']}",
        f"  the agent ran checks itself {ev['runs_per_session']:.1f}x per session "
        f"in {ev['sessions']} sessions ({ev['runs']} runs{cost})",
    ]
    lines += [f"  checks:  {step}" for step in ev["steps"]]
    lines += [
        f"  left out: {step} (pre-commit runs it at commit)" for step in ev.get("pre_commit", [])
    ]
    lines.append(
        f"  writes:  {_here(s['target'])}, turned on in {_here(s['settings_target'])}"
        " (CLAUDE.md rule shown)"
    )
    lines.append(
        f"  see it:  treering suggest --show {s['id']}   "
        f"keep it: treering suggest --accept {s['id']}"
    )
    return lines


def _instruction_lines(s: dict[str, Any]) -> list[str]:
    ev = s["evidence"]
    start = f", {ev['at_start']} in the first request" if ev["at_start"] else ""
    label = "rule" if s["kind"] == "rule" else f"skill '{s['name']}' from your requests"
    lines = ["", f"[{s['id']}] {label}  {ev['session_count']} sessions{start}"]
    lines += [f"  you wrote: {w}" for w in ev["wordings"]]
    if s["kind"] == "skill":
        lines += [f"  {i}. {step}" for i, step in enumerate(s["steps"], 1)]
    shown = ev["sessions"][-SESSIONS_SHOWN:]
    more = len(ev["sessions"]) - len(shown)
    seen = ", ".join(f"{str(x['run'] or '?')[:8]} ({_day(x['start'])})" for x in shown)
    lines.append(f"  seen in: {seen}{f' +{more} more' if more else ''}")
    lines.append(f"  writes:  {s['target']}")
    if s["kind"] == "rule":
        lines.append(f"  or:      a line in {s['claude_md']} (`--show` prints the diff)")
    lines.append(
        f"  see it:  treering suggest --show {s['id']}   "
        f"keep it: treering suggest --accept {s['id']}"
    )
    return lines


def render_suggestions(data: dict[str, Any]) -> str:
    found = data["suggestions"]
    span = f"last {data['days']} days" if data["days"] else "whole log"
    head = (
        f"treering suggest: {len(found)} suggestion{'s' if len(found) != 1 else ''} "
        f"from {data['sessions']} sessions ({span})"
    )
    if data.get("already_kept"):
        n = data["already_kept"]
        head += f"; {n} skill{'s' if n != 1 else ''} you kept still match{'' if n != 1 else 'es'}"
    if data.get("hooks_kept"):
        head += f"; check hook in place in {data['hooks_kept']} project(s)"
    if data.get("instructions_kept"):
        n = data["instructions_kept"]
        head += f"; {n} instruction{'s' if n != 1 else ''} you repeat already in a rule or skill"
    if data.get("imported_sessions"):
        head += f"; {data['imported_sessions']} of them from before TreeRing (`treering history`)"
    if not found:
        return (
            f"{head}\n\nNo costly repeat in a skill, no wait checked again and again, no check "
            "run again and again, and no command sequence or instruction in "
            f"{data['min_sessions']} or more sessions yet."
        )
    lines = [head]
    for s in found:
        if s["kind"] == "fix":
            lines += _fix_lines(s)
            continue
        if s["kind"] == "hook":
            lines += _hook_lines(s)
            continue
        if s["kind"] == "rule" or s.get("source") == "prompts":
            lines += _instruction_lines(s)
            continue
        if s["kind"] == "poll":
            from treering.polls import poll_lines

            lines += poll_lines(s)
            continue
        ev = s["evidence"]
        label = f"skill '{s['name']}'"
        if s.get("status") == "update":
            ex = s["existing"]
            versions = f" {ex['version']} -> {ex['next_version']}" if ex["version"] else ""
            label = f"update {label}{versions}"
        lines += [
            "",
            f"[{s['id']}] {label}  {ev['session_count']} sessions, "
            f"{ev['occurrences']} runs, {ev['succeeded']} ok",
        ]
        if s.get("status") == "update":
            old_steps = s["existing"]["steps"]
            for line in difflib.ndiff(old_steps, s["steps"]):
                if line[0] in "+- ":
                    lines.append(f"  {line[0]} {line[2:]}")
            if s["existing"]["edited"]:
                lines.append("  note:    edited by hand since TreeRing wrote it; shown as a diff")
        else:
            lines += [f"  {i}. {step}" for i, step in enumerate(s["steps"], 1)]
        shown = ev["sessions"][-SESSIONS_SHOWN:]
        more = len(ev["sessions"]) - len(shown)
        seen = ", ".join(f"{str(x['run'] or '?')[:8]} ({_day(x['start'])})" for x in shown)
        lines.append(f"  seen in: {seen}{f' +{more} more' if more else ''}")
        for p in ev["prompts"]:
            lines.append(f"  asked:   {p}")
        lines.append(f"  writes:  {s['target']}")
        lines.append(
            f"  see it:  treering suggest --show {s['id']}   "
            f"keep it: treering suggest --accept {s['id']}"
        )
    return "\n".join(lines)


def find_suggestion(data: dict[str, Any], suggestion_id: str) -> dict[str, Any] | None:
    matches = [s for s in data["suggestions"] if s["id"].startswith(suggestion_id)]
    return matches[0] if len(matches) == 1 else None


class HandEdited(Exception):
    """The skill to update was changed by a person; TreeRing does not overwrite it."""


def remark(text: str) -> str:
    """Refresh the marker of a file TreeRing wrote after TreeRing changed its body again."""
    lines = text.splitlines(keepends=True)
    for i in range(len(lines) - 1, -1, -1):
        line = lines[i].rstrip("\n")
        m = re.match(r"(.*; meta )(\S+)( -->)$", line)
        if not line.startswith(MARKER_PREFIX) or not m:
            continue
        meta = json.loads(base64.urlsafe_b64decode(m.group(2)))
        meta["sha"] = _body_sha("".join(lines[:i] + lines[i + 1 :]))
        packed = base64.urlsafe_b64encode(json.dumps(meta).encode()).decode()
        lines[i] = f"{m.group(1)}{packed}{m.group(3)}\n"
        return "".join(lines)
    return text


def accept(suggestion: dict[str, Any], to: str | None = None) -> Path:
    """Write a suggestion.

    - new skill: writes the draft, never over an existing file;
    - skill update or fix: rewrites the file only if TreeRing wrote it and nobody edited it
      since; a skill a person wrote or edited raises HandEdited (show the diff instead);
    - rule: writes a file of its own in `.claude/rules/`, never over an existing one; the
      CLAUDE.md line is only shown;
    - poll: writes a wait skill and its poll.sh beside it, never over an existing file;
    - hook: writes the hook script, never over an existing file, and turns it on in the
      project's `.claude/settings.local.json` (merged, backed up). The CLAUDE.md rule is only
      shown.
    """
    if suggestion["kind"] == "fix":
        path = Path(suggestion["target"]).expanduser()
        if not suggestion.get("diff"):
            raise HandEdited(f"no skill file found for '{suggestion['name']}'")
        meta = read_marker(path.read_text(encoding="utf-8"))
        if meta is None or meta["edited"]:
            raise HandEdited(f"{path} is a person's skill; apply the diff yourself")
        path.write_text(remark(suggestion["draft"]), encoding="utf-8")
        return path
    if suggestion["kind"] == "poll":
        from treering.polls import accept_poll

        return accept_poll(suggestion, to)
    if suggestion["kind"] == "hook":
        from treering.checkhook import turn_on

        path = Path(suggestion["target"])
        if path.exists():
            raise FileExistsError(f"{path} already exists; not overwriting it")
        root = Path(suggestion["root"])
        turn_on(root, check_only=True)  # a broken settings file stops it before any write
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(suggestion["draft"], encoding="utf-8")
        path.chmod(0o755)
        suggestion["turned_on"] = str(turn_on(root) or "")
        return path
    if suggestion["kind"] == "rule":
        path = Path(suggestion["target"]).expanduser()
        if path.exists():
            raise FileExistsError(f"{path} already exists; not overwriting it")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(suggestion["draft"], encoding="utf-8")
        return path
    if suggestion.get("status") == "update":
        path = Path(suggestion["existing"]["path"]).expanduser()
        if suggestion["existing"]["edited"]:
            raise HandEdited(f"{path} was edited by hand; apply the diff yourself")
        path.write_text(suggestion["draft"], encoding="utf-8")
        return path
    if to:
        path = Path(to).expanduser() / suggestion["name"] / "SKILL.md"
    else:
        path = Path(suggestion["target"]).expanduser()
    if path.exists():
        raise FileExistsError(f"{path} already exists; not overwriting it")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(suggestion["draft"], encoding="utf-8")
    return path
