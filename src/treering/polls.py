"""Poll loops: the agent runs the same look again and again while it waits for something.

`gh pr checks 12`, `tail -20 server.log`, `curl -s localhost:3000/health`: each run is a
small call, but each one is a whole model turn, and a turn reads the whole context again.
Ten looks at a CI run cost ten turns, often more than a dollar, for one line of news.

A script does the waiting instead: it runs the command, sleeps, runs it again until the
result changes (or succeeds, or stops saying "pending"), and prints only the end. The agent
calls it once. TreeRing finds the loops in the log, says what the extra turns cost, and
drafts a skill (`/wait-...`) with that script. See docs/suggest.md.

A streak is a poll when, in one session:

- the same command (or a read of the same file) runs POLL_MIN_RUNS times or more,
- nothing is edited between the runs, and at most MAX_BETWEEN other calls happen,
- each run follows the last within MAX_GAP_SECONDS,
- and it looks like waiting: the result changed along the way, the agent slept, or the
  runs were spaced out. A file read three times that never changed is a reread, not a poll.
"""

from __future__ import annotations

import hashlib
import re
import shlex
from collections import defaultdict, deque
from datetime import datetime
from pathlib import Path
from typing import Any

from treering.policy import SHELL_TOOLS, WRITE_TOOLS
from treering.ringlog import Ring
from treering.summary import FILE_READ_TOOLS, _result_key, agent_of

POLL_MIN_RUNS = 3
POLL_MIN_STREAKS = 2  # streaks of one command needed, unless one streak is long
POLL_LONG_STREAK = 5
MAX_BETWEEN = 3
MAX_GAP_SECONDS = 20 * 60
SPACED_SECONDS = 15  # a median gap this long is waiting, not a burst of retries
TURN_SLACK_MS = 2000
DEFAULT_EVERY = 15
DEFAULT_TIMEOUT = 540  # under Claude Code's 10-minute ceiling for one Bash call
TAIL_LINES = 40
SCRIPT_NAME = "poll.sh"
MARKER = "<!-- treering poll "
SHELL_SUMMARY_LIMIT = 200  # hook.SUMMARY_LIMIT
LOG_SUFFIXES = (".log", ".out", ".err", ".output", ".txt", ".jsonl")
LOG_DIRS = ("/tmp/", "/logs/", "/log/", "/tasks/")
RECHECK_MIN_REQUESTS = 3
CHECK_SCRIPT = "check.sh"

# Looks that are about the shell itself, never about something to wait for.
NOT_POLLS = frozenset({"ls", "pwd", "cd", "echo", "true", "false", "clear", "which", "type"})
# Words that mean "not done yet" in the output of commands people often wait on.
WHILE_PATTERNS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("gh", "pr", "checks"), "pending|queued|in_progress|waiting"),
    (("gh", "run", "view"), "in_progress|queued|waiting|pending"),
    (("gh", "run", "list"), "in_progress|queued|waiting|pending"),
    (("kubectl", "get"), "Pending|ContainerCreating|Init:|Terminating"),
    (("kubectl", "rollout", "status"), "Waiting"),
    (("docker", "ps"), "starting"),
)
_SLEEP = re.compile(r"^\s*sleep\s+[0-9.]+[smh]?\s*(?:&&|;)\s*")
_SLEEP_ONLY = re.compile(r"^\s*sleep\s+[0-9.]+[smh]?\s*$")
_NUMBER = re.compile(r"(?<![\w.-])\d{2,}(?![\w.])")
_HEX = re.compile(r"\b[0-9a-f]{12,64}\b")
_SLUG_BAD = re.compile(r"[^a-z0-9-]+")


def _ms(ts: str) -> float:
    try:
        return datetime.fromisoformat(ts).timestamp() * 1000
    except (TypeError, ValueError):
        return 0.0


def poll_command(tool: str, summary: str) -> str:
    """The command a script would run for this call, or "" when the call is no look."""
    summary = summary.strip()
    if not summary:
        return ""
    if tool in FILE_READ_TOOLS:
        if not _log_like(summary):
            return ""  # source files read again are rereads (`fix`), not waits
        return f"tail -n {TAIL_LINES} {shlex.quote(summary)}"
    if tool not in SHELL_TOOLS:
        return ""
    if _SLEEP_ONLY.match(summary):
        return ""
    command = summary
    while _SLEEP.match(command):
        command = _SLEEP.sub("", command, count=1)
    if "\n" not in command:
        command = " ".join(command.split())
    head = command.split()[0] if command.split() else ""
    if not command or ("\n" not in command and head in NOT_POLLS):
        return ""
    return command


