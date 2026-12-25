"""`treering graph`: each session as a git-style tree of requests, calls and trouble spots."""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from datetime import UTC, datetime, timedelta
from typing import Any

from treering.policy import DEFAULT_RULES, READ_TOOLS, SHELL_TOOLS
from treering.ringlog import Ring
from treering.summary import (
    BIG_OUTPUT_BYTES,
    FAILURE_STREAK,
    NO_PROMPT,
    REPEATS,
    SLOW_SECONDS,
    _clock,
    _result_key,
    _size,
    models_text,
    session_agent,
    session_cost_label,
    session_span,
    summarize,
    with_stored_requests,
)

WIDTH = 52
STYLES = {
    "prompt": "1;36",
    "ask": "1;33",
    "deny": "1;31",
    "fail": "31",
    "ok": "32",
    "dim": "2",
    "waste": "38;5;208",
    "model": "35",
}
MAIN = "│ "
BRANCH = "│ │ "
Node = dict[str, Any]
_WHY = {rule.id: rule.why for rule in DEFAULT_RULES}


def _paint(text: str, style: str, color: bool) -> str:
    return f"\033[{STYLES[style]}m{text}\033[0m" if color else text


def _clip(text: str, width: int) -> str:
    text = text.replace("\n", " ")
    return text if len(text) <= width else text[: width - 1] + "…"


def _label(ring: Ring) -> str:
    summary = str(ring.payload.get("summary", ""))
    return "" if summary == "{}" else summary


def _ring_fields(ring: Ring) -> Node:
    if ring.seq < 0:
        return {"stored": True}
    return {"seq": ring.seq, "sealed": bool(ring.seal), "hash": ring.hash[:12]}


def _call_node(ring: Ring, result: dict[str, Any], lane: int) -> Node:
    p = ring.payload
    tool = ring.action.removeprefix("tool:")
    would = p.get("would")
    outcome = f"would {would}" if would else str(p.get("decision"))
    level = None
    if p.get("rule"):
        level = "deny" if "deny" in outcome else "ask"
    return {
        "kind": "call",
        **_ring_fields(ring),
        "lane": lane,
        "time": _clock(ring.ts),
        "tool": tool,
        "text": _label(ring),
        "rule": p.get("rule"),
        "why": _WHY.get(str(p.get("rule")), ""),
        "outcome": outcome,
        "level": level,
        "blocked": p.get("decision") == "deny",
        "ok": result.get("ok"),
        "output_bytes": result.get("output_bytes"),
        "shell": tool.lower() in SHELL_TOOLS,
    }


def _took_seconds(ring: Ring, result: dict[str, Any]) -> float:
    if isinstance(result.get("duration_ms"), int | float):
        return result["duration_ms"] / 1000
    try:
        gap = datetime.fromisoformat(str(result.get("ts"))) - datetime.fromisoformat(ring.ts)
    except ValueError:
        return 0.0
    return gap.total_seconds()


def _call_waste(
    ring: Ring, result: dict[str, Any], repeats: Counter[str], failures: int
) -> list[str]:
    tags = []
    tool = ring.action.removeprefix("tool:").lower()
    if tool in READ_TOOLS or tool in SHELL_TOOLS:
        same = str(ring.payload.get("input_hash") or ring.payload.get("summary"))
        repeats[same] += 1
        if repeats[same] >= REPEATS:
            tags.append(f"same call ×{repeats[same]}")
    if failures >= FAILURE_STREAK:
        tags.append(f"{failures} failures in a row")
    size = result.get("output_bytes")
    if isinstance(size, int) and size >= BIG_OUTPUT_BYTES:
        tags.append(f"{_size(size)} output")
    seconds = _took_seconds(ring, result)
    if seconds >= SLOW_SECONDS:
        tags.append(f"took {round(seconds)} s")
    return tags


