"""`treering insights`: per-request call phase breakdown and friction diagnosis."""

from __future__ import annotations

import re
from collections import Counter, defaultdict, deque
from datetime import UTC, datetime, timedelta
from typing import Any

from treering.context import format_context_line, osc8_link, version_stats
from treering.policy import READ_TOOLS, SHELL_TOOLS, WRITE_TOOLS
from treering.ringlog import Ring
from treering.summary import (
    NO_PROMPT,
    _clock,
    _minutes,
    _result_key,
    agent_of,
    session_cost_label,
    session_span,
    summarize,
    with_stored_requests,
)

PHASES = ("read", "edit", "run", "fail", "other")
BAR_WIDTH = 22
SHORT_PROMPT_LEN = 60
FOLLOWUP_SECONDS = 180
_PATH_HINT = re.compile(
    r"[\w./-]+\.(?:py|ts|tsx|js|jsx|md|json|yaml|yml|toml|sh|go|rs|java|css|html|sql)\b"
    r"|/[\w.-]+/[\w./-]+"
)
_ANSI = {
    "read": "34",
    "edit": "32",
    "run": "2",
    "fail": "31",
    "other": "35",
    "warn": "1;33",
    "high": "1;31",
    "dim": "2",
    "head": "1;36",
    "model": "35",
}


def _paint(text: str, style: str, color: bool) -> str:
    return f"\033[{_ANSI[style]}m{text}\033[0m" if color else text


def _classify_phase(ring: Ring, result: Ring | None) -> str:
    if ring.payload.get("decision") == "deny" or (result and result.payload.get("ok") is False):
        return "fail"
    tool = ring.action.removeprefix("tool:").lower()
    if tool in READ_TOOLS:
        return "read"
    if tool in WRITE_TOOLS:
        return "edit"
    if tool in SHELL_TOOLS:
        return "run"
    return "other"


def _gap_seconds(prev_end: str, cur_start: str) -> float | None:
    try:
        return (
            datetime.fromisoformat(cur_start) - datetime.fromisoformat(prev_end)
        ).total_seconds()
    except ValueError:
        return None


def _short_name(path: str) -> str:
    parts = path.replace("\\", "/").split("/")
    return "/".join(parts[-2:]) if len(parts) >= 2 else path


def _bar_cells(phases: dict[str, int], width: int = BAR_WIDTH) -> list[tuple[str, int]]:
    total = phases.get("total") or 0
    if total <= 0 or width <= 0:
        return []
    active = [(k, phases.get(k, 0)) for k in PHASES if phases.get(k, 0) > 0]
    if not active:
        return []
    raw = [(k, count * width / total) for k, count in active]
    counts = {k: max(1, int(val)) for k, val in raw}
    while sum(counts.values()) > width:
        largest = max(
            (k for k, v in counts.items() if v > 1), key=lambda k: counts[k], default=None
        )
        if largest is None:
            break
        counts[largest] -= 1
    while sum(counts.values()) < width:
        best = max(raw, key=lambda item: item[1] - counts[item[0]])[0]
        counts[best] += 1
    return [(k, counts[k]) for k, _ in active if counts[k] > 0]