def _log_like(path: str) -> bool:
    lowered = path.replace("\\", "/").lower()
    return lowered.endswith(LOG_SUFFIXES) or any(part in lowered for part in LOG_DIRS)


def _cut(summary: str) -> bool:
    """The hook kept only the start of this command: its text cannot be run as it is."""
    return len(summary) >= SHELL_SUMMARY_LIMIT or "<<" in summary


def identity(command: str, summary: str, input_hash: Any) -> str:
    """What makes two calls the same call. A command the hook cut is matched by the hash of
    its whole input, so two long commands that start alike are not taken for one."""
    if _cut(summary) and input_hash:
        return f"#{input_hash}"
    return command


def group_key(command: str) -> str:
    """The command as it is matched across sessions: PR numbers and ids are placeholders."""
    return _NUMBER.sub("<n>", _HEX.sub("<id>", command))


def _is_check(command: str) -> bool:
    from treering.checkhook import check_kind

    return bool(check_kind(command))


def _calls(rings: list[Ring]) -> dict[str | None, list[dict[str, Any]]]:
    """Per session, every tool call and prompt in order, with its result."""
    results: dict[tuple[Any, ...], deque[Ring]] = defaultdict(deque)
    for ring in rings:
        if ring.action.startswith("result:"):
            results[_result_key(ring)].append(ring)
    sessions: dict[str | None, list[dict[str, Any]]] = defaultdict(list)
    for ring in rings:
        if ring.action == "prompt":
            sessions[ring.run_id].append({"kind": "prompt", "ts": ring.ts, "ring": ring})
            continue
        if not ring.action.startswith("tool:"):
            continue
        if ring.payload.get("child_run") or ring.payload.get("agent_id"):
            continue  # a subagent's calls: its own context, priced apart
        pending = results.get(_result_key(ring))
        result = pending.popleft() if pending else None
        tool = ring.action.removeprefix("tool:").lower()
        summary = str(ring.payload.get("summary") or "")
        sessions[ring.run_id].append(
            {
                "kind": "edit" if tool in WRITE_TOOLS else "call",
                "tool": tool,
                "summary": summary,
                "command": (command := poll_command(tool, summary)),
                "ident": identity(command, summary, ring.payload.get("input_hash"))
                if command
                else "",
                "cut": bool(command) and _cut(summary),
                "sleeps": bool(_SLEEP.match(summary) or _SLEEP_ONLY.match(summary)),
                "ts": ring.ts,
                "done": result.ts if result else ring.ts,
                "ok": None if result is None else result.payload.get("ok") is not False,
                "bytes": int((result.payload.get("output_bytes") if result else 0) or 0),
                "cwd": str(ring.payload.get("cwd") or ""),
                "agent": agent_of(ring),
                "ring": ring,
            }
        )
    return sessions


