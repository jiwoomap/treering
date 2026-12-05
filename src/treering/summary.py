"""`treering summary`: per request, what the agent read, changed, ran and tripped."""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from typing import Any

from treering.policy import READ_TOOLS, SHELL_TOOLS, WRITE_TOOLS
from treering.ringlog import Ring

SHOWN = 3
NO_PROMPT = "(no request recorded)"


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
    }


def _add_unique(items: list[str], value: str) -> None:
    if value and value not in items:
        items.append(value)


def _add_call(request: dict[str, Any], ring: Ring, ok: bool | None) -> None:
    p = ring.payload
    tool = ring.action.removeprefix("tool:")
    summary = str(p.get("summary", ""))
    request["calls"] += 1
    kind = tool.lower()
    if kind in READ_TOOLS:
        _add_unique(request["read"], summary)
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


def summarize(
    rings: list[Ring], days: int = 7, run: str | None = None, last: int = 3
) -> list[dict[str, Any]]:
    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat() if days else ""
    rings = [r for r in rings if r.ts >= cutoff and (run is None or r.run_id == run)]

    results: dict[tuple[Any, ...], deque[bool | None]] = defaultdict(deque)
    for ring in rings:
        if ring.action.startswith("result:"):
            results[_result_key(ring)].append(ring.payload.get("ok"))

    sessions: dict[str | None, dict[str, Any]] = {}
    for ring in rings:
        session = sessions.setdefault(
            ring.run_id,
            {"agent": ring.module, "run": ring.run_id, "start": ring.ts, "requests": []},
        )
        session["end"] = ring.ts
        requests = session["requests"]
        if ring.action == "prompt":
            requests.append(_new_request(str(ring.payload.get("summary", "")), ring.ts))
            continue
        if not requests:
            requests.append(_new_request(None, ring.ts))
        request = requests[-1]
        request["end"] = ring.ts
        if ring.action.startswith("tool:"):
            pending = results.get(_result_key(ring))
            _add_call(request, ring, pending.popleft() if pending else None)
        elif ring.action == "event:SubagentStart":
            request["subagents"] += 1

    for session in sessions.values():
        for request in session["requests"]:
            request["lines"] = [list(line) for line in request_lines(request)]
    ordered = sorted(sessions.values(), key=lambda s: s["end"])
    return ordered[-last:] if last else ordered


def _clock(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts).astimezone().strftime("%H:%M")
    except ValueError:
        return ts[11:16]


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
    return f"{run['command']}{times}{results}"


def request_lines(request: dict[str, Any]) -> list[tuple[str, str]]:
    lines: list[tuple[str, str]] = []
    if request["read"]:
        lines.append(("read", f"{len(request['read'])} files: {_some(request['read'])}"))
    if request["edited"]:
        lines.append(("edited", _some(request["edited"])))
    for run in request["ran"][:SHOWN]:
        lines.append(("ran", _ran(run)))
    if len(request["ran"]) > SHOWN:
        lines.append(("ran", f"+{len(request['ran']) - SHOWN} more commands"))
    if request["subagents"]:
        lines.append(("spawned", _count(request["subagents"], "subagent")))
    for flag in request["flagged"]:
        lines.append(("flagged", f"{flag['rule']} ({flag['outcome']}): {flag['summary']}"))
    return lines


def render_summary(sessions: list[dict[str, Any]]) -> str:
    if not sessions:
        return "no sessions recorded in this window"
    out: list[str] = []
    for session in sessions:
        span = f"{_clock(session['start'])}-{_clock(session['end'])}"
        requests = _count(len(session["requests"]), "request")
        out.append(f"{session['agent']} session {session['run']} · {span} · {requests}")
        for number, request in enumerate(session["requests"], 1):
            prompt = f'"{request["prompt"]}"' if request["prompt"] else NO_PROMPT
            took = _minutes(request["start"], request["end"])
            calls = _count(request["calls"], "call")
            out.append(f"\n{number}. {prompt}  ({took}, {calls})")
            out.extend(f"   {label:<8} {text}" for label, text in request_lines(request))
        out.append("")
    return "\n".join(out).rstrip()