def session_nodes(
    rings: list[Ring], results: dict[tuple[Any, ...], deque[dict[str, Any]]]
) -> list[Node]:
    nodes: list[Node] = []
    open_subagents = 0
    repeats: Counter[str] = Counter()
    failures = 0

    def open_branch(name: str, ring: Ring) -> None:
        nonlocal open_subagents
        open_subagents += 1
        kind = "open" if open_subagents == 1 else "more"
        sub = str(ring.payload.get("child_run") or ring.payload.get("agent_id") or "")
        nodes.append({"kind": kind, "lane": 1, "text": f"subagent {name}".rstrip(), "sub": sub})

    for ring in rings:
        if ring.action == "prompt":
            if open_subagents:
                nodes.append({"kind": "close", "lane": 1, "text": ""})
                open_subagents = 0
            request = {"kind": "request", "lane": 0, "time": _clock(ring.ts), "text": _label(ring)}
            nodes.append(request | _ring_fields(ring))
            repeats.clear()
            failures = 0
            continue
        if not nodes:
            nodes.append({"kind": "request", "lane": 0, "time": "", "text": ""})
        if ring.action == "event:SubagentStart":
            open_branch(_label(ring), ring)
        elif ring.action == "event:SubagentStop":
            if open_subagents:
                open_subagents -= 1
                if not open_subagents:
                    nodes.append({"kind": "close", "lane": 1, "text": ""})
        elif ring.action.startswith("tool:"):
            in_subagent = bool(ring.payload.get("agent_id") or ring.payload.get("child_run"))
            if in_subagent and not open_subagents:
                open_branch(str(ring.payload.get("agent_type", "")), ring)
            pending = results.get(_result_key(ring))
            result = pending.popleft() if pending else {}
            failures = failures + 1 if result.get("ok") is False else 0
            node = _call_node(ring, result, 1 if in_subagent else 0)
            node["waste"] = _call_waste(ring, result, repeats, failures)
            nodes.append(node)
    if open_subagents:
        nodes.append({"kind": "close", "lane": 1, "text": ""})
    return nodes


def _newest_first(nodes: list[Node]) -> list[Node]:
    groups: list[list[Node]] = []
    for node in nodes:
        if node["kind"] == "request" or not groups:
            groups.append([])
        groups[-1].append(node)
    out: list[Node] = []
    for group in reversed(groups):
        body = group[1:] if group[0]["kind"] == "request" else group
        labels: list[Node] = []
        titles: dict[int, Node] = {}
        for index, node in enumerate(body):
            if node["kind"] == "open":
                labels.append(node)
            elif node["kind"] == "close":
                titles[index] = labels.pop() if labels else {"text": "subagent"}
        flipped = []
        for index in range(len(body) - 1, -1, -1):
            node = body[index]
            if node["kind"] == "close":
                node = {**node, **titles[index], "kind": "open"}
            elif node["kind"] == "open":
                node = {**node, "kind": "close", "text": ""}
            flipped.append(node)
        out += group[: len(group) - len(body)] + flipped
    return out


def _with_costs(nodes: list[Node], priced: dict[str, Any] | None) -> list[Node]:
    requests = iter((priced or {}).get("requests", []))
    request: dict[str, Any] = {}
    for node in nodes:
        if node["kind"] in ("open", "more"):
            node["models"] = (request.get("sub_models") or {}).get(node.get("sub") or "", [])
        if node["kind"] != "request":
            continue
        request = next(requests, None) or {}
        node["cost"] = request.get("cost")
        node["cost_text"] = request.get("cost_text", "")
        node["waste"] = request.get("waste", [])
        node["models"] = request.get("models", [])
        node["main_model"] = request.get("main_model", "")
        node["switched"] = request.get("switched", False)
        node["context_changes"] = request.get("context_changes", [])
    return nodes