def _looks_like_waiting(runs: list[dict[str, Any]], slept: bool) -> bool:
    if slept:
        return True
    if len({(r["ok"], r["bytes"]) for r in runs}) > 1:
        return True
    gaps = sorted(_ms(b["ts"]) - _ms(a["done"]) for a, b in zip(runs, runs[1:], strict=False))
    return bool(gaps) and gaps[len(gaps) // 2] >= SPACED_SECONDS * 1000


def _close(open_: dict[str, dict[str, Any]], command: str, out: list[dict[str, Any]]) -> None:
    streak = open_.pop(command)
    runs = streak["runs"]
    if len(runs) >= POLL_MIN_RUNS and _looks_like_waiting(runs, streak["slept"]):
        out.append(streak)


def find_streaks(rings: list[Ring]) -> list[dict[str, Any]]:
    """Every poll streak in the log, in the order it happened."""
    streaks: list[dict[str, Any]] = []
    for run, items in _calls(rings).items():
        open_: dict[str, dict[str, Any]] = {}

        def close(command: str, open_: dict[str, dict[str, Any]] = open_) -> None:
            _close(open_, command, streaks)

        for item in items:
            if item["kind"] == "edit":
                for command in list(open_):
                    close(command)
                continue
            if item["kind"] == "prompt":
                for streak in open_.values():
                    streak["prompts"] += 1
                continue
            command = item["ident"]
            for other in list(open_):
                if other == command:
                    continue
                streak = open_[other]
                if not item["sleeps"]:
                    streak["between"] += 1
                if streak["between"] > MAX_BETWEEN:
                    close(other)
            if item["sleeps"]:
                for streak in open_.values():
                    streak["slept"] = True
            if not command:
                continue
            streak = open_.get(command)
            gap = _ms(item["ts"]) - _ms(streak["runs"][-1]["done"]) if streak else 0.0
            if streak and gap > MAX_GAP_SECONDS * 1000:
                close(command)
                streak = None
            if streak is None:
                if _is_check(item["command"]):
                    continue  # tests and linters: a check hook, not a wait
                streak = open_[command] = {
                    "run": run,
                    "agent": item["agent"],
                    "cwd": item["cwd"],
                    "command": item["command"],
                    "cut": item["cut"],
                    "key": command if item["cut"] else group_key(command),
                    "tool": item["tool"],
                    "runs": [],
                    "between": 0,
                    "prompts": 0,
                    "slept": False,
                }
            streak["runs"].append(item)
            streak["between"] = 0
        for command in list(open_):
            close(command)
    streaks.sort(key=lambda s: s["runs"][0]["ts"])
    return streaks


def _turn_costs(run: str | None, agent: str) -> list[dict[str, Any]]:
    """The session's model turns with what each cost, when the agent records them."""
    from treering.cost import claude_turns, codex_turns, opencode_turns

    if agent == "claude-code":
        return [t for t in claude_turns(run)[0] if t.get("session") in (None, run)]
    if agent == "codex":
        return [t for t in codex_turns(run) if t.get("session") in (None, run)]
    if agent == "opencode":
        return [t for t in opencode_turns(run) if t.get("session") in (None, run)]
    return []


def _request_costs(rings: list[Ring], runs: set[str | None]) -> dict[str | None, list[Any]]:
    """Per session, (start ms, dollars, calls) of each request, as `summary` prices them."""
    from treering.summary import summarize

    out: dict[str | None, list[Any]] = {}
    picked = [r for r in rings if r.run_id in runs]
    if not picked:
        return out
    for session in summarize(picked, days=0, last=0, newest_first=False):
        out[session["run"]] = [
            (
                _ms(request["start"]),
                float((request.get("cost") or {}).get("usd") or 0.0),
                int(request.get("calls") or 0),
            )
            for request in session["requests"]
        ]
    return out


def _request_shares(rings: list[Ring], runs: set[str | None]) -> dict[str | None, list[Any]]:
    """Per session, (start ms, dollars per call) of each request: a fallback for agents that
    report cost per request only (Grok Build)."""
    return {
        run: [(start, usd / max(calls, 1)) for start, usd, calls in costs]
        for run, costs in _request_costs(rings, runs).items()
    }


def price_streaks(streaks: list[dict[str, Any]], rings: list[Ring]) -> None:
    """Each streak's `extra_usd`: the turns spent between one look and the next.

    The first look is needed; every later one cost the turns from the moment the previous
    result came back to the moment the agent asked for the next look (the turn that read
    the result and decided to look again, any person's "check again" in between). That is
    what a script saves. With no per-turn record, each extra look costs its share of the
    request: the request's cost over its calls."""
    turns: dict[str | None, list[dict[str, Any]]] = {}
    missing: set[str | None] = set()
    for streak in streaks:
        run = streak["run"]
        if run not in turns:
            turns[run] = _turn_costs(run, streak["agent"])
        if not turns[run]:
            missing.add(run)
    shares = _request_shares(rings, missing) if missing else {}
    for streak in streaks:
        runs = streak["runs"]
        mine = turns.get(streak["run"]) or []
        usd = 0.0
        exact = bool(mine)
        if mine:
            counted: set[int] = set()
            for before, after in zip(runs, runs[1:], strict=False):
                lo, hi = _ms(before["done"]), _ms(after["ts"]) + TURN_SLACK_MS
                for i, turn in enumerate(mine):
                    if lo < turn["ms"] <= hi and i not in counted:
                        counted.add(i)
                        usd += float(turn.get("usd") or 0.0)
            # The turn for the next look can be logged a moment before the call it made.
            if not counted:
                exact = False
        if not usd:
            starts = shares.get(streak["run"]) or []
            for call in runs[1:]:
                at = _ms(call["ts"])
                share = next((s for start, s in reversed(starts) if start <= at), 0.0)
                usd += share
            exact = False
        streak["extra_usd"] = usd
        streak["usd_from_turns"] = exact


def _while_pattern(command: str) -> str:
    words = command.split()
    for prefix, pattern in WHILE_PATTERNS:
        if tuple(words[: len(prefix)]) == prefix:
            return pattern
    return ""


def stop_rule(streaks: list[dict[str, Any]]) -> tuple[str, str]:
    """(poll.sh flags, plain words) for when the script should stop."""
    pattern = _while_pattern(streaks[0]["command"])
    if pattern:
        return f"--while {shlex.quote(pattern)}", f"while the output still says {pattern}"
    turned_ok = sum(
        1
        for s in streaks
        if any(r["ok"] is False for r in s["runs"][:-1]) and s["runs"][-1]["ok"] is True
    )
    if turned_ok * 2 >= len(streaks):
        return "--until-ok", "until the command succeeds"
    return "--until-change", "until the output or exit status changes"


def skill_name(command: str) -> str:
    words = [w for w in command.split() if not w.startswith("-")]
    if words and words[0] == "tail":
        stem = Path(words[-1].strip("'\"")).stem or "file"
        return f"wait-{_SLUG_BAD.sub('-', stem.lower()).strip('-')[:32] or 'file'}"
    picked: list[str] = []
    for word in words[:3]:
        if "/" in word or "<" in word or any(ch.isdigit() for ch in word) or "=" in word:
            break
        picked.append(Path(word).name)
    slug = _SLUG_BAD.sub("-", "-".join(picked).lower()).strip("-")
    return f"wait-{slug[:40].rstrip('-') or 'result'}"


def _target(name: str, cwds: list[str]) -> tuple[str, str]:
    if len(cwds) == 1 and cwds[0]:
        return "project", (Path(cwds[0]) / ".claude" / "skills" / name / "SKILL.md").as_posix()
    return "user", f"~/.claude/skills/{name}/SKILL.md"


def _script_path(target: str) -> str:
    return (Path(target).parent / SCRIPT_NAME).as_posix()


def _label(command: str, cut: bool) -> str:
    first = command.strip().splitlines()[0] if command.strip() else command
    if cut or first != command.strip() or len(first) > 60:
        return first[:60].rstrip() + "…"
    return first


def _money(usd: float) -> str:
    return f"~${usd:.2f}" if usd >= 0.01 else "under $0.01"


def poll_script() -> str:
    """The script every poll skill runs. Plain bash, no dependencies."""
    return f"""#!/usr/bin/env bash
# Written by `treering suggest`: run a command again and again, quietly, and print only the
# end. One agent call instead of one model turn per look.
#
#   poll.sh [--every SECONDS] [--timeout SECONDS] [--tail LINES]
#           [--until-change | --until-ok | --until REGEX | --while REGEX] -- COMMAND...
#
#   --until-change  stop when the output or exit status differs from the first run (default)
#   --until-ok      stop when the command exits 0
#   --until REGEX   stop when the output matches REGEX (extended grep)
#   --while REGEX   keep going while the output matches REGEX, stop when it does not
#
# Exits with the command's last exit status, or 124 when the timeout came first.
set -u
every={DEFAULT_EVERY}
timeout={DEFAULT_TIMEOUT}
tail_lines={TAIL_LINES}
mode=change
pattern=""
while [ $# -gt 0 ]; do
  case "$1" in
    --every) every="$2"; shift 2 ;;
    --timeout) timeout="$2"; shift 2 ;;
    --tail) tail_lines="$2"; shift 2 ;;
    --until-change) mode=change; shift ;;
    --until-ok) mode=ok; shift ;;
    --until) mode=until; pattern="$2"; shift 2 ;;
    --while) mode=while; pattern="$2"; shift 2 ;;
    --) shift; break ;;
    *) break ;;
  esac
done
if [ $# -eq 0 ]; then
  echo "poll.sh: no command given" >&2
  exit 2
fi
start=$(date +%s)
runs=0
first=""
first_status=""
while :; do
  out=$("$@" 2>&1)
  status=$?
  runs=$((runs + 1))
  if [ $runs -eq 1 ]; then
    first="$out"
    first_status=$status
  fi
  done_=0
  case "$mode" in
    change)
      if [ $runs -gt 1 ] && {{ [ "$out" != "$first" ] || [ "$status" != "$first_status" ]; }}; then
        done_=1
      fi ;;
    ok) [ $status -eq 0 ] && done_=1 ;;
    until) printf '%s\\n' "$out" | grep -Eq -- "$pattern" && done_=1 ;;
    while) printf '%s\\n' "$out" | grep -Eq -- "$pattern" || done_=1 ;;
  esac
  waited=$(( $(date +%s) - start ))
  if [ $done_ -eq 1 ]; then
    printf '%s\\n' "$out" | tail -n "$tail_lines"
    echo "[poll.sh] done after $runs runs, ${{waited}}s; exit $status"
    exit $status
  fi
  if [ $((waited + every)) -gt "$timeout" ]; then
    printf '%s\\n' "$out" | tail -n "$tail_lines"
    echo "[poll.sh] still waiting after $runs runs, ${{waited}}s; gave up (exit $status)"
    exit 124
  fi
  sleep "$every"
done
"""


def render_skill(s: dict[str, Any]) -> str:
    ev = s["evidence"]
    script = f".claude/skills/{s['name']}/{SCRIPT_NAME}"
    if s["scope"] == "user":
        script = f"~/.claude/skills/{s['name']}/{SCRIPT_NAME}"
    example = f"bash {script} {s['flags']} -- {s['example']}"
    lines = [
        "---",
        f"name: {s['name']}",
        f"description: Wait for `{s['label']}` to change in one call instead of running it again "
        "and again. Use whenever you would check it again: CI, a deploy, a server, a log.",
        "---",
        "",
        f"# {s['name']}",
        "",
        f"Do not run `{s['label']}` again and again to see if it is done. Each look is a whole "
        "turn that reads the conversation again. Run the script once; it looks, sleeps, looks "
        "again, and prints only the end.",
        "",
        "```bash",
        example,
        "```",
        "",
        f"- It stops {s['stop_words']}, or after {DEFAULT_TIMEOUT} s. Change that with "
        "`--until-change`, `--until-ok`, `--until REGEX` or `--while REGEX`.",
        f"- `--every` sets the seconds between looks ({DEFAULT_EVERY} by default) and "
        f"`--timeout` the limit; it prints the last {TAIL_LINES} lines (`--tail`).",
        "- Give the shell call a timeout above the script's (in Claude Code: 600000 ms), or "
        "run it in the background and read its output once.",
        "- Exit 124 means it was still waiting: say so and ask before waiting again.",
    ]
    if "<n>" in s["key"] or "<id>" in s["key"]:
        lines.append("- Put this run's number or id where the example has one.")
    if s["example"] == "<the whole command>":
        lines.append(
            f"- TreeRing kept only the start of the command (`{s['label']}`): put the whole "
            "command after `--`, or save it as a script and put that there."
        )
    lines += [
        "",
        f"TreeRing saw an agent look {ev['runs']} times in {ev['streaks']} waits "
        f"({ev['sessions']} session{'s' if ev['sessions'] != 1 else ''}, {ev['first']} to "
        f"{ev['last']}); the {ev['extra']} extra looks cost {_money(ev['usd'])}.",
        "",
        f"{MARKER}{s['id']} -->",
        "",
    ]
    return "\n".join(lines)


def _day(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts).astimezone().strftime("%Y-%m-%d")
    except ValueError:
        return ts[:10]


def poll_suggestions(rings: list[Ring], limit: int = 5) -> list[dict[str, Any]]:
    """A wait skill for each command the agent kept polling, costliest first."""
    streaks = find_streaks(rings)
    if not streaks:
        return []
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for streak in streaks:
        groups[streak["key"]].append(streak)
    picked = {
        key: group
        for key, group in groups.items()
        if len(group) >= POLL_MIN_STREAKS or any(len(s["runs"]) >= POLL_LONG_STREAK for s in group)
    }
    price_streaks([s for g in picked.values() for s in g], rings)
    out: list[dict[str, Any]] = []
    names: list[str] = []
    for key, group in picked.items():
        cwds = sorted({s["cwd"] for s in group if s["cwd"]})
        name = skill_name(key)
        if name in names:
            name = f"{name}-{names.count(name) + 1}"
        names.append(name)
        scope, target = _target(name, cwds)
        if Path(target).expanduser().exists():
            continue  # kept already: the agent did not use it, but a second copy will not help
        flags, words = stop_rule(group)
        runs = sum(len(s["runs"]) for s in group)
        extra = runs - len(group)
        usd = sum(s["extra_usd"] for s in group)
        longest = max(group, key=lambda s: len(s["runs"]))
        suggestion: dict[str, Any] = {
            "id": "poll-" + hashlib.sha1(key.encode()).hexdigest()[:8],
            "kind": "poll",
            "name": name,
            "key": key,
            "label": _label(longest["command"], True) if longest["cut"] else _label(key, False),
            "example": "<the whole command>" if longest["cut"] else longest["command"],
            "flags": flags,
            "stop_words": words,
            "scope": scope,
            "target": target,
            "script_target": _script_path(target),
            "usd": usd,
            "evidence": {
                "streaks": len(group),
                "runs": runs,
                "extra": extra,
                "longest": len(longest["runs"]),
                "sessions": len({s["run"] for s in group}),
                "asked_again": sum(s["prompts"] for s in group),
                "usd": usd,
                "exact": all(s["usd_from_turns"] for s in group),
                "first": _day(group[0]["runs"][0]["ts"]),
                "last": _day(group[-1]["runs"][-1]["ts"]),
                "cwds": cwds,
                "waits": [
                    {
                        "run": s["run"],
                        "agent": s["agent"],
                        "start": s["runs"][0]["ts"],
                        "runs": len(s["runs"]),
                        "usd": s["extra_usd"],
                        "command": s["command"],
                    }
                    for s in group
                ],
            },
        }
        suggestion["draft"] = render_skill(suggestion)
        suggestion["script"] = poll_script()
        suggestion["mode"] = "wait"
        out.append(suggestion)
    out.sort(key=lambda s: (s["usd"], s["evidence"]["extra"]), reverse=True)
    return out[:limit] if limit else out


def accept_poll(suggestion: dict[str, Any], to: str | None = None) -> Path:
    """Write the skill and its script, never over a file that is there."""
    if to:
        path = Path(to).expanduser() / suggestion["name"] / "SKILL.md"
    else:
        path = Path(suggestion["target"]).expanduser()
    script = path.parent / (CHECK_SCRIPT if suggestion.get("mode") == "recheck" else SCRIPT_NAME)
    for p in (path, script):
        if p.exists():
            raise FileExistsError(f"{p} already exists; not overwriting it")
    path.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(suggestion["script"], encoding="utf-8")
    script.chmod(0o755)
    path.write_text(suggestion["draft"], encoding="utf-8")
    return path


def poll_lines(s: dict[str, Any]) -> list[str]:
    if s.get("mode") == "recheck":
        return recheck_lines(s)
    ev = s["evidence"]
    how = "" if ev["exact"] else " (estimated)"
    asked = f", {ev['asked_again']} times you asked again" if ev["asked_again"] else ""
    lines = [
        "",
        f"[{s['id']}] wait in a script: `{s['label']}`  {ev['runs']} looks in {ev['streaks']} "
        f"waits, {ev['extra']} extra turns, {_money(ev['usd'])}{how}{asked}",
        f"  longest: {ev['longest']} looks in a row; a script waits {s['stop_words']}",
        f"  run as:  bash {_script_path(s['target'])} {s['flags']} -- {s['example']}",
        f"  writes:  {s['target']} and {SCRIPT_NAME} beside it (use it as /{s['name']})",
        f"  see it:  treering suggest --show {s['id']}   "
        f"keep it: treering suggest --accept {s['id']}",
    ]
    return lines


def title(s: dict[str, Any]) -> str:
    ev = s["evidence"]
    if s.get("mode") == "recheck":
        usd = f", {_money(ev['usd'])}" if ev["usd"] >= 0.01 else ""
        return f"Save a check you keep asking for: run {ev['requests']} times in one session{usd}"
    usd = f", {_money(ev['usd'])}" if ev["usd"] >= 0.01 else ""
    return (
        f"Wait in one call: `{s['label']}` was checked {ev['runs']} times "
        f"({ev['extra']} extra turns{usd})"
    )


# --- Checks a person asks for again and again -------------------------------------------


def _is_plain(command: str) -> bool:
    from treering.suggest import PLAIN_GIT, is_noise

    first = command.strip().splitlines()[0] if command.strip() else ""
    words = first.split()
    if len(words) > 1 and words[0] == "git" and words[1] in PLAIN_GIT:
        return True
    return "\n" not in command.strip() and is_noise(first)


def find_rechecks(rings: list[Ring]) -> list[dict[str, Any]]:
    """Calls run again in RECHECK_MIN_REQUESTS or more requests of one session: a person
    asking "check it again" and the agent writing the same commands out each time."""
    found: list[dict[str, Any]] = []
    for run, items in _calls(rings).items():
        requests: list[dict[str, Any]] = []
        current: dict[str, Any] | None = None
        for item in items:
            if item["kind"] == "prompt" or current is None:
                prompt = item["ring"].payload.get("summary") if item["kind"] == "prompt" else ""
                current = {
                    "start": item["ts"],
                    "prompt": str(prompt or ""),
                    "calls": {},
                    "edits": False,
                }
                requests.append(current)
                if item["kind"] == "prompt":
                    continue
            if item["kind"] == "edit":
                current["edits"] = True
            if item["kind"] != "call" or item["tool"] not in SHELL_TOOLS or not item["ident"]:
                continue
            if _is_check(item["command"]) or _is_plain(item["command"]):
                continue
            current["calls"].setdefault(item["ident"], item)
        requests = [r for r in requests if not r["edits"]]  # a check only looks
        counts: dict[str, int] = defaultdict(int)
        for request in requests:
            for ident in request["calls"]:
                counts[ident] += 1
        used: set[str] = set()
        for anchor, n in sorted(counts.items(), key=lambda kv: -kv[1]):
            if n < RECHECK_MIN_REQUESTS:
                break
            if anchor in used:
                continue
            mine = [r for r in requests if anchor in r["calls"]]
            members = [
                ident
                for ident, count in counts.items()
                if count >= RECHECK_MIN_REQUESTS
                and ident not in used
                and sum(ident in r["calls"] for r in mine) >= RECHECK_MIN_REQUESTS
            ]
            used.update(members)
            latest = mine[-1]["calls"]
            order = [i for i in latest if i in members] + [i for i in members if i not in latest]
            sample = {
                i: next(r["calls"][i] for r in reversed(mine) if i in r["calls"]) for i in order
            }
            found.append(
                {
                    "run": run,
                    "agent": sample[anchor]["agent"],
                    "cwd": sample[anchor]["cwd"],
                    "requests": mine,
                    "calls": [sample[i] for i in order],
                    "key": "\n".join(order),
                }
            )
    return found


def _heads(command: str) -> list[str]:
    from treering.suggest import CONTROL, NOISE, _head, split_chain

    heads: list[str] = []
    for line in command.splitlines():
        for part in split_chain(line):
            words = [w for w in part.split() if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w)]
            head = _head(words)
            if head and head not in NOISE and head not in CONTROL and head.isidentifier():
                heads.append(head)
    return heads