def _diagnose_request(
    req: dict[str, Any],
    stats: dict[str, Any],
    prev: dict[str, Any] | None,
) -> list[dict[str, str]]:
    friction: list[dict[str, str]] = []
    phases = stats["phases"]
    total = phases["total"]
    if total <= 0:
        return friction

    prompt = str(req.get("prompt") or "")
    read_n = phases["read"]
    edit_n = phases["edit"]
    fail_n = phases["fail"]
    shell_total = stats["shell_total"]
    edited_counts: Counter[str] = stats["edited_counts"]
    edited_set = set(edited_counts)
    touched_set = edited_set | set(stats["read_files"])

    read_ratio = read_n / total
    has_path = bool(_PATH_HINT.search(prompt))
    if (total >= 6 and read_ratio >= 0.70 and edit_n == 0) or (
        read_n >= 8 and read_ratio >= 0.75 and prompt and not has_path
    ):
        pct = round(read_ratio * 100)
        reason = (
            f"read {read_n}/{total} calls ({pct}%) with no edits"
            if edit_n == 0
            else f"read {read_n}/{total} calls ({pct}%) without a file path in prompt"
        )
        friction.append(
            {
                "id": "heavy-search",
                "label": "heavy search",
                "severity": "warn",
                "detail": reason,
                "hint": "Name the target file, folder, or symbol to cut search calls.",
            }
        )

    overlap_edits = sorted(edited_set & prev["edited_set"]) if prev else []
    heavy_edits = [(f, n) for f, n in edited_counts.most_common() if n >= 3]
    if overlap_edits or heavy_edits:
        if overlap_edits:
            sample = ", ".join(_short_name(f) for f in overlap_edits[:2])
            detail = f"re-edited {sample} (also edited in previous request)"
            sev = "high" if prev and any(f["id"] == "rework" for f in prev["friction"]) else "warn"
        else:
            f, n = heavy_edits[0]
            detail = f"edited {_short_name(f)} {n} times in one request"
            sev = "warn"
        friction.append(
            {
                "id": "rework",
                "label": "rework",
                "severity": sev,
                "detail": detail,
                "hint": "State acceptance criteria up front to avoid back-and-forth edits.",
            }
        )

    if prev and prompt and len(prompt) <= SHORT_PROMPT_LEN:
        gap = _gap_seconds(prev["end"], req["start"])
        if gap is not None and 0 <= gap <= FOLLOWUP_SECONDS and (touched_set & prev["touched_set"]):
            friction.append(
                {
                    "id": "correction-chain",
                    "label": "quick follow-up",
                    "severity": "warn",
                    "detail": f"short follow-up {round(gap)}s later on overlapping files",
                    "hint": "Bundle small tweaks or state the full target state in one prompt.",
                }
            )

    if (edit_n >= 2 or (edited_set and total >= 3)) and shell_total == 0:
        files = len(edited_set) or edit_n
        friction.append(
            {
                "id": "no-verification",
                "label": "no verification",
                "severity": "warn",
                "detail": f"edited {files} file{'' if files == 1 else 's'} with 0 shell/test runs",
                "hint": "Ask the agent to run tests or a smoke check before wrapping up.",
            }
        )

    streak = stats["max_fail_streak"]
    if fail_n >= 3 or (streak >= 2 and fail_n / total >= 0.35):
        friction.append(
            {
                "id": "failure-loop",
                "label": "failure loop",
                "severity": "high",
                "detail": f"{fail_n} failed calls ({streak} in a row)",
                "hint": "Paste the exact error output or constrain the fix instead of retrying.",
            }
        )

    if req.get("switched") and prev:
        prev_usd = (prev["cost"] or {}).get("usd") or 0
        if prev["friction"] or prev["fail"] >= 2 or prev_usd >= 1.0:
            target = req.get("main_model") or "another model"
            friction.append(
                {
                    "id": "model-switch",
                    "label": "switched after friction",
                    "severity": "warn",
                    "detail": f"switched to {target} after friction",
                    "hint": "Start complex work on a stronger model or split search to subagents.",
                }
            )

    return friction


def _collect_request_stats(
    rings: list[Ring],
) -> dict[str | None, list[dict[str, Any]]]:
    results: dict[tuple[Any, ...], deque[Ring]] = defaultdict(deque)
    for ring in rings:
        if ring.action.startswith("result:"):
            results[_result_key(ring)].append(ring)

    by_run: dict[str | None, list[dict[str, Any]]] = defaultdict(list)

    def new_stat() -> dict[str, Any]:
        return {
            "phases": {k: 0 for k in (*PHASES, "total")},
            "shell_total": 0,
            "edited_counts": Counter(),
            "read_files": set(),
            "fail_streak": 0,
            "max_fail_streak": 0,
        }

    for ring in rings:
        bucket = by_run[ring.run_id]
        if ring.action == "prompt":
            bucket.append(new_stat())
            continue
        if not bucket:
            bucket.append(new_stat())
        if not ring.action.startswith("tool:"):
            continue
        stat = bucket[-1]
        pending = results.get(_result_key(ring))
        result = pending.popleft() if pending else None
        phase = _classify_phase(ring, result)
        stat["phases"][phase] += 1
        stat["phases"]["total"] += 1
        tool = ring.action.removeprefix("tool:").lower()
        summary = str(ring.payload.get("summary", ""))
        if tool in SHELL_TOOLS:
            stat["shell_total"] += 1
        if tool in WRITE_TOOLS and summary:
            stat["edited_counts"][summary] += 1
        elif tool in READ_TOOLS and summary:
            stat["read_files"].add(summary)
        if phase == "fail":
            stat["fail_streak"] += 1
            stat["max_fail_streak"] = max(stat["max_fail_streak"], stat["fail_streak"])
        else:
            stat["fail_streak"] = 0
    return by_run


