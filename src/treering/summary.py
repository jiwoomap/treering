"""`treering summary`: per request, what the agent read, changed, ran, tripped and wasted."""

from __future__ import annotations

import ntpath
import posixpath
import re
import shlex
from collections import Counter, defaultdict, deque
from datetime import UTC, datetime, timedelta
from typing import Any

from treering.context import (
    build_version_registry,
    format_context_line,
    request_contexts,
    session_context,
)
from treering.cost import (
    BIG_CONTEXT_TOKENS,
    _ms,
    claude_prompts,
    cursor_effort,
    effort_from_model,
    money,
    opencode_prompts,
    price_sessions,
)
from treering.hook import PATCH_JOIN, clean_prompt, clean_tool_summary
from treering.policy import READ_TOOLS, SHELL_TOOLS, WRITE_TOOLS
from treering.ringlog import RUN_ID, TS, Ring

SHOWN = 3
RAN_WIDTH = 90
STORED_PROMPT_LIMIT = 200
NO_PROMPT = "(earlier request, not recorded)"
REPEATS = 3
FAILURE_STREAK = 3
BIG_OUTPUT_BYTES = 50_000
MANY_CALLS = 40
MANY_SUBAGENTS = 3
SLOW_SECONDS = 60
WASTE_SHOWN = 5
COMMAND_WIDTH = 40
_CLAUDE_PROMPT_SLACK_MS = 10_000
_ENVELOPE_PREFIXES = ("<wake", "<relay", "<task-notification", '@"')
FILE_READ_TOOLS = frozenset({"read", "view", "notebookread"})
FILE_EDIT_TOOLS = frozenset({"write", "edit", "multiedit", "notebookedit", "delete"})
_MORE_FILES = re.compile(r"\+\d+ more")
_ENVELOPE_TAGS = ("<command-name>", "<system-reminder>", "<local-command-caveat>")


def agent_of(ring: Ring) -> str:
    if ring.module == "claude-code" and str(ring.run_id or "").startswith("ses_"):
        return "opencode"
    if ring.module == "cursor":
        return "grok-build"
    return ring.module


def session_agent(rings: list[Ring]) -> str:
    """The agent of one session. Codex running a hook written for Claude Code was once logged
    as Claude Code, so a session with any Codex ring is Codex's from its start."""
    return "codex" if any(r.module == "codex" for r in rings) else agent_of(rings[0])


def _needs_prompt_cleanup(text: str) -> bool:
    stripped = text.lstrip()
    return stripped.startswith(_ENVELOPE_PREFIXES) or any(tag in stripped for tag in _ENVELOPE_TAGS)


def _match_transcript_prompt(
    ts_ms: float, stored_summary: str, prompts: list[tuple[float, str]]
) -> str | None:
    nearby = [
        (abs(ms - ts_ms), raw) for ms, raw in prompts if abs(ms - ts_ms) <= _CLAUDE_PROMPT_SLACK_MS
    ]
    if not nearby:
        return None
    prefix = stored_summary[:32]
    same = [(gap, raw) for gap, raw in nearby if prefix and raw.startswith(prefix)]
    pool = same or nearby
    return min(pool, key=lambda item: item[0])[1]