def recheck_name(calls: list[dict[str, Any]]) -> str:
    heads: list[str] = []
    for call in calls:
        for head in _heads(call["command"]):
            if head not in heads:
                heads.append(head)
    slug = _SLUG_BAD.sub("-", "-".join(heads[:3]).lower()).strip("-")
    return f"check-{slug[:40].rstrip('-') or 'status'}"


def check_script(calls: list[dict[str, Any]]) -> str:
    """The saved checks: the commands themselves when the log has them whole, else a stub
    the agent fills in the first time it uses the skill."""
    head = [
        "#!/usr/bin/env bash",
        "# Written by `treering suggest`: checks that were asked for again and again.",
        "# Keep them read-only; this runs every time someone asks to check again.",
    ]
    if not any(c["cut"] for c in calls):
        return "\n".join([*head, "set -u", "", *(c["command"] for c in calls), ""])
    seen = [f"#   {_label(c['command'], c['cut'])}" for c in calls]
    return "\n".join(
        [
            *head,
            "# TODO: TreeRing logged only the start of each command; put the whole commands",
            "# here (the agent does it the first time it uses the skill). They began:",
            *seen,
            'echo "check.sh has no checks yet: write them in first" >&2',
            "exit 3",
            "",
        ]
    )


def render_check_skill(s: dict[str, Any]) -> str:
    ev = s["evidence"]
    script = f".claude/skills/{s['name']}/{CHECK_SCRIPT}"
    if s["scope"] == "user":
        script = f"~/.claude/skills/{s['name']}/{CHECK_SCRIPT}"
    asked = "; ".join(f'"{p}"' for p in ev["prompts"])
    lines = [
        "---",
        f"name: {s['name']}",
        f"description: Run the saved checks when asked to check this again"
        f"{f' (asked like {asked})' if asked else ''}. One call instead of writing the same "
        "commands out again.",
        "---",
        "",
        f"# {s['name']}",
        "",
        f"These checks were asked for {ev['requests']} times in one session ({ev['first']} to "
        f"{ev['last']}). Each time the agent wrote the same {len(s['calls'])} command"
        f"{'s' if len(s['calls']) != 1 else ''} out again and read every result; the repeats "
        f"cost {_money(ev['usd'])}.",
        "",
        "When asked to check again:",
        "",
        f"1. Run `bash {script}` once and answer from its output.",
    ]
    if s["stub"]:
        lines.append(
            f"2. If `{CHECK_SCRIPT}` still says TODO, first write into it the commands you are "
            "about to run (they began like the lines below), keep them read-only, then run it. "
            "Only the first time."
        )
    lines += ["", "The checks, as TreeRing logged them:", ""]
    lines += [f"- `{c}`" for c in s["calls"]]
    lines += ["", f"{MARKER}{s['id']} -->", ""]
    return "\n".join(lines)