def graph_data(
    rings: list[Ring],
    days: int = 7,
    run: str | None = None,
    last: int = 2,
    integrity: dict[str, Any] | None = None,
    newest_first: bool = True,
) -> list[dict[str, Any]]:
    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat() if days else ""
    rings = [r for r in rings if r.ts >= cutoff and (run is None or r.run_id == run)]
    rings = with_stored_requests(rings)
    results: dict[tuple[Any, ...], deque[dict[str, Any]]] = defaultdict(deque)
    sessions: dict[str | None, list[Ring]] = {}
    for ring in rings:
        if ring.action.startswith("result:"):
            results[_result_key(ring)].append(ring.payload)
        sessions.setdefault(ring.run_id, []).append(ring)
    priced = {s["run"]: s for s in summarize(rings, 0, run, last=0, newest_first=False)}
    ordered = sorted(sessions.values(), key=lambda session: session[-1].ts)
    shown = [
        {
            "agent": session_agent(s),
            "run": s[0].run_id,
            "start": s[0].ts,
            "end": s[-1].ts,
            "sealed": all(bool(r.seal) for r in s if r.seq >= 0),
            "integrity": integrity or {},
            "nodes": _with_costs(session_nodes(s, results), priced.get(s[0].run_id)),
            "cost": (priced.get(s[0].run_id) or {}).get("cost"),
            "cost_text": (priced.get(s[0].run_id) or {}).get("cost_text", ""),
            "model": (priced.get(s[0].run_id) or {}).get("model", ""),
            "models": (priced.get(s[0].run_id) or {}).get("models", []),
            "model_runs": (priced.get(s[0].run_id) or {}).get("model_runs", []),
            "context": (priced.get(s[0].run_id) or {}).get("context") or {},
        }
        for s in (ordered[-last:] if last else ordered)
    ]
    if newest_first:
        for session in shown:
            session["nodes"] = _newest_first(session["nodes"])
        shown.reverse()
    return shown


def seal_label(session: dict[str, Any]) -> str:
    integrity = session.get("integrity") or {}
    if integrity.get("chain_ok") is False:
        return f"⚠ TAMPERED at ring {integrity.get('tampered_at')}"
    return "🔒 sealed" if session.get("sealed") else "🔓 unsealed"


def _node_line(node: Node, color: bool) -> str:
    kind = node["kind"]
    if kind == "request":
        quoted = f'{node["time"]}  "{_clip(node["text"], WIDTH + 12)}"'
        cost = f"  {node['cost_text']}" if node.get("cost_text") else ""
        if node.get("switched"):
            cost += "  " + _paint(f"⇄ {node['main_model']}", "model", color)
        if node.get("context_changes"):
            labels = " · ".join(c["label"] for c in node["context_changes"][:2])
            cost += "  " + _paint(f"↻ {labels}", "ok", color)
        if node.get("waste"):
            cost += "  " + _paint(f"↯ {len(node['waste'])} waste", "waste", color)
        return f"{_paint('●', 'prompt', color)} {quoted if node['time'] else NO_PROMPT}{cost}"
    used = models_text(node.get("models") or []) if kind in ("open", "more") else ""
    used = "  " + _paint(used, "model", color) if used else ""
    if kind == "open":
        return f"{MAIN}├─╮ {_clip(node['text'], WIDTH + 8)}{used}"
    if kind == "more":
        return f"{BRANCH}+ {_clip(node['text'], WIDTH + 8)}{used}"
    if kind == "close":
        return f"{MAIN}├─╯"
    notes = []
    glyph, style = "○", "dim"
    if node["level"]:
        style = node["level"]
        glyph = "✖" if node["blocked"] else "●"
        notes.append(_paint(f"⚠ {node['rule']} ({node['outcome']})", style, color))
    if node["ok"] is False:
        notes.append(_paint("✗ failed", "fail", color))
    elif node["ok"] and node["shell"]:
        notes.append(_paint("✓", "ok", color))
    notes += [_paint(f"↯ {tag}", "waste", color) for tag in node.get("waste", [])]
    body = f"{node['tool']:<8} {_clip(node['text'], WIDTH)}"
    if notes:
        body = f"{body:<{WIDTH + 9}}  {'  '.join(notes)}"
    return f"{BRANCH if node['lane'] else MAIN}{_paint(glyph, style, color)} {body}"


def render_graph(
    rings: list[Ring],
    days: int = 7,
    run: str | None = None,
    last: int = 2,
    color: bool = False,
    integrity: dict[str, Any] | None = None,
    newest_first: bool = True,
) -> str:
    sessions = graph_data(rings, days, run, last, integrity, newest_first)
    if not sessions:
        return "no sessions recorded in this window"
    blocks = []
    for session in sessions:
        span = session_span(session["start"], session["end"])
        spent = f"  {session_cost_label(session)}" if session.get("cost_text") else ""
        used = session.get("models") or []
        model = models_text(used) if len(used) > 1 else session.get("model", "")
        model = f"  {model}" if model else ""
        lines = [
            f"{session['agent']} session {session['run']}  ({span}){model}  "
            f"{seal_label(session)}{spent}"
        ]
        lines += [_node_line(node, color) for node in session["nodes"]]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