def with_stored_requests(rings: list[Ring]) -> list[Ring]:
    by_run: dict[str | None, list[Ring]] = defaultdict(list)
    for ring in rings:
        by_run[ring.run_id].append(ring)

    claude_cache: dict[str | None, list[tuple[float, str]]] = {}
    cleaned: list[Ring] = []
    changed = False
    for ring in rings:
        summary = ring.payload.get("summary")
        if isinstance(summary, str) and summary:
            if ring.action == "prompt" and _needs_prompt_cleanup(summary):
                raw = summary
                if agent_of(ring) == "claude-code":
                    if ring.run_id not in claude_cache:
                        claude_cache[ring.run_id] = claude_prompts(ring.run_id)
                    matched = _match_transcript_prompt(
                        _ms(ring.ts), summary, claude_cache[ring.run_id]
                    )
                    if matched:
                        raw = matched
                new_summary = clean_prompt(raw)[:STORED_PROMPT_LIMIT]
                if new_summary != summary:
                    ring = Ring(
                        ring.seq,
                        ring.hash,
                        ring.prev_hash,
                        ring.payload | {"summary": new_summary},
                        ring.seal,
                    )
                    changed = True
            elif ring.action.startswith(("tool:", "result:")) and summary.lstrip().startswith(
                ("{", "[")
            ):
                new_summary = clean_tool_summary(summary)
                if new_summary != summary:
                    ring = Ring(
                        ring.seq,
                        ring.hash,
                        ring.prev_hash,
                        ring.payload | {"summary": new_summary},
                        ring.seal,
                    )
                    changed = True
        cleaned.append(ring)

    extra: list[Ring] = []
    for run, group in by_run.items():
        if agent_of(group[0]) != "opencode" or any(r.action == "prompt" for r in group):
            continue
        prompts = opencode_prompts(run)
        began = _ms(group[0].ts)
        kept = [p for p in prompts if p[0] <= began][-1:] + [p for p in prompts if p[0] > began]
        for created, text in kept:
            payload = {
                TS: datetime.fromtimestamp(created / 1000, UTC).isoformat(),
                RUN_ID: run,
                "module": "opencode",
                "action": "prompt",
                "summary": text[:STORED_PROMPT_LIMIT],
                "stored": True,
            }
            extra.append(Ring(-1, "", "", payload, None))
    if not extra:
        return cleaned if changed else rings
    return sorted(cleaned + extra, key=lambda ring: _ms(ring.ts))


def _result_key(ring: Ring) -> tuple[Any, ...]:
    p = ring.payload
    tool = ring.action.split(":", 1)[1]
    return (ring.run_id, p.get("tool_use_id") or (tool, p.get("input_hash")))


def _new_request(prompt: str | None, ts: str) -> dict[str, Any]:
    return {
        "prompt": prompt,
        "start": ts,
        "end": ts,
        "calls": 0,
        "read": [],
        "edited": [],
        "ran": [],
        "subagents": 0,
        "flagged": [],
        "waste": [],
        "models": [],
        "main_model": "",
        "effort": "",
        "switched": False,
        "sub_models": {},
        "_calls": [],
        "_subagents": set(),
        "_model": "",
        "_effort": "",
        "_usage": [],
    }


def _add_unique(items: list[str], value: str) -> None:
    if value and value not in items:
        items.append(value)


def _seconds(call: Ring, result: Ring | None) -> float | None:
    if result is None:
        return None
    reported = result.payload.get("duration_ms")
    if isinstance(reported, int | float):
        return reported / 1000
    try:
        gap = datetime.fromisoformat(result.ts) - datetime.fromisoformat(call.ts)
    except ValueError:
        return None
    return gap.total_seconds()


def _add_call(request: dict[str, Any], ring: Ring, result: Ring | None) -> None:
    p = ring.payload
    tool = ring.action.removeprefix("tool:")
    summary = str(p.get("summary", ""))
    ok = result.payload.get("ok") if result else None
    kind = tool.lower()
    request["calls"] += 1
    request["_calls"].append(
        {
            "kind": "read" if kind in READ_TOOLS else "shell" if kind in SHELL_TOOLS else "other",
            "tool": kind,
            "cwd": str(p.get("cwd") or ""),
            "summary": summary,
            "same": p.get("input_hash") or summary,
            "ok": ok,
            "bytes": result.payload.get("output_bytes") if result else None,
            "in_bytes": p.get("input_bytes"),
            "seconds": _seconds(ring, result),
            "model": str(p.get("model") or ""),
            "effort": str(p.get("effort") or ""),
            "sub": str(p.get("child_run") or p.get("agent_id") or ""),
            "ts": ring.ts,
            "done": result.ts if result else None,
            "use": str(p.get("tool_use_id") or ""),
        }
    )
    if kind in READ_TOOLS:
        _add_unique(request["read"], summary)
    elif kind == "apply_patch":
        for path in patched_files(summary) or [summary]:
            _add_unique(request["edited"], path)
    elif kind in WRITE_TOOLS:
        _add_unique(request["edited"], summary)
    elif kind in SHELL_TOOLS:
        run = next((r for r in request["ran"] if r["command"] == summary), None)
        if run is None:
            run = {"command": summary, "count": 0, "results": []}
            request["ran"].append(run)
        run["count"] += 1
        if ok is not None:
            run["results"].append("ok" if ok else "failed")
    if p.get("rule"):
        would = p.get("would")
        outcome = f"would {would}" if would else str(p.get("decision"))
        request["flagged"].append(
            {"rule": p["rule"], "outcome": outcome, "tool": tool, "summary": summary}
        )