def insights_data(
    rings: list[Ring],
    days: int = 7,
    run: str | None = None,
    last: int = 3,
    newest_first: bool = True,
) -> list[dict[str, Any]]:
    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat() if days else ""
    filtered = [r for r in rings if r.ts >= cutoff and (run is None or r.run_id == run)]
    enriched = with_stored_requests(filtered)
    stats_by_run = _collect_request_stats(enriched)
    sessions = summarize(enriched, days=0, run=run, last=last, newest_first=False)

    out: list[dict[str, Any]] = []
    for session in sessions:
        run_id = session["run"]
        req_stats = stats_by_run.get(run_id) or []
        session_phases = {k: 0 for k in (*PHASES, "total")}
        friction_counts: Counter[str] = Counter()
        file_edits: Counter[str] = Counter()
        req_items: list[dict[str, Any]] = []
        prev_ctx: dict[str, Any] | None = None

        for idx, req in enumerate(session["requests"]):
            stat = (
                req_stats[idx]
                if idx < len(req_stats)
                else {
                    "phases": {k: 0 for k in (*PHASES, "total")},
                    "shell_total": 0,
                    "edited_counts": Counter(),
                    "read_files": set(),
                    "max_fail_streak": 0,
                }
            )
            phases = dict(stat["phases"])
            for k in (*PHASES, "total"):
                session_phases[k] += phases[k]
            file_edits.update(stat["edited_counts"])
            friction = _diagnose_request(req, stat, prev_ctx)
            for item in friction:
                friction_counts[item["label"]] += 1

            total = phases["total"]
            pct = {k: round(phases[k] * 100 / total) if total else 0 for k in PHASES}
            req_items.append(
                {
                    "number": req["number"],
                    "prompt": req["prompt"],
                    "start": req["start"],
                    "end": req["end"],
                    "time": _clock(req["start"]) if req["prompt"] is not None else "",
                    "calls": req["calls"],
                    "phases": phases,
                    "pct": pct,
                    "friction": friction,
                    "cost": req["cost"],
                    "cost_text": req["cost_text"],
                    "main_model": req.get("main_model", ""),
                    "effort": req.get("effort", ""),
                    "models": req.get("models", []),
                    "switched": req.get("switched", False),
                    "context_changes": req.get("context_changes", []),
                    "context_items": req.get("context_items", []),
                    "waste": req.get("waste", []),
                    "edited": req.get("edited", []),
                    "subagents": req.get("subagents", 0),
                }
            )
            prev_ctx = {
                "end": req["end"],
                "edited_set": set(stat["edited_counts"]),
                "touched_set": set(stat["edited_counts"]) | set(stat["read_files"]),
                "friction": friction,
                "fail": phases["fail"],
                "cost": req["cost"],
            }

        if newest_first:
            req_items.reverse()
        rework_files = [
            {"file": f, "short": _short_name(f), "edits": n}
            for f, n in file_edits.most_common(5)
            if n >= 2
        ]
        s_total = session_phases["total"]
        s_pct = {k: round(session_phases[k] * 100 / s_total) if s_total else 0 for k in PHASES}
        out.append(
            {
                "agent": session["agent"] if session.get("agent") else agent_of(enriched[0]),
                "run": run_id,
                "start": session["start"],
                "end": session["end"],
                "cost": session["cost"],
                "cost_text": session["cost_text"],
                "model": session.get("model", ""),
                "models": session.get("models", []),
                "context": session.get("context") or {},
                "phases": session_phases,
                "pct": s_pct,
                "friction_counts": dict(friction_counts.most_common()),
                "rework_files": rework_files,
                "requests": req_items,
            }
        )
    return out[::-1] if newest_first else out


def versions_data(
    rings: list[Ring],
    days: int = 7,
    run: str | None = None,
    last: int = 0,
) -> list[dict[str, Any]]:
    sessions = insights_data(rings, days=days, run=run, last=last, newest_first=False)
    return version_stats(sessions)


