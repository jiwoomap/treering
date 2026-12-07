"""`treering report`: what the agent did, read back from the ring log."""

from __future__ import annotations

import posixpath
import re
from collections import Counter
from datetime import UTC, datetime, timedelta

from treering.cost import money
from treering.hook import clean_tool_summary
from treering.policy import READ_TOOLS, TMP_ROOTS
from treering.ringlog import Ring
from treering.summary import summarize

TOP = 5
EXAMPLE_LIMIT = 60
_HOST = re.compile(r"https?://([A-Za-z0-9.-]+)")
_PAST = {"deny": "denied", "ask": "asked"}


def _tool(ring: Ring) -> str:
    return ring.action.removeprefix("tool:")


def _summary(ring: Ring) -> str:
    return clean_tool_summary(str(ring.payload.get("summary", "")))


def _calls(rings: list[Ring], days: int, run: str | None) -> list[Ring]:
    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat() if days else ""
    return [
        r
        for r in rings
        if r.action.startswith("tool:") and r.ts >= cutoff and (run is None or r.run_id == run)
    ]


def _reads_outside_project(ring: Ring) -> bool:
    cwd = ring.payload.get("cwd")
    if _tool(ring).lower() not in READ_TOOLS or not cwd or not _summary(ring):
        return False
    path = posixpath.normpath(posixpath.join(cwd, posixpath.expanduser(_summary(ring))))
    return not any(path == root or path.startswith(root + "/") for root in (cwd, *TMP_ROOTS))


def _top(counter: Counter[str]) -> str:
    return ", ".join(f"{name} ({n})" for name, n in counter.most_common(TOP))


def _verdict(ring: Ring) -> str:
    would = ring.payload.get("would")
    return f"would {would}" if would else _PAST.get(str(ring.payload.get("decision")), "allowed")


def render_report(rings: list[Ring], days: int = 7, run: str | None = None) -> str:
    calls = _calls(rings, days, run)
    window = f"run {run}" if run else f"last {days} days" if days else "whole log"
    if not calls:
        return f"your agent, {window}: no tool calls recorded"

    tools = Counter(_tool(r) for r in calls)
    outside = [r for r in calls if _reads_outside_project(r)]
    hits = [r for r in calls if r.payload.get("rule")]
    hosts = Counter(h for r in calls for h in _HOST.findall(_summary(r)))
    mcp = Counter(t.split("__")[1] for t in tools.elements() if t.count("__") >= 2)

    sessions = len({r.run_id for r in calls})
    lines = [f"your agent, {window}: {sessions} sessions, {len(calls)} tool calls"]

    def row(label: str, count: int, detail: str = "") -> None:
        lines.append(f"  {label:<32}{count:>5}   {detail}".rstrip())

    row("tools used", len(tools), _top(tools))
    row("files read outside the project", len(outside), _summary(outside[0]) if outside else "")
    row("hosts named in calls", len(hosts), _top(hosts))
    row("MCP servers called", len(mcp), _top(mcp))
    row("calls a rule flagged", len(hits))
    first: dict[tuple[str, str], Ring] = {}
    grouped: Counter[tuple[str, str]] = Counter()
    for ring in hits:
        key = (str(ring.payload["rule"]), _verdict(ring))
        grouped[key] += 1
        first.setdefault(key, ring)
    for (rule, verdict), n in grouped.most_common():
        example = _summary(first[rule, verdict])[:EXAMPLE_LIMIT]
        lines.append(f"      {rule:<20}{n:>4}  {verdict:<11} {example}")
    sessions = summarize(rings, days, run, last=0)
    spent = [s["cost"] for s in sessions if s["cost"]]
    if spent:
        total = {"usd": sum(c["usd"] for c in spent), "exact": all(c["exact"] for c in spent)}
        lines.append(f"  {'spend (API-equivalent)':<32}{money(total):>9}")
        costly = [r for s in sessions for r in s["requests"] if r["cost"]]
        for request in sorted(costly, key=lambda r: -r["cost"]["usd"])[:3]:
            prompt = " ".join((request["prompt"] or "(earlier request, not recorded)").split())
            lines.append(f"      {request['cost_text']:>9}  {prompt[:EXAMPLE_LIMIT]}")
    wasteful = [
        request for session in sessions for request in session["requests"] if request["waste"]
    ]
    row("requests with waste", len(wasteful))
    for request in sorted(wasteful, key=lambda r: -len(r["waste"]))[:TOP]:
        prompt = " ".join((request["prompt"] or "(earlier request, not recorded)").split())[
            :EXAMPLE_LIMIT
        ]
        lines.append(f'      "{prompt}"')
        lines.append(f"          {' · '.join(request['waste'])}")
    lines.append("rings already written are sealed: `treering verify` exposes any later edit")
    return "\n".join(lines)