def _size(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f} MB"
    return f"{round(count / 1000)} KB"


def _short(command: str) -> str:
    command = command.replace("\n", " ")
    if len(command) > COMMAND_WIDTH:
        command = command[: COMMAND_WIDTH - 1] + "…"
    return f"`{command}`"


def find_waste(request: dict[str, Any]) -> list[str]:
    calls = request["_calls"]
    waste: list[str] = []
    context = (request.get("cost") or {}).get("context") or 0
    if context >= BIG_CONTEXT_TOKENS:
        waste.append(f"every turn re-reads {round(context / 1000)}k tokens of context")
    shown = {c["same"]: c["summary"] for c in calls}
    for kind, phrase in (("read", "{} read {} times"), ("shell", "{} run {} times")):
        repeats = Counter(c["same"] for c in calls if c["kind"] == kind and c["summary"])
        for same, n in repeats.most_common():
            if n >= REPEATS:
                name = shown[same] if kind == "read" else _short(shown[same])
                waste.append(phrase.format(name, n))

    streak = longest = 0
    for call in calls:
        streak = streak + 1 if call["ok"] is False else 0
        longest = max(longest, streak)
    if longest >= FAILURE_STREAK:
        waste.append(f"{longest} failed calls in a row")

    big = [c for c in calls if isinstance(c["bytes"], int) and c["bytes"] >= BIG_OUTPUT_BYTES]
    for call in sorted(big, key=lambda c: -c["bytes"])[:2]:
        waste.append(f"{_short(call['summary'])} returned {_size(call['bytes'])}")
    slow = [c for c in calls if c["seconds"] is not None and c["seconds"] >= SLOW_SECONDS]
    for call in sorted(slow, key=lambda c: -c["seconds"])[:1]:
        waste.append(f"{_short(call['summary'])} took {round(call['seconds'])} s")
    if request["prompt"] is not None and request["calls"] >= MANY_CALLS:
        waste.append(f"{request['calls']} calls for one request")
    if request["subagents"] >= MANY_SUBAGENTS:
        waste.append(f"{request['subagents']} subagents")
    return waste[:WASTE_SHOWN]


def _windows_path(path: str) -> bool:
    return "\\" in path or (len(path) > 1 and path[1] == ":")


SHELL_READERS = frozenset({"cat", "head", "tail", "less", "more", "bat", "nl"})
_SEGMENT_SPLIT = re.compile(r"&&|\|\||;|\|")
_NOT_FILES = ("/dev/", "&")
SHELL_SUMMARY_LIMIT = 200  # hook.SUMMARY_LIMIT: commands are stored cut to this length


def _looks_like_file(token: str) -> bool:
    if not token or token.startswith(("-", "(")) or token.startswith(_NOT_FILES):
        return False
    if any(ch in token for ch in "*?{}[]`'\"=$"):
        return False
    tail = token.rstrip("/").rsplit("/", 1)[-1]
    return "." in tail or "/" in token