def _render_versions(versions: list[dict[str, Any]], color: bool) -> str:
    if not versions:
        return ""
    icons = {"harness": "⚙", "rule": "§", "skill": "★", "mcp": "◈"}
    lines = [
        _paint("harness & skill versions", "head", color) if color else "harness & skill versions"
    ]
    for entry in versions[:10]:
        icon = icons.get(entry["kind"], "·")
        title = osc8_link(f"{icon} {entry['name']}", entry.get("path", ""), color)
        attr = entry.get("attribution") or ""
        attr_tag = f"  {_paint(attr, 'dim', color)}" if attr else ""
        lines.append(f"  {title}{attr_tag}")
        for ver in entry["versions"]:
            sha = f" #{ver['sha']}" if ver.get("sha") else ""
            cost = f" · {ver['cost_text']}" if ver.get("cost_text") else ""
            avg = f" ({ver['avg_cost_text']}/req)" if ver.get("avg_cost_text") else ""
            calls = f" · {ver['avg_calls']} calls/req" if ver.get("avg_calls") else ""
            fric = f" · ⚡ {ver['friction_reqs']}/{ver['requests']} friction"
            delta = ""
            if ver.get("cost_delta_pct") is not None:
                pct = ver["cost_delta_pct"]
                arrow = "↓" if pct < 0 else "↑"
                tone = "edit" if pct < 0 else "high"
                delta = "  " + _paint(f"{arrow}{abs(pct)}% cost/req", tone, color)
            lines.append(
                f"    {ver['version']}{sha}  {ver['requests']} req{cost}{avg}{calls}{fric}{delta}"
            )
    return "\n".join(lines)


def _render_bar(phases: dict[str, int], color: bool, width: int = BAR_WIDTH) -> str:
    cells = _bar_cells(phases, width)
    if not cells:
        return _paint("·" * width, "dim", color)
    glyphs = {"read": "█", "edit": "█", "run": "▓", "fail": "█", "other": "▒"}
    return "".join(_paint(glyphs[k] * n, k, color) for k, n in cells)


def _phase_counts_text(phases: dict[str, int]) -> str:
    return " · ".join(f"{k} {phases[k]}" for k in PHASES if phases.get(k))


def render_insights(
    rings: list[Ring],
    days: int = 7,
    run: str | None = None,
    last: int = 3,
    color: bool = False,
    newest_first: bool = True,
) -> str:
    sessions = insights_data(rings, days, run, last, newest_first)
    if not sessions:
        return "no sessions recorded in this window"
    blocks: list[str] = []
    ver_block = _render_versions(version_stats(sessions), color)
    if ver_block:
        blocks.append(ver_block)
    for session in sessions:
        span = session_span(session["start"], session["end"])
        spent = f" · {session_cost_label(session)}" if session.get("cost_text") else ""
        mix = " · ".join(f"{k} {session['pct'][k]}%" for k in PHASES if session["phases"][k])
        mix_part = f" · {mix}" if mix else ""
        lines = [f"{session['agent']} session {session['run']} · {span}{spent}{mix_part}"]
        ctx_line = format_context_line(session.get("context"), color)
        if ctx_line:
            lines.append("   " + _paint(ctx_line, "dim", color))
        if session["friction_counts"]:
            counts = " · ".join(f"{k} {n}" for k, n in session["friction_counts"].items())
            lines.append("   " + _paint(f"⚡ {counts}", "warn", color))
        for req in session["requests"]:
            prompt = f'"{req["prompt"]}"' if req["prompt"] else NO_PROMPT
            took = _minutes(req["start"], req["end"])
            cost = f", {req['cost_text']}" if req["cost_text"] else ""
            model_tag = ""
            if req.get("main_model"):
                prefix = "⇄ " if req.get("switched") else ""
                m_name = req["main_model"]
                eff = req.get("effort") or ""
                if eff and eff not in m_name.lower().replace("_", "-").split("-"):
                    m_name = f"{m_name} · {eff}"
                model_tag = "  " + _paint(f"{prefix}{m_name}", "model", color)
            chg_parts = [
                osc8_link(f"↻ {c['label']}", str(c.get("path") or ""), color)
                for c in (req.get("context_changes") or [])[:2]
            ]
            chg = "  " + _paint(" · ".join(chg_parts), "edit", color) if chg_parts else ""
            lines.append(
                f"\n{req['number']}. {prompt}  ({took}, {req['calls']} calls{cost}){model_tag}{chg}"
            )
            if req["phases"]["total"]:
                bar = _render_bar(req["phases"], color)
                counts = _phase_counts_text(req["phases"])
                lines.append(f"   {bar}  {counts}")
            for item in req["friction"]:
                tag = _paint(f"⚡ {item['label']}", item["severity"], color)
                lines.append(f"   {tag}  {item['detail']}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