def recheck_suggestions(rings: list[Ring], limit: int = 5) -> list[dict[str, Any]]:
    rechecks = find_rechecks(rings)
    if not rechecks:
        return []
    costs = _request_costs(rings, {r["run"] for r in rechecks})
    out: list[dict[str, Any]] = []
    names: list[str] = []
    for found in rechecks:
        starts = costs.get(found["run"]) or []
        usd = 0.0
        for request in found["requests"][1:]:
            at = _ms(request["start"])
            usd += next((u for start, u, _ in reversed(starts) if start <= at + 1), 0.0)
        name = recheck_name(found["calls"])
        if name in names:
            name = f"{name}-{names.count(name) + 1}"
        names.append(name)
        scope, target = _target(name, [found["cwd"]] if found["cwd"] else [])
        if Path(target).expanduser().exists():
            continue
        prompts: list[str] = []
        for request in reversed(found["requests"]):
            text = " ".join(request["prompt"].split())[:80]
            if text and text not in prompts:
                prompts.append(text)
        stub = any(c["cut"] for c in found["calls"])
        suggestion: dict[str, Any] = {
            "id": "recheck-" + hashlib.sha1(found["key"].encode()).hexdigest()[:8],
            "kind": "poll",
            "mode": "recheck",
            "name": name,
            "label": _label(found["calls"][0]["command"], found["calls"][0]["cut"]),
            "calls": [_label(c["command"], c["cut"]) for c in found["calls"]],
            "stub": stub,
            "scope": scope,
            "target": target,
            "script_target": (Path(target).parent / CHECK_SCRIPT).as_posix(),
            "usd": usd,
            "evidence": {
                "requests": len(found["requests"]),
                "extra": len(found["requests"]) - 1,
                "sessions": 1,
                "run": found["run"],
                "agent": found["agent"],
                "usd": usd,
                "exact": False,
                "first": _day(found["requests"][0]["start"]),
                "last": _day(found["requests"][-1]["start"]),
                "prompts": prompts[:3],
                "cwds": [found["cwd"]] if found["cwd"] else [],
            },
        }
        suggestion["draft"] = render_check_skill(suggestion)
        suggestion["script"] = check_script(found["calls"])
        out.append(suggestion)
    out.sort(key=lambda s: (s["usd"], s["evidence"]["extra"]), reverse=True)
    return out[:limit] if limit else out


def recheck_lines(s: dict[str, Any]) -> list[str]:
    ev = s["evidence"]
    lines = [
        "",
        f"[{s['id']}] save a check you keep asking for: {ev['requests']} requests in one "
        f"session ran the same {len(s['calls'])} call{'s' if len(s['calls']) != 1 else ''}, "
        f"{_money(ev['usd'])} (estimated) for the {ev['extra']} repeats",
    ]
    lines += [f"  check:   {c}" for c in s["calls"]]
    lines += [f"  asked:   {p}" for p in ev["prompts"]]
    note = " (a stub the agent fills in once)" if s["stub"] else ""
    lines += [
        f"  writes:  {s['target']} and {CHECK_SCRIPT}{note} (use it as /{s['name']})",
        f"  see it:  treering suggest --show {s['id']}   "
        f"keep it: treering suggest --accept {s['id']}",
    ]
    return lines