def shell_files(command: str) -> list[tuple[str, bool]]:
    """Best-effort (path, is_edit) pairs a shell command reads or writes.

    Heuristic: redirections (`>`, `>>`), `tee` and `sed -i` count as edits; `cat`,
    `head`, `tail`, `sed -n` and similar count as reads. A heredoc body is ignored.
    The hook keeps only the first SHELL_SUMMARY_LIMIT characters of a command, so a
    command that long may end mid-word: its last word is dropped.
    """
    if len(command) >= SHELL_SUMMARY_LIMIT:
        command = re.sub(r"\S*$", "", command)
    lines: list[str] = []
    for line in command.splitlines():
        lines.append(line)
        if "<<" in line:
            break
    found: list[tuple[str, bool]] = []
    for segment in _SEGMENT_SPLIT.split("\n".join(lines).replace("\n", " ; ")):
        segment = re.sub(r"<<-?\s*['\"]?\w+['\"]?", " ", segment)
        for match in re.finditer(r"(?<![0-9&<])>>?\s*([^\s;&|<>]+)", segment):
            if _looks_like_file(match.group(1)):
                found.append((match.group(1), True))
        segment = re.sub(r"\d?>>?\s*[^\s;&|<>]+", " ", segment)
        try:
            words = shlex.split(segment, posix=True)
        except ValueError:
            continue
        while words and ("=" in words[0] and not words[0].startswith(("-", "/"))):
            words = words[1:]
        if not words:
            continue
        name, args = posixpath.basename(words[0]), words[1:]
        if name == "sed":
            positional, scripted, skip = [], False, False
            for a in args:
                if skip:
                    skip = False
                elif a in ("-e", "-f", "--expression", "--file"):
                    scripted = skip = True
                elif a.startswith("-"):
                    scripted = scripted or a.startswith(("-e", "-f"))
                else:
                    positional.append(a)
            args = positional if scripted else positional[1:]
        files = [a for a in args if _looks_like_file(a)]
        if name == "tee":
            found += [(f, True) for f in files]
        elif name == "sed" and any(w == "-i" or w.startswith("-i") for w in words[1:]):
            found += [(f, True) for f in files]
        elif name == "sed" and "-n" in words[1:]:
            found += [(f, False) for f in files]
        elif name in SHELL_READERS:
            found += [(f, False) for f in files]
    return found


def _file_key(path: str, cwd: str) -> tuple[str, str, str] | None:
    """Return (key, shown, full) for a call's path, or None when it is not a single path."""
    path = path.strip()
    if not path or "\n" in path or path.startswith(("{", "[")):
        return None
    if _windows_path(path) or _windows_path(cwd):
        full = ntpath.normpath(ntpath.join(cwd, path)) if cwd else ntpath.normpath(path)
        base = ntpath.normpath(cwd) if cwd else ""
        key = full.lower().replace("\\", "/")
        prefix = base.lower().replace("\\", "/").rstrip("/") + "/" if base else ""
        shown = full.replace("\\", "/")
        if prefix and key.startswith(prefix):
            shown = shown[len(prefix) :]
        return key, shown, full
    full = posixpath.normpath(posixpath.join(cwd, path)) if cwd else posixpath.normpath(path)
    prefix = cwd.rstrip("/") + "/" if cwd else ""
    shown = full[len(prefix) :] if prefix and full.startswith(prefix) else full
    return full, shown, full


def _count_file(
    files: dict[str, dict[str, Any]],
    number: int,
    request: dict[str, Any],
    call: dict[str, Any],
    path: str,
    reading: bool,
    via_shell: bool,
) -> None:
    found = _file_key(path, call["cwd"])
    if found is None:
        return
    key, shown, full = found
    entry = files.setdefault(
        key,
        {
            "path": shown,
            "full": full,
            "outside": bool(call["cwd"]) and (shown.startswith("/") or _windows_path(shown)),
            "reads": 0,
            "edits": 0,
            "shell": 0,
            "_requests": set(),
            "_models": Counter(),
        },
    )
    model = call.get("model") or request.get("main_model") or ""
    if model:
        entry["_models"][model] += 1
    if via_shell:
        entry["shell"] += 1
    if reading:
        entry["reads"] += 1
        entry["_requests"].add(number)
    else:
        entry["edits"] += 1


def patched_files(summary: str) -> list[str]:
    """The paths in an apply_patch summary (`a.py, b.py, +3 more`). Rings from before the
    hook listed paths hold the patch itself and name none."""
    if summary.lstrip().startswith(("{", "***")):
        return []
    return [p for p in summary.split(PATCH_JOIN) if p and not _MORE_FILES.fullmatch(p)]


def find_files(requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per file across the whole session: reads, requests that read it, and edits.

    Only file reads count (Grep, Glob and List record a folder or a pattern), and a
    file read at different ranges is still the same file. Shell commands add the files
    they plainly read or write (`cat`, `sed -n`, `>`, `tee`, `sed -i`); `shell` counts those.
    """
    files: dict[str, dict[str, Any]] = {}
    for number, request in enumerate(requests, 1):
        for call in request["_calls"]:
            if call["tool"] in SHELL_TOOLS:
                touched = [(path, not edit, True) for path, edit in shell_files(call["summary"])]
            elif call["tool"] in FILE_READ_TOOLS:
                touched = [(call["summary"], True, False)]
            elif call["tool"] == "apply_patch":
                touched = [(path, False, False) for path in patched_files(call["summary"])]
            elif call["tool"] in FILE_EDIT_TOOLS:
                touched = [(call["summary"], False, False)]
            else:
                continue
            for path, reading, via_shell in touched:
                _count_file(files, number, request, call, path, reading, via_shell)
    out = []
    for entry in files.values():
        entry["requests"] = len(entry.pop("_requests"))
        entry["models"] = [
            {"model": model, "calls": n} for model, n in entry.pop("_models").most_common()
        ]
        out.append(entry)
    out.sort(key=lambda f: (f["outside"], -f["reads"], -f["edits"], f["path"]))
    return out


def model_runs(requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Consecutive stretches of requests on the same main model, oldest first."""
    runs: list[dict[str, Any]] = []
    for number, request in enumerate(requests, 1):
        model = request.get("main_model") or ""
        if not model:
            continue
        usd = (request.get("cost") or {}).get("usd") or 0.0
        if runs and runs[-1]["model"] == model:
            run = runs[-1]
            run.update(last=number, end=request["end"], requests=run["requests"] + 1)
            run["usd"] = round(run["usd"] + usd, 4)
        else:
            runs.append(
                {
                    "model": model,
                    "first": number,
                    "last": number,
                    "start": request["start"],
                    "end": request["end"],
                    "requests": 1,
                    "usd": round(usd, 4),
                }
            )
    return runs


def find_marks(request: dict[str, Any]) -> dict[str, Any]:
    calls = request["_calls"]
    shown = {c["same"]: c["summary"] for c in calls}
    reads = Counter(c["same"] for c in calls if c["kind"] == "read" and c["summary"])
    marks: dict[str, Any] = {
        "read": [f"{shown[same]} ×{n}" for same, n in reads.most_common() if n >= REPEATS],
        "ran": {},
    }
    runs = Counter(c["same"] for c in calls if c["kind"] == "shell" and c["summary"])
    for call in calls:
        if call["kind"] != "shell" or not call["summary"]:
            continue
        notes = marks["ran"].setdefault(call["summary"], [])
        candidates = []
        if runs[call["same"]] >= REPEATS:
            candidates.append(f"run {runs[call['same']]} times")
        if isinstance(call["bytes"], int) and call["bytes"] >= BIG_OUTPUT_BYTES:
            candidates.append(f"{_size(call['bytes'])} output")
        if call["seconds"] is not None and call["seconds"] >= SLOW_SECONDS:
            candidates.append(f"took {round(call['seconds'])} s")
        notes += [note for note in candidates if note not in notes]
    return marks


def _unplaced(waste: list[str]) -> list[str]:
    return [w for w in waste if not w.startswith("`") and not w.endswith(" times")]


def summarize(
    rings: list[Ring],
    days: int = 7,
    run: str | None = None,
    last: int = 3,
    newest_first: bool = True,
) -> list[dict[str, Any]]:
    registry = build_version_registry(rings)
    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat() if days else ""
    rings = [r for r in rings if r.ts >= cutoff and (run is None or r.run_id == run)]
    rings = with_stored_requests(rings)

    results: dict[tuple[Any, ...], deque[Ring]] = defaultdict(deque)
    by_run_rings: dict[str | None, list[Ring]] = defaultdict(list)
    for ring in rings:
        by_run_rings[ring.run_id].append(ring)
        if ring.action.startswith("result:"):
            results[_result_key(ring)].append(ring)

    sessions: dict[str | None, dict[str, Any]] = {}
    for ring in rings:
        session = sessions.setdefault(
            ring.run_id,
            {
                "agent": session_agent(by_run_rings[ring.run_id]),
                "run": ring.run_id,
                "start": ring.ts,
                "model": "",
                "requests": [],
            },
        )
        session["end"] = ring.ts
        if ring.payload.get("model"):
            session["model"] = str(ring.payload["model"])
        requests = session["requests"]
        if ring.action == "prompt":
            requests.append(_new_request(str(ring.payload.get("summary", "")), ring.ts))
            requests[-1]["_model"] = str(ring.payload.get("model") or "")
            requests[-1]["_effort"] = str(ring.payload.get("effort") or "")
            continue
        if not requests:
            requests.append(_new_request(None, ring.ts))
        request = requests[-1]
        request["end"] = ring.ts
        if ring.action.startswith("tool:"):
            pending = results.get(_result_key(ring))
            _add_call(request, ring, pending.popleft() if pending else None)
            sub_id = ring.payload.get("child_run") or ring.payload.get("agent_id")
            if sub_id:
                request["_subagents"].add(str(sub_id))
        elif ring.action == "event:SubagentStart":
            request["subagents"] += 1
        elif ring.action == "event:Stop" and ring.payload.get("usage"):
            if not ring.payload.get("child_run"):
                model = str(ring.payload.get("model") or request["_model"])
                request["_usage"].append(ring.payload["usage"] | {"model": model, "ts": ring.ts})

    price_sessions(list(sessions.values()))
    for session in sessions.values():
        previous = ""
        fallback_effort = (
            cursor_effort(session.get("run")) if session.get("agent") == "grok-build" else ""
        )
        for request in session["requests"]:
            request["main_model"] = request["main_model"] or request["_model"]
            current = request["main_model"]
            request["switched"] = bool(previous and current and current != previous)
            previous = current or previous
            call_efforts = [c["effort"] for c in request["_calls"] if c.get("effort")]
            request["effort"] = (
                request.get("effort")
                or (call_efforts[-1] if call_efforts else "")
                or request["_effort"]
                or effort_from_model(current)
                or (fallback_effort if current else "")
            )
            del request["_model"]
            del request["_effort"]
            del request["_usage"]
            request.pop("_turn", None)
        session["model"] = previous or session["model"]
        if not session.get("models") and session["model"]:
            session["models"] = [
                {"model": session["model"], "usd": 0.0, "exact": False, "text": ""}
            ]
        session["models_text"] = models_text(session.get("models") or [])
        session["files"] = find_files(session["requests"])
        session["shell_calls"] = sum(
            1 for r in session["requests"] for c in r["_calls"] if c["tool"] in SHELL_TOOLS
        )
        session["model_runs"] = model_runs(session["requests"])
        req_ctxs = request_contexts(by_run_rings[session["run"]], registry)
        for idx, request in enumerate(session["requests"]):
            if not request["subagents"] and request["_subagents"]:
                request["subagents"] = len(request["_subagents"])
            r_ctx = req_ctxs[idx] if idx < len(req_ctxs) else {"items": [], "changes": []}
            request["context_changes"] = r_ctx["changes"]
            request["context_items"] = r_ctx["items"]
            request["waste"] = find_waste(request)
            request["cost_text"] = money(request["cost"])
            request["marks"] = find_marks(request)
            del request["_calls"]
            del request["_subagents"]
            request["lines"] = [list(line) for line in request_lines(request)]
            del request["marks"]
        session["cost_text"] = money(session["cost"])
        session["context"] = session_context(by_run_rings[session["run"]], registry)
    ordered = sorted(sessions.values(), key=lambda s: s["end"])
    shown = ordered[-last:] if last else ordered
    for session in shown:
        for number, request in enumerate(session["requests"], 1):
            request["number"] = number
        if newest_first:
            session["requests"].reverse()
    return shown[::-1] if newest_first else shown


def _clock(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts).astimezone().strftime("%H:%M")
    except ValueError:
        return ts[11:16]


def _local_date(ts: str) -> Any:
    try:
        return datetime.fromisoformat(ts).astimezone().date()
    except ValueError:
        return None


def session_span(start: str, end: str, sep: str = "-") -> str:
    """`HH:MM-HH:MM`, with the date in front of any day that is not today.

    A span that crosses midnight shows both dates (`12/9 23:40-12/10 00:20`).
    """
    first, last = _local_date(start), _local_date(end)
    today = datetime.now().astimezone().date()

    def day(d: Any) -> str:
        return f"{d.month}/{d.day} " if d is not None else ""

    if first == last:
        return f"{'' if first in (today, None) else day(first)}{_clock(start)}{sep}{_clock(end)}"
    return f"{day(first)}{_clock(start)}{sep}{day(last)}{_clock(end)}"


def _minutes(start: str, end: str) -> str:
    try:
        seconds = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()
    except ValueError:
        return ""
    return f"{round(seconds / 60)} min" if seconds >= 60 else f"{round(seconds)} s"


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _some(items: list[str]) -> str:
    more = len(items) - SHOWN
    return ", ".join(items[:SHOWN]) + (f" +{more} more" if more > 0 else "")


def _ran(run: dict[str, Any]) -> str:
    times = f" ×{run['count']}" if run["count"] > 1 else ""
    results = f" ({', '.join(run['results'])})" if run["results"] else ""
    command = " ".join(run["command"].split())
    if len(command) > RAN_WIDTH:
        command = command[: RAN_WIDTH - 1] + "…"
    return f"{command}{times}{results}"


def models_text(models: list[dict[str, Any]]) -> str:
    return " · ".join(f"{m['model']} {m['text']}".strip() for m in models)


def request_lines(request: dict[str, Any]) -> list[tuple[str, str, str]]:
    lines: list[tuple[str, str, str]] = []
    if request.get("switched") or len(request.get("models") or []) > 1:
        used = models_text(request["models"]) or request["main_model"]
        lines.append(("model", f"⇄ {used}" if request["switched"] else used, ""))
    if request.get("context_changes"):
        changed = " · ".join(c["label"] for c in request["context_changes"])
        lines.append(("harness", f"↻ {changed}", ""))
    marks = request.get("marks") or {"read": [], "ran": {}}
    if request["read"]:
        files = _count(len(request["read"]), "file")
        lines.append(("read", f"{files}: {_some(request['read'])}", ", ".join(marks["read"])))
    if request["edited"]:
        lines.append(("edited", _some(request["edited"]), ""))
    marked = [run for run in request["ran"] if marks["ran"].get(run["command"])]
    plain = [run for run in request["ran"] if run not in marked]
    for run in (marked + plain)[: max(SHOWN, len(marked))]:
        lines.append(("ran", _ran(run), ", ".join(marks["ran"].get(run["command"], []))))
    hidden = len(request["ran"]) - max(SHOWN, len(marked))
    if hidden > 0:
        lines.append(("ran", f"+{hidden} more commands", ""))
    if request["subagents"]:
        lines.append(("spawned", _count(request["subagents"], "subagent"), ""))
    for flag in request["flagged"]:
        lines.append(("flagged", f"{flag['rule']} ({flag['outcome']}): {flag['summary']}", ""))
    for waste in _unplaced(request["waste"]):
        lines.append(("waste", waste, ""))
    return lines


def session_cost_label(session: dict[str, Any]) -> str:
    text = session.get("cost_text") or ""
    note = (session.get("cost") or {}).get("note")
    return f"{text} ({note})" if text and note else text


def render_summary(sessions: list[dict[str, Any]]) -> str:
    if not sessions:
        return "no sessions recorded in this window"
    out: list[str] = []
    for session in sessions:
        span = session_span(session["start"], session["end"])
        requests = _count(len(session["requests"]), "request")
        spent = f" · {session_cost_label(session)}" if session["cost_text"] else ""
        models = session.get("models") or []
        single = f" · {models[0]['model']}" if len(models) == 1 else ""
        out.append(
            f"{session['agent']} session {session['run']} · {span} · {requests}{single}{spent}"
        )
        if len(models) > 1:
            out.append(f"   models   {session['models_text']}")
        ctx_line = format_context_line(session.get("context"))
        if ctx_line:
            out.append(f"   harness  {ctx_line}")
        for request in session["requests"]:
            prompt = f'"{request["prompt"]}"' if request["prompt"] else NO_PROMPT
            took = _minutes(request["start"], request["end"])
            calls = _count(request["calls"], "call")
            cost = f", {request['cost_text']}" if request["cost_text"] else ""
            out.append(f"\n{request['number']}. {prompt}  ({took}, {calls}{cost})")
            for label, text, mark in request["lines"]:
                out.append(f"   {label:<8} {text}" + (f"   ↯ {mark}" if mark else ""))
        out.append("")
    return "\n".join(out).rstrip()
