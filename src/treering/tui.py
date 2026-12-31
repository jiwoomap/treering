"""`treering ui`: full-screen terminal dashboard mirroring the Grok Build sidebar."""

from __future__ import annotations

import locale
import os
import shutil
import subprocess
import sys
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from treering.context import version_stats
from treering.graph import graph_data
from treering.hook import clean_tool_summary
from treering.insights import PHASES, _bar_cells, insights_data
from treering.policy import DEFAULT_RULES
from treering.ringlog import Ring, RingLog
from treering.summary import (
    BIG_OUTPUT_BYTES,
    NO_PROMPT,
    agent_of,
    models_text,
    session_span,
    summarize,
)
from treering.watch import _local_clock, _rings, is_flagged

Segment = tuple[int, str, str]
Token = tuple[str, str]
TABS = (
    ("graph", "1 Graph"),
    ("files", "2 Files"),
    ("flagged", "3 Flagged"),
    ("live", "4 Live"),
    ("insights", "5 Insights"),
)
MIN_SPLIT_WIDTH = 90
MIN_LEFT_WIDTH = 44
KEYS_HELP = "1-5 views  ↑↓/jk move  Enter fold  o open  f flagged  i inspector  q quit   ● live"
_WHY = {rule.id: rule.why for rule in DEFAULT_RULES}
_PHASE_STYLE = {"read": "lane0", "edit": "ok", "run": "ask", "fail": "deny", "other": "lane1"}
_PHASE_GLYPH = {"read": "█", "edit": "█", "run": "█", "fail": "█", "other": "█"}
_HARNESS_ICONS = {"harness": "⚙", "rule": "§", "skill": "★", "mcp": "◈"}
_HARNESS_STYLE = {"harness": "lane0", "rule": "lane0", "skill": "ask", "mcp": "lane1"}


@dataclass
class UiState:
    """Interactive state for the terminal dashboard."""

    tab: str = "graph"
    cursor: int = 0
    scroll: int = 0
    show_inspector: bool = True
    open_sessions: dict[str, bool] = field(default_factory=dict)
    open_requests: dict[tuple[str, int], bool] = field(default_factory=dict)
    tab_cursors: dict[str, tuple[int, int]] = field(default_factory=dict)

    def switch_tab(self, tab: str) -> None:
        if tab == self.tab:
            return
        self.tab_cursors[self.tab] = (self.cursor, self.scroll)
        self.tab = tab
        self.cursor, self.scroll = self.tab_cursors.get(tab, (0, 0))


@dataclass
class RowItem:
    """One selectable row in the main pane."""

    kind: str
    left: list[Token]
    right: list[Token] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)
    toggle_key: Any = None
    accent: str | None = None


def _char_width(ch: str) -> int:
    if unicodedata.combining(ch) or unicodedata.category(ch) == "Cf":
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _disp_width(text: str) -> int:
    return sum(_char_width(ch) for ch in text)


def _clip(text: str, width: int) -> str:
    text = text.replace("\n", " ").replace("\r", " ").replace("\t", " ")
    if width <= 0:
        return ""
    if _disp_width(text) <= width:
        return text
    if width == 1:
        return "…"
    out: list[str] = []
    used = 0
    limit = width - 1
    for ch in text:
        w = _char_width(ch)
        if used + w > limit:
            break
        out.append(ch)
        used += w
    return "".join(out) + "…"


def _wrap(text: str, width: int) -> list[str]:
    if width <= 0:
        return []
    lines: list[str] = []
    for raw in text.replace("\r", "").split("\n"):
        if not raw:
            lines.append("")
            continue
        cur: list[str] = []
        used = 0
        for ch in raw.replace("\t", "  "):
            w = _char_width(ch)
            if used + w > width and cur:
                lines.append("".join(cur))
                cur = [ch]
                used = w
            else:
                cur.append(ch)
                used += w
        if cur:
            lines.append("".join(cur))
    return lines or [""]


def _tool(ring: Ring) -> str:
    return ring.action.removeprefix("tool:")


def _summary(ring: Ring) -> str:
    return clean_tool_summary(str(ring.payload.get("summary", ""))).replace("\n", " ")


def _outcome(ring: Ring) -> str:
    would = ring.payload.get("would")
    return f"would {would}" if would else str(ring.payload.get("decision"))


def _flag_style(ring: Ring) -> str:
    if not is_flagged(ring):
        return "dim"
    return "deny" if "deny" in _outcome(ring) else "ask"


def _cost_style(item: dict[str, Any]) -> str:
    usd = (item.get("cost") or {}).get("usd") or 0
    if usd >= 5:
        return "high"
    if usd >= 1:
        return "ask"
    return "dim"


def _seal_token(session: dict[str, Any]) -> Token:
    integrity = session.get("integrity") or {}
    if integrity.get("chain_ok") is False:
        return (f"⚠ tampered #{integrity.get('tampered_at')}", "high")
    if session.get("sealed"):
        return ("🔒 sealed", "ok")
    return ("🔓 unsealed", "dim")


def _session_open(session: dict[str, Any], index: int, state: UiState, auto_open: set[str]) -> bool:
    key = str(session.get("run") or index)
    if key in state.open_sessions:
        return state.open_sessions[key]
    return key in auto_open


def _auto_open_sessions(sessions: list[dict[str, Any]], body_height: int) -> set[str]:
    opened: set[str] = set()
    used = 0
    for idx, session in enumerate(sessions):
        key = str(session.get("run") or idx)
        extra = 1 + (1 if len(session.get("models") or []) > 1 else 0)
        size = extra + len(session.get("nodes", session.get("requests", [])))
        if idx == 0 or used + size <= max(body_height - 1, 6):
            opened.add(key)
            used += size
        else:
            break
    return opened


def _place_tokens(
    x_start: int,
    max_width: int,
    left: list[Token],
    right: list[Token] | None = None,
) -> list[Segment]:
    if max_width <= 0:
        return []
    right_tokens = [t for t in (right or []) if t[0]]
    right_width = sum(_disp_width(t) for t, _ in right_tokens)
    show_right = bool(right_tokens) and right_width + 6 <= max_width
    left_budget = max_width - right_width - 1 if show_right else max_width

    segs: list[Segment] = []
    cur = 0
    for text, style in left:
        if not text:
            continue
        rem = left_budget - cur
        if rem <= 0:
            break
        piece = _clip(text, rem)
        w = _disp_width(piece)
        if piece and cur + w <= left_budget:
            segs.append((x_start + cur, piece, style))
            cur += w

    if show_right:
        rx = x_start + max_width - right_width
        for text, style in right_tokens:
            w = _disp_width(text)
            if rx + w <= x_start + max_width:
                segs.append((rx, text, style))
                rx += w
    return segs


def _build_graph_items(
    sessions: list[dict[str, Any]],
    state: UiState,
    body_height: int,
) -> list[RowItem]:
    if not sessions:
        return [RowItem("empty", [("  No sessions recorded yet.", "dim")])]
    auto_open = _auto_open_sessions(sessions, body_height)
    items: list[RowItem] = []

    for idx, session in enumerate(sessions):
        run_key = str(session.get("run") or idx)
        is_open = _session_open(session, idx, state, auto_open)
        span = session_span(session["start"], session["end"], "–")
        arrow = "▾ " if is_open else "▸ "
        when = f"{session['agent']} · {span}"
        used = session.get("models") or []
        right: list[Token] = []
        if len(used) > 1:
            right.append((f"[{len(used)} models] ", "model"))
        elif session.get("model"):
            right.append((f"[{_clip(str(session['model']), 20)}] ", "model"))
        if session.get("cost_text"):
            right.append((f"{session['cost_text']} ", _cost_style(session)))
        right.append(_seal_token(session))

        items.append(
            RowItem(
                kind="session",
                left=[(arrow, "lane0"), (when, "head" if is_open else "dim")],
                right=right,
                data={"session": session},
                toggle_key=("session", run_key),
            )
        )
        if not is_open:
            continue

        if len(used) > 1:
            parts: list[Token] = [("   ", "dim")]
            for m_idx, model in enumerate(used):
                if m_idx:
                    parts.append((" · ", "dim"))
                parts.append((str(model["model"]), "model"))
                if model.get("text"):
                    parts.append((f" {model['text']}", "text"))
            items.append(RowItem("modelrow", parts, data={"session": session}))

        h_row = _harness_row(session)
        if h_row is not None:
            items.append(h_row)

        for node in session.get("nodes", []):
            kind = node["kind"]
            if kind == "request":
                prompt = f'"{node["text"]}"' if node.get("time") else NO_PROMPT
                left: list[Token] = [(" ", "dim"), ("● ", "lane0")]
                if node.get("time"):
                    left.append((f"{node['time']} ", "dim"))
                left.append((prompt, "head"))
                rchips: list[Token] = []
                if node.get("context_changes"):
                    first_chg = node["context_changes"][0]["label"]
                    more_chg = (
                        f" +{len(node['context_changes']) - 1}"
                        if len(node["context_changes"]) > 1
                        else ""
                    )
                    rchips.append((f"↻ {_clip(first_chg, 18)}{more_chg} ", "ok"))
                if node.get("switched") and node.get("main_model"):
                    rchips.append((f"⇄ {_clip(str(node['main_model']), 16)} ", "model"))
                if node.get("waste"):
                    rchips.append((f"↯ {len(node['waste'])} ", "waste"))
                if node.get("cost_text"):
                    rchips.append((str(node["cost_text"]), _cost_style(node)))
                items.append(RowItem("node", left, rchips, data={"node": node, "session": session}))
            elif kind == "open":
                used_sub = models_text(node.get("models") or [])
                right_sub = [(f" {used_sub}", "model")] if used_sub else []
                items.append(
                    RowItem(
                        "node",
                        [(" ", "dim"), ("│ ", "lane0"), ("├─╮ ", "lane1"), (node["text"], "lane1")],
                        right_sub,
                        data={"node": node, "session": session},
                    )
                )
            elif kind == "more":
                used_sub = models_text(node.get("models") or [])
                right_sub = [(f" {used_sub}", "model")] if used_sub else []
                items.append(
                    RowItem(
                        "node",
                        [
                            (" ", "dim"),
                            ("│ ", "lane0"),
                            ("│ + ", "lane1"),
                            (node["text"], "lane1"),
                        ],
                        right_sub,
                        data={"node": node, "session": session},
                    )
                )
            elif kind == "close":
                items.append(
                    RowItem(
                        "node",
                        [(" ", "dim"), ("│ ", "lane0"), ("├─╯", "lane1")],
                        data={"node": node, "session": session},
                    )
                )
            elif kind == "call":
                level = node.get("level")
                waste = node.get("waste") or []
                accent = level if level else ("waste" if waste else None)
                gutter = ("▎", accent) if accent else (" ", "dim")
                lane = node.get("lane", 0)
                if level:
                    glyph = "✖ " if node.get("blocked") else "● "
                    g_style = level
                elif node.get("ok") is False:
                    glyph = "○ "
                    g_style = "deny"
                else:
                    glyph = "○ "
                    g_style = "lane1" if lane else "lane0"

                left_call: list[Token] = [gutter, ("│ ", "lane0")]
                if lane:
                    left_call.append(("│ ", "lane1"))
                left_call.append((glyph, g_style))
                left_call.append((f"{node['tool']} ", "head" if level else "text"))
                if node.get("text"):
                    left_call.append((str(node["text"]), "text" if level else "dim"))

                badges: list[Token] = []
                if level:
                    badges.append((f" ⚠ {node['rule']}", level))
                if node.get("ok") is False:
                    badges.append((" ✗ failed", "deny"))
                elif node.get("ok") and node.get("shell"):
                    badges.append((" ✓", "ok"))
                if waste:
                    more = f" +{len(waste) - 1}" if len(waste) > 1 else ""
                    badges.append((f" ↯ {waste[0]}{more}", "waste"))

                items.append(
                    RowItem(
                        "node",
                        left_call,
                        badges,
                        data={"node": node, "session": session},
                        accent=accent,
                    )
                )
    return items


FILES_SHOWN = 30


def _file_counts(entry: dict[str, Any]) -> str:
    parts = []
    if entry.get("reads"):
        across = f" in {entry['requests']} req" if entry.get("requests", 0) > 1 else ""
        parts.append(f"read {entry['reads']}×{across}")
    if entry.get("edits"):
        parts.append(f"edited {entry['edits']}×")
    if entry.get("shell"):
        parts.append("sh")
    return " · ".join(parts)


def _build_files_items(
    sessions: list[dict[str, Any]],
    state: UiState,
    body_height: int,
) -> list[RowItem]:
    if not sessions:
        return [RowItem("empty", [("  No sessions recorded yet.", "dim")])]
    auto_open = _auto_open_sessions(sessions, body_height)
    items: list[RowItem] = []

    for idx, session in enumerate(sessions):
        run_key = str(session.get("run") or idx)
        is_open = _session_open(session, idx, state, auto_open)
        span = session_span(session["start"], session["end"], "–")
        arrow = "▾ " if is_open else "▸ "
        files = session.get("files") or []
        reqs = len(session.get("requests") or [])
        noun = "file" if len(files) == 1 else "files"
        right: list[Token] = [(f"{len(files)} {noun} · {reqs} req ", "dim")]
        used = session.get("models") or []
        if len(used) > 1:
            right.append((f"[{len(used)} models]", "model"))
        elif used:
            right.append((f"[{_clip(str(used[0]['model']), 18)}]", "model"))
        items.append(
            RowItem(
                "files_session",
                [(arrow, "lane0"), (f"{session['agent']} · {span}", "head" if is_open else "dim")],
                right,
                data={"session": session},
                toggle_key=("session", run_key),
            )
        )
        if not is_open:
            continue
        multi = len({run["model"] for run in session.get("model_runs") or []}) > 1
        if not files:
            ran = session.get("shell_calls") or 0
            note = (
                f"     no file tools used · {ran} shell commands; files changed inside scripts"
                " aren't visible"
                if ran
                else "     no files read or edited"
            )
            items.append(RowItem("empty", [(note, "dim")]))
        marked = False
        for entry in files[:FILES_SHOWN]:
            if entry.get("outside") and not marked:
                marked = True
                items.append(RowItem("empty", [("     outside the project", "dim")]))
            items.append(
                RowItem(
                    "files_file",
                    [("     ", "dim"), (str(entry["path"]), "text")],
                    [(_file_counts(entry), "ok" if not entry.get("reads") else "lane0")],
                    data={"file": entry, "session": session},
                )
            )
            if multi and entry.get("models"):
                used = " · ".join(f"{m['model']} {m['calls']}" for m in entry["models"])
                items.append(
                    RowItem(
                        "files_file",
                        [("       └ ", "dim"), (used, "model")],
                        data={"file": entry, "session": session},
                    )
                )
        if len(files) > FILES_SHOWN:
            more = len(files) - FILES_SHOWN
            items.append(RowItem("empty", [(f"     +{more} more files", "dim")]))
    return items


def _build_flagged_items(flagged: list[Ring]) -> list[RowItem]:
    if not flagged:
        return [RowItem("empty", [("  No flagged calls.", "ok")])]
    items: list[RowItem] = []
    for ring in reversed(flagged):
        style = _flag_style(ring)
        rule = str(ring.payload["rule"])
        outcome = _outcome(ring)
        left: list[Token] = [
            ("▎", style),
            (f"{_local_clock(ring.ts)} ", "dim"),
            (f"{rule} ({outcome}) ", style),
            (f"{_tool(ring)} ", "head"),
            (_summary(ring), "text"),
        ]
        right: list[Token] = [(f" {agent_of(ring)}", "dim")]
        items.append(RowItem("flagged_call", left, right, data={"ring": ring}, accent=style))
    return items


def _harness_row(session: dict[str, Any]) -> RowItem | None:
    ctx = session.get("context") or {}
    h_items = ctx.get("items") or []
    if not h_items:
        return None
    parts: list[Token] = [("   ", "dim")]
    for idx, item in enumerate(h_items[:6]):
        if idx:
            parts.append(("  ", "dim"))
        icon = _HARNESS_ICONS.get(item.get("kind", ""), "·")
        style = _HARNESS_STYLE.get(item.get("kind", ""), "dim")
        ver = f" {item['version']}" if item.get("version") else ""
        parts.append((f"{icon} {item['name']}{ver}", style))
    if len(h_items) > 6:
        parts.append((f"  +{len(h_items) - 6}", "dim"))
    return RowItem("harness", parts, data={"context": ctx, "session": session})


def _build_insights_items(
    sessions: list[dict[str, Any]],
    state: UiState,
    body_height: int,
) -> list[RowItem]:
    if not sessions:
        return [RowItem("empty", [("  No sessions recorded yet.", "dim")])]
    auto_open = _auto_open_sessions(sessions, body_height)
    items: list[RowItem] = []

    versions = version_stats(sessions)
    if versions:
        v_open = state.open_sessions.get("__versions__", True)
        v_arrow = "▾ " if v_open else "▸ "
        items.append(
            RowItem(
                "versions_header",
                [(v_arrow, "lane0"), ("HARNESS & SKILL VERSIONS", "head" if v_open else "dim")],
                [(f"{len(versions)} tracked", "dim")],
                data={"versions": versions},
                toggle_key=("session", "__versions__"),
            )
        )
        if v_open:
            for entry in versions[:6]:
                icon = _HARNESS_ICONS.get(entry["kind"], "·")
                style = _HARNESS_STYLE.get(entry["kind"], "lane0")
                attr = entry.get("attribution") or ""
                for v_idx, ver in enumerate(entry["versions"]):
                    sha = f" #{ver['sha'][:6]}" if ver.get("sha") else ""
                    attr_txt = f" · {attr}" if attr and v_idx == 0 else ""
                    left_v: list[Token] = [
                        ("  ", "dim"),
                        (f"{icon} {entry['name']} ", style if v_idx == 0 else "dim"),
                        (f"{ver['version']}", "ok" if v_idx == 0 else "lane0"),
                        (f"{sha}{attr_txt}", "dim"),
                    ]
                    cost = ver.get("cost_text") or f"{ver['calls']} calls"
                    avg = f" ({ver['avg_cost_text']}/req)" if ver.get("avg_cost_text") else ""
                    right_v: list[Token] = [
                        (f"{ver['requests']} req · {cost}{avg}", "text"),
                        (f" · ⚡ {ver['friction_reqs']}", "ask" if ver["friction_reqs"] else "ok"),
                    ]
                    delta = ver.get("cost_delta_pct")
                    if delta is not None:
                        arrow_d = "↓" if delta < 0 else "↑"
                        right_v.append((f" {arrow_d}{abs(delta)}%", "ok" if delta < 0 else "deny"))
                    items.append(
                        RowItem(
                            "version_entry",
                            left_v,
                            right_v,
                            data={"entry": entry, "version": ver},
                        )
                    )

    for idx, session in enumerate(sessions):
        run_key = str(session.get("run") or idx)
        is_open = _session_open(session, idx, state, auto_open)
        span = session_span(session["start"], session["end"], "–")
        arrow = "▾ " if is_open else "▸ "
        when = f"{session['agent']} · {span}"
        f_counts = session.get("friction_counts") or {}
        right: list[Token] = []
        if f_counts:
            top = " · ".join(f"{k} {n}" for k, n in list(f_counts.items())[:2])
            right.append((f"⚡ {_clip(top, 26)} ", "ask"))
        if session.get("cost_text"):
            right.append((str(session["cost_text"]), _cost_style(session)))
        items.append(
            RowItem(
                "insights_session",
                [(arrow, "lane0"), (when, "head" if is_open else "dim")],
                right,
                data={"session": session},
                toggle_key=("session", run_key),
            )
        )
        if not is_open:
            continue

        h_row = _harness_row(session)
        if h_row is not None:
            items.append(h_row)

        for req in session.get("requests") or []:
            prompt = f'"{req["prompt"]}"' if req.get("prompt") else NO_PROMPT
            r_left: list[Token] = [("  ", "dim"), (f"{req['number']}. ", "lane0"), (prompt, "head")]
            r_right: list[Token] = []
            if req.get("context_changes"):
                first_chg = req["context_changes"][0]["label"]
                r_right.append((f"↻ {_clip(first_chg, 20)} ", "ok"))
            if req.get("switched") and req.get("main_model"):
                r_right.append((f"⇄ {_clip(str(req['main_model']), 14)} ", "model"))
            r_right.append((f"{req['calls']} calls", "dim"))
            if req.get("cost_text"):
                r_right.append((f" · {req['cost_text']}", _cost_style(req)))
            items.append(
                RowItem(
                    "insights_request",
                    r_left,
                    r_right,
                    data={"request": req, "session": session},
                )
            )
            phases = req.get("phases") or {}
            if phases.get("total"):
                bar_tokens: list[Token] = [("      ", "dim")]
                for phase, width in _bar_cells(phases, 20):
                    bar_tokens.append((_PHASE_GLYPH[phase] * width, _PHASE_STYLE[phase]))
                counts = " · ".join(f"{k} {phases[k]}" for k in PHASES if phases.get(k))
                bar_tokens.append((f"  {counts}", "dim"))
                items.append(
                    RowItem(
                        "insights_request",
                        bar_tokens,
                        data={"request": req, "session": session},
                    )
                )
            friction = req.get("friction") or []
            if friction:
                sev = "deny" if any(f["severity"] == "high" for f in friction) else "ask"
                f_tokens: list[Token] = [("▎", sev), ("     ", "dim")]
                for f_idx, f_item in enumerate(friction):
                    if f_idx:
                        f_tokens.append(("  ", "dim"))
                    st = "deny" if f_item["severity"] == "high" else "ask"
                    f_tokens.append((f"⚡ {f_item['label']}", st))
                items.append(
                    RowItem(
                        "insights_request",
                        f_tokens,
                        data={"request": req, "session": session},
                        accent=sev,
                    )
                )
    return items


def _build_live_items(calls: list[Ring]) -> list[RowItem]:
    if not calls:
        return [RowItem("empty", [("  No tool calls recorded yet.", "dim")])]
    items: list[RowItem] = []
    for ring in reversed(calls):
        flagged = is_flagged(ring)
        style = _flag_style(ring)
        gutter = ("▎", style) if flagged else (" ", "dim")
        left: list[Token] = [
            gutter,
            (f"{_local_clock(ring.ts)} ", "dim"),
            (f"{agent_of(ring):<11} ", "lane0" if not flagged else style),
            (f"{_tool(ring):<8} ", "head" if flagged else "text"),
            (_summary(ring), style if flagged else "dim"),
        ]
        right: list[Token] = [(f" ⚠ {ring.payload['rule']}", style)] if flagged else []
        items.append(
            RowItem(
                "live_call",
                left,
                right,
                data={"ring": ring},
                accent=style if flagged else None,
            )
        )
    return items


def _inspector_lines(item: RowItem | None, width: int) -> list[list[Token]]:
    if item is None or width <= 4:
        return [[("Select a row to inspect details.", "dim")]]
    lines: list[list[Token]] = []

    def add_wrapped(text: str, style: str = "text", prefix: str = "") -> None:
        p_w = _disp_width(prefix)
        for idx, part in enumerate(_wrap(text, max(width - p_w, 4))):
            lead = prefix if idx == 0 else " " * p_w
            row: list[Token] = []
            if lead:
                row.append((lead, "dim"))
            row.append((part, style))
            lines.append(row)

    data = item.data
    if item.kind in ("session", "modelrow", "files_session"):
        session = data["session"]
        span = session_span(session["start"], session["end"], "–")
        lines.append([(f"SESSION · {session['agent']}", "lane0")])
        add_wrapped(f"id: {session.get('run') or '-'}  ({span})", "dim")
        seal_text, seal_style = _seal_token(session)
        lines.append([(seal_text, seal_style)])
        integrity = session.get("integrity") or {}
        if integrity.get("chain_ok") is False:
            add_wrapped("Hash chain mismatch: a ring was modified after it was written.", "deny")
        elif session.get("sealed"):
            add_wrapped(
                "Hash-chained and sealed with a ratcheted key. Verify with `treering verify`.",
                "dim",
            )
        else:
            add_wrapped("Hash-chained but not sealed. Run `treering seal` yourself.", "dim")
        if session.get("cost_text"):
            exact = (session.get("cost") or {}).get("exact")
            note = "exact (agent store)" if exact else "estimated"
            lines.append([(f"cost {session['cost_text']} ", _cost_style(session)), (note, "dim")])
            if session["cost"].get("note"):
                add_wrapped(session["cost"]["note"], "dim")
        used = session.get("models") or []
        if used:
            lines.append([("models:", "head")])
            for model in used:
                cost_part = f"  {model['text']}" if model.get("text") else ""
                add_wrapped(f"{model['model']}{cost_part}", "model", prefix="  ")

    elif item.kind == "node":
        node = data["node"]
        kind = node["kind"]
        if kind == "request":
            title = f"REQUEST · {node['time']}" if node.get("time") else "EARLIER REQUEST"
            lines.append([(title, "lane0")])
            if node.get("text"):
                add_wrapped(str(node["text"]), "head")
            if node.get("cost_text"):
                cost = node.get("cost") or {}
                how = "counted by the agent" if cost.get("exact") else "estimated"
                lines.append([(f"cost {node['cost_text']} ", "ask"), (how, "dim")])
                if cost.get("note"):
                    add_wrapped(cost["note"], "dim")
            for used in node.get("models") or []:
                switched = node.get("switched") and used["model"] == node.get("main_model")
                note = " · switched here" if switched else ""
                m_text = f"{used['model']} {used.get('text', '')}".strip()
                lines.append([(f"model {m_text}", "model"), (note, "dim")])
            for chg in node.get("context_changes") or []:
                sha = f" #{chg['to_sha']}" if chg.get("to_sha") else ""
                add_wrapped(f"↻ {chg['kind']} {chg['label']}{sha}", "ok")
                if chg.get("path"):
                    add_wrapped(str(chg["path"]), "dim", prefix="  ")
            context = (node.get("cost") or {}).get("context") or 0
            if context:
                lines.append([(f"context/turn: {round(context / 1000)}k tokens", "dim")])
            for w in node.get("waste") or []:
                add_wrapped(f"↯ waste: {w}", "waste")
            if node.get("stored"):
                add_wrapped("Read from agent history; not part of the sealed record.", "dim")
            if "seq" in node:
                lock = "🔒 sealed" if node.get("sealed") else "🔓 unsealed"
                lines.append([(f"{lock} ring #{node['seq']} · {node['hash']}…", "dim")])
        elif kind == "call":
            where = " · in subagent" if node.get("lane") else ""
            lines.append([(f"{node['tool']} · {node['time']}{where}", "lane0")])
            if node.get("text"):
                add_wrapped(str(node["text"]), "text", prefix="  ")
            if node.get("level"):
                level = node["level"]
                add_wrapped(f"⚠ {node['rule']} — {node['outcome']}", level)
                if node.get("why"):
                    add_wrapped(str(node["why"]), "dim")
            if node.get("ok") is False:
                lines.append([("✗ failed", "deny")])
            elif node.get("ok"):
                lines.append([("✓ succeeded", "ok")])
            for w in node.get("waste") or []:
                add_wrapped(f"↯ waste: {w}", "waste")
            size = node.get("output_bytes")
            if isinstance(size, int) and size >= BIG_OUTPUT_BYTES:
                add_wrapped(f"large output: {round(size / 1000)} KB added to conversation", "ask")
            if "seq" in node:
                lock = "🔒 sealed" if node.get("sealed") else "🔓 unsealed"
                lines.append([(f"{lock} ring #{node['seq']} · {node['hash']}…", "dim")])
        else:
            lines.append([("SUBAGENT", "lane1")])
            if node.get("text"):
                add_wrapped(str(node["text"]), "lane1")
            for used in node.get("models") or []:
                m_text = f"{used['model']} {used.get('text', '')}".strip()
                lines.append([(f"model {m_text}", "model")])

    elif item.kind == "files_file":
        entry = data["file"]
        lines.append([("FILE", "lane0")])
        add_wrapped(str(entry.get("full") or entry["path"]), "head")
        if entry.get("reads"):
            lines.append([(f"read {entry['reads']}× in {entry['requests']} requests", "text")])
        if entry.get("edits"):
            lines.append([(f"edited {entry['edits']}×", "text")])
        for used in entry.get("models") or []:
            lines.append([(f"{used['model']}: {used['calls']} calls", "model")])
        add_wrapped(
            "Counted across the whole session. Reads at different ranges of the same "
            "file count as reads of that file; searches (Grep, Glob) are not counted.",
            "dim",
        )

    elif item.kind == "insights_session":
        session = data["session"]
        span = session_span(session["start"], session["end"], "–")
        lines.append([(f"INSIGHTS · {session['agent']}", "lane0")])
        add_wrapped(f"id: {session.get('run') or '-'}  ({span})", "dim")
        if session.get("cost_text"):
            lines.append([(f"cost {session['cost_text']}", _cost_style(session))])
            if session["cost"].get("note"):
                add_wrapped(session["cost"]["note"], "dim")
        phases = session.get("phases") or {}
        pct = session.get("pct") or {}
        if phases.get("total"):
            lines.append([("phase mix:", "head")])
            for k in PHASES:
                if phases.get(k):
                    lines.append([(f"  {k:<6} {phases[k]:>3} ({pct[k]}%)", _PHASE_STYLE[k])])
        f_counts = session.get("friction_counts") or {}
        if f_counts:
            lines.append([("friction:", "head")])
            for label, count in f_counts.items():
                add_wrapped(f"⚡ {label}: {count}", "ask", prefix="  ")
        rework = session.get("rework_files") or []
        if rework:
            lines.append([("most re-edited files:", "head")])
            for entry in rework:
                add_wrapped(f"{entry['short']} ×{entry['edits']}", "waste", prefix="  ")

    elif item.kind == "insights_request":
        req = data["request"]
        lines.append([(f"REQUEST #{req.get('number', 0)} · {req.get('time') or ''}", "lane0")])
        if req.get("prompt"):
            add_wrapped(str(req["prompt"]), "head")
        if req.get("cost_text"):
            lines.append([(f"cost {req['cost_text']}", _cost_style(req))])
            if req["cost"].get("note"):
                add_wrapped(req["cost"]["note"], "dim")
        if req.get("main_model"):
            note = " · switched here" if req.get("switched") else ""
            lines.append([(f"model {req['main_model']}", "model"), (note, "dim")])
        for chg in req.get("context_changes") or []:
            sha = f" #{chg['to_sha']}" if chg.get("to_sha") else ""
            add_wrapped(f"↻ {chg['kind']} {chg['label']}{sha}", "ok")
            if chg.get("path"):
                add_wrapped(str(chg["path"]), "dim", prefix="  ")
        phases = req.get("phases") or {}
        pct = req.get("pct") or {}
        if phases.get("total"):
            lines.append([("call breakdown:", "head")])
            for k in PHASES:
                if phases.get(k):
                    lines.append([(f"  {k:<6} {phases[k]:>3} ({pct[k]}%)", _PHASE_STYLE[k])])
        friction = req.get("friction") or []
        if friction:
            lines.append([("diagnosis:", "head")])
            for f_item in friction:
                st = "deny" if f_item["severity"] == "high" else "ask"
                add_wrapped(f"⚡ {f_item['label']}: {f_item['detail']}", st)
                add_wrapped(f"→ {f_item['hint']}", "dim", prefix="  ")
        else:
            lines.append([("✓ no friction signals detected", "ok")])

    elif item.kind == "harness":
        ctx = data["context"]
        lines.append([("ACTIVE HARNESS & SKILLS", "lane0")])
        if ctx.get("mode"):
            lines.append([(f"mode: {ctx['mode']} · bundle #{ctx.get('bundle_sha', '')}", "dim")])
        for entry in ctx.get("items") or []:
            icon = _HARNESS_ICONS.get(entry.get("kind", ""), "·")
            style = _HARNESS_STYLE.get(entry.get("kind", ""), "text")
            ver = f" {entry['version']}" if entry.get("version") else ""
            sha = f" #{entry['sha']}" if entry.get("sha") else ""
            used_tag = " · used" if entry.get("used") else ""
            add_wrapped(f"{icon} {entry['name']}{ver}{sha}{used_tag}", style)
            if entry.get("path"):
                add_wrapped(str(entry["path"]), "dim", prefix="  ")
        lines.append([("press o to open first file", "dim")])

    elif item.kind == "versions_header":
        lines.append([("HARNESS & SKILL VERSIONS", "lane0")])
        add_wrapped(
            "Always-on harnesses and rules score all active requests; skills and MCP servers score "
            "only requests where they were invoked.",
            "dim",
        )

    elif item.kind == "version_entry":
        entry = data["entry"]
        ver = data["version"]
        icon = _HARNESS_ICONS.get(entry["kind"], "·")
        attr = entry.get("attribution") or "always"
        lines.append([(f"{icon} {entry['name']} · {ver['version']}", "head")])
        meta_parts = [
            p
            for p in (f"#{ver['sha']}" if ver.get("sha") else "", entry.get("scope", ""), attr)
            if p
        ]
        if meta_parts:
            lines.append([(" · ".join(meta_parts), "dim")])
        attr_note = (
            "always-on: scored across all active requests"
            if attr == "always"
            else "invoked: scored only on requests that used it"
        )
        add_wrapped(attr_note, "dim")
        if entry.get("path"):
            add_wrapped(str(entry["path"]), "lane0")
        lines.append([(f"sessions: {ver['sessions']} · requests: {ver['requests']}", "text")])
        if ver.get("cost_text"):
            avg = f" ({ver['avg_cost_text']}/req)" if ver.get("avg_cost_text") else ""
            lines.append([(f"spend: {ver['cost_text']}{avg}", "ask")])
        lines.append(
            [(f"avg calls/req: {ver['avg_calls']} · friction: {ver['friction_reqs']}", "text")]
        )
        if ver.get("cost_delta_pct") is not None:
            pct = ver["cost_delta_pct"]
            arrow_d = "↓" if pct < 0 else "↑"
            lines.append(
                [
                    (
                        f"vs previous version: {arrow_d}{abs(pct)}% cost/req",
                        "ok" if pct < 0 else "deny",
                    )
                ]
            )
        if entry.get("path"):
            lines.append([("press o to open file", "dim")])

    elif item.kind in ("flagged_call", "live_call"):
        ring: Ring = data["ring"]
        lines.append([(f"{_tool(ring)} · {_local_clock(ring.ts)} · {agent_of(ring)}", "lane0")])
        add_wrapped(_summary(ring), "text", prefix="  ")
        if is_flagged(ring):
            style = _flag_style(ring)
            rule = str(ring.payload["rule"])
            add_wrapped(f"⚠ {rule} ({_outcome(ring)})", style)
            if _WHY.get(rule):
                add_wrapped(_WHY[rule], "dim")
        else:
            lines.append([(f"decision: {_outcome(ring)}", "dim")])
        lock = "🔒 sealed" if ring.seal else "🔓 unsealed"
        lines.append([(f"{lock} ring #{ring.seq} · {ring.hash[:12]}…", "dim")])

    return lines


def _build_layout(
    rings: list[Ring],
    width: int,
    height: int,
    title: str = "",
    flagged_only: bool = False,
    *,
    state: UiState | None = None,
    integrity: dict[str, Any] | None = None,
    graph_sessions: list[dict[str, Any]] | None = None,
    summary_sessions: list[dict[str, Any]] | None = None,
    insights_sessions: list[dict[str, Any]] | None = None,
) -> tuple[list[list[Segment]], list[RowItem], int | None, int, int]:
    st = state or UiState(tab="flagged" if flagged_only else "graph")
    if flagged_only and state is None:
        st.tab = "flagged"

    calls = [r for r in rings if r.action.startswith("tool:")]
    flagged = [r for r in calls if is_flagged(r)]
    blocked = sum(1 for r in flagged if r.payload.get("decision") == "deny")
    sessions_count = len({r.run_id for r in calls})
    stats = (
        f"{sessions_count} sessions · {len(calls)} calls · "
        f"{len(flagged)} flagged · {blocked} blocked"
    )

    rows: list[list[Segment]] = []
    if height <= 0 or width <= 0:
        return [], [], None, 0, 0

    title_left: list[Token] = [("◉ TreeRing", "title")]
    if width >= 72:
        title_left.append(("  ", "dim"))
        for tab_id, label in TABS:
            if tab_id == "flagged" and flagged:
                label = f"{label}({len(flagged)})"
            style = "tab_active" if st.tab == tab_id else "dim"
            title_left.append((f" {label} ", style))
            title_left.append((" ", "dim"))
    elif title:
        title_left.append((f" {title}", "title"))

    stats_clipped = _clip(stats, max(width - 2, 0))
    stats_w = _disp_width(stats_clipped)
    stats_x = max(width - stats_w - 1, 1)
    header_segs = _place_tokens(1, max(stats_x - 2, 0), title_left)
    if stats_clipped and stats_x + stats_w <= width:
        header_segs.append((stats_x, stats_clipped, "title"))
    rows.append(header_segs)

    if height == 1:
        return rows, [], None, 0, 1

    show_subbar = height >= 5
    show_footer = height >= 3
    chrome = (
        1
        + (2 if show_subbar else 0)
        + (2 if show_footer and height >= 5 else (1 if show_footer else 0))
    )
    body_h = max(height - chrome, 0)

    if show_subbar:
        by_rule = Counter(str(r.payload["rule"]) for r in flagged)
        rule_summary = " · ".join(f"{k} {n}" for k, n in by_rule.most_common())
        if st.tab == "graph":
            legend: list[Token] = [
                ("● ", "lane0"),
                ("request  ", "dim"),
                ("○ ", "lane0"),
                ("call  ", "dim"),
                ("● ", "ask"),
                ("flagged  ", "dim"),
                ("✖ ", "deny"),
                ("blocked/failed  ", "dim"),
                ("○ ", "lane1"),
                ("subagent  ", "dim"),
                ("↯ ", "waste"),
                ("waste  ", "dim"),
                ("$ ", "ask"),
                ("cost", "dim"),
            ]
            rows.append(_place_tokens(1, max(width - 2, 0), legend))
        elif st.tab == "flagged":
            left_bar: list[Token] = [("FLAGGED CALLS", "head")]
            if rule_summary:
                left_bar += [("   ", "dim"), (rule_summary, "dim")]
            rows.append(_place_tokens(1, max(width - 2, 0), left_bar))
        elif st.tab == "files":
            rows.append(
                _place_tokens(
                    1, max(width - 2, 0), [("FILES READ AND EDITED  ", "head"), (title, "dim")]
                )
            )
        elif st.tab == "insights":
            bar_legend: list[Token] = [
                ("█ ", "lane0"),
                ("read  ", "dim"),
                ("█ ", "ok"),
                ("edit  ", "dim"),
                ("█ ", "ask"),
                ("run  ", "dim"),
                ("█ ", "deny"),
                ("fail  ", "dim"),
                ("█ ", "lane1"),
                ("other   ", "dim"),
                ("⚡ ", "ask"),
                ("friction diagnosis", "dim"),
            ]
            rows.append(_place_tokens(1, max(width - 2, 0), bar_legend))
        else:
            rows.append(
                _place_tokens(1, max(width - 2, 0), [("LIVE STREAM  ", "head"), (title, "dim")])
            )
        rows.append([(0, "─" * width, "line")])

    if st.tab == "graph":
        g_sessions = (
            graph_sessions
            if graph_sessions is not None
            else graph_data(rings, days=0, last=8, integrity=integrity, newest_first=True)
        )
        items = _build_graph_items(g_sessions, st, body_h)
    elif st.tab == "files":
        s_sessions = (
            summary_sessions
            if summary_sessions is not None
            else summarize(rings, days=0, last=8, newest_first=True)
        )
        items = _build_files_items(s_sessions, st, body_h)
    elif st.tab == "insights":
        i_sessions = (
            insights_sessions
            if insights_sessions is not None
            else insights_data(rings, days=0, last=8, newest_first=True)
        )
        items = _build_insights_items(i_sessions, st, body_h)
    elif st.tab == "flagged":
        items = _build_flagged_items(flagged)
    else:
        items = _build_live_items(calls)

    if items:
        st.cursor = max(0, min(st.cursor, len(items) - 1))
        if body_h > 0:
            if st.cursor < st.scroll:
                st.scroll = st.cursor
            elif st.cursor >= st.scroll + body_h:
                st.scroll = st.cursor - body_h + 1
            st.scroll = max(0, min(st.scroll, max(len(items) - body_h, 0)))
    else:
        st.cursor = 0
        st.scroll = 0

    has_inspector = st.show_inspector and width >= MIN_SPLIT_WIDTH and body_h >= 4
    split = min(max(width * 62 // 100, MIN_LEFT_WIDTH), width - 28) if has_inspector else width
    left_w = max(split - 3, 1) if has_inspector else max(width - 2, 1)
    right_w = max(width - split - 2, 0) if has_inspector else 0

    right_rows: list[list[Segment]] = []
    if has_inspector:
        selected = items[st.cursor] if items else None
        right_rows.append([(split + 1, _clip("INSPECTOR", right_w), "head")])
        insp = _inspector_lines(selected, right_w)
        show_flagged_box = bool(flagged) and st.tab not in ("flagged", "insights")
        flagged_min = min(len(flagged) + 3, max(body_h // 3, 5)) if show_flagged_box else 0
        insp_limit = max(body_h - 1 - flagged_min, 2)
        for tokens in insp[:insp_limit]:
            right_rows.append(_place_tokens(split + 1, right_w, tokens))
        if show_flagged_box and len(right_rows) + 3 <= body_h:
            right_rows.append([(split + 1, "─" * right_w, "line")])
            by_rule = Counter(str(r.payload["rule"]) for r in flagged)
            counts = " · ".join(f"{k} {n}" for k, n in by_rule.most_common())
            right_rows.append([(split + 1, _clip("FLAGGED", right_w), "head")])
            if len(right_rows) < body_h and counts:
                right_rows.append([(split + 1, _clip(counts, right_w), "dim")])
            for ring in reversed(flagged):
                if len(right_rows) >= body_h:
                    break
                text = (
                    f"{_local_clock(ring.ts)} {ring.payload['rule']} "
                    f"({_outcome(ring)})  {_summary(ring)}"
                )
                right_rows.append([(split + 1, _clip(text, right_w), _flag_style(ring))])

    selected_screen_y: int | None = None
    body_start_y = len(rows)
    for offset in range(body_h):
        row_segs: list[Segment] = []
        idx = st.scroll + offset
        if idx < len(items):
            item = items[idx]
            if idx == st.cursor:
                selected_screen_y = body_start_y + offset
            row_segs.extend(_place_tokens(1, left_w, item.left, item.right))
        if has_inspector:
            row_segs.append((split - 1, "│", "line"))
            if offset < len(right_rows):
                row_segs.extend(right_rows[offset])
        rows.append(row_segs)

    if show_footer:
        if len(rows) + 2 <= height:
            rows.append([(0, "─" * width, "line")])
        if len(rows) < height:
            pos = f"{st.cursor + 1}/{len(items)}" if items else "0/0"
            rows.append(_place_tokens(1, max(width - 2, 0), [(KEYS_HELP, "dim")], [(pos, "dim")]))

    while len(rows) < height:
        rows.append([])
    rows = rows[:height]
    cleaned = [[seg for seg in row if seg[1]] for row in rows]
    return cleaned, items, selected_screen_y, split, body_start_y


def _item_file_path(item: RowItem) -> str:
    data = item.data
    if item.kind == "version_entry":
        return str((data.get("entry") or {}).get("path") or "")
    if item.kind == "harness":
        for entry in (data.get("context") or {}).get("items") or []:
            if entry.get("path"):
                return str(entry["path"])
    if item.kind == "node":
        for chg in (data.get("node") or {}).get("context_changes") or []:
            if chg.get("path"):
                return str(chg["path"])
    if item.kind == "insights_request":
        for chg in (data.get("request") or {}).get("context_changes") or []:
            if chg.get("path"):
                return str(chg["path"])
    return ""


def _open_file(path: str) -> None:
    if not path or not Path(path).exists():
        return
    if sys.platform == "win32" and not (
        shutil.which("grok-build") or shutil.which("cursor") or shutil.which("code")
    ):
        try:
            os.startfile(path)  # type: ignore[attr-defined]  # Windows only
        except OSError:
            pass
        return
    opener = (
        shutil.which("grok-build")
        or shutil.which("cursor")
        or shutil.which("code")
        or ("open" if sys.platform == "darwin" else shutil.which("xdg-open"))
    )
    if not opener:
        return
    try:
        subprocess.Popen(
            [opener, path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return


def build_screen(
    rings: list[Ring],
    width: int,
    height: int,
    title: str = "",
    flagged_only: bool = False,
    *,
    state: UiState | None = None,
    integrity: dict[str, Any] | None = None,
    graph_sessions: list[dict[str, Any]] | None = None,
    summary_sessions: list[dict[str, Any]] | None = None,
    insights_sessions: list[dict[str, Any]] | None = None,
) -> list[list[Segment]]:
    rows, _, _, _, _ = _build_layout(
        rings,
        width,
        height,
        title,
        flagged_only,
        state=state,
        integrity=integrity,
        graph_sessions=graph_sessions,
        summary_sessions=summary_sessions,
        insights_sessions=insights_sessions,
    )
    return rows


def _init_attrs(curses_mod: Any) -> tuple[dict[str, int], dict[str, int], int]:
    curses_mod.use_default_colors()
    rich = curses_mod.has_colors() and curses_mod.COLORS >= 256
    if rich:
        fg_map = {
            "title": (75, True),
            "lane0": (75, False),
            "lane1": (176, False),
            "model": (176, False),
            "ask": (222, True),
            "deny": (204, True),
            "ok": (114, False),
            "waste": (209, False),
            "dim": (246, False),
            "line": (238, False),
            "text": (-1, False),
            "head": (-1, True),
        }
        attrs: dict[str, int] = {}
        sel_attrs: dict[str, int] = {}
        pair_id = 1
        for name, (fg, bold) in fg_map.items():
            curses_mod.init_pair(pair_id, fg, -1)
            attrs[name] = curses_mod.color_pair(pair_id) | (curses_mod.A_BOLD if bold else 0)
            pair_id += 1
            sel_fg = 255 if fg == -1 else (250 if name in ("dim", "line") else fg)
            curses_mod.init_pair(pair_id, sel_fg, 236)
            sel_attrs[name] = curses_mod.color_pair(pair_id) | (curses_mod.A_BOLD if bold else 0)
            pair_id += 1
        curses_mod.init_pair(pair_id, 232, 204)
        attrs["high"] = sel_attrs["high"] = curses_mod.color_pair(pair_id) | curses_mod.A_BOLD
        pair_id += 1
        curses_mod.init_pair(pair_id, 232, 75)
        attrs["tab_active"] = sel_attrs["tab_active"] = (
            curses_mod.color_pair(pair_id) | curses_mod.A_BOLD
        )
        pair_id += 1
        curses_mod.init_pair(pair_id, 255, 236)
        sel_bg = curses_mod.color_pair(pair_id)
        return attrs, sel_attrs, sel_bg

    palette = [
        ("ask", curses_mod.COLOR_YELLOW, True),
        ("deny", curses_mod.COLOR_RED, True),
        ("title", curses_mod.COLOR_CYAN, True),
        ("lane0", curses_mod.COLOR_CYAN, False),
        ("lane1", curses_mod.COLOR_MAGENTA, False),
        ("model", curses_mod.COLOR_MAGENTA, False),
        ("ok", curses_mod.COLOR_GREEN, False),
        ("waste", curses_mod.COLOR_YELLOW, False),
    ]
    attrs = {
        "head": curses_mod.A_BOLD,
        "line": curses_mod.A_DIM,
        "dim": curses_mod.A_DIM,
        "text": 0,
        "high": curses_mod.A_REVERSE | curses_mod.A_BOLD,
        "tab_active": curses_mod.A_REVERSE | curses_mod.A_BOLD,
    }
    for idx, (name, colour, bold) in enumerate(palette, 1):
        curses_mod.init_pair(idx, colour, -1)
        attrs[name] = curses_mod.color_pair(idx) | (curses_mod.A_BOLD if bold else 0)
    sel_attrs = {k: v | curses_mod.A_REVERSE for k, v in attrs.items()}
    return attrs, sel_attrs, curses_mod.A_REVERSE


def _toggle_item(
    item: RowItem, state: UiState, auto_open: set[str], sessions: list[dict[str, Any]]
) -> None:
    if not item.toggle_key:
        return
    kind, key = item.toggle_key
    if kind == "session":
        current = state.open_sessions.get(key, key in auto_open)
        state.open_sessions[key] = not current
    elif kind == "request":
        run_key, _ = key
        newest = str((sessions[0].get("run") if sessions else "") or 0)
        req = item.data.get("request") or {}
        default = run_key == newest or bool(req.get("flagged"))
        state.open_requests[key] = not state.open_requests.get(key, default)


def _file_stamp(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return (st.st_size, st.st_mtime_ns)
    except OSError:
        return None


def _curses() -> Any:
    try:
        import curses
    except ImportError:
        if sys.platform != "win32":
            raise
        from treering import winterm

        return winterm
    return curses


def run(path: Path, poll: float = 0.5) -> None:
    curses = _curses()
    locale.setlocale(locale.LC_ALL, "")

    def loop(screen: Any) -> None:
        curses.curs_set(0)
        screen.keypad(True)
        try:
            curses.mousemask(curses.ALL_MOUSE_EVENTS)
        except curses.error:
            pass
        attrs, sel_attrs, sel_bg = _init_attrs(curses)
        screen.timeout(int(poll * 1000))

        state = UiState()
        last_stamp: tuple[int, int] | None = None
        next_cost_refresh = 0.0
        rings: list[Ring] = []
        integrity: dict[str, Any] = {}
        g_sessions: list[dict[str, Any]] = []
        s_sessions: list[dict[str, Any]] = []
        i_sessions: list[dict[str, Any]] = []

        def reload_log(force: bool = False) -> None:
            nonlocal last_stamp, rings, integrity, g_sessions, s_sessions, i_sessions
            nonlocal next_cost_refresh
            stamp = _file_stamp(path)
            if not force and stamp == last_stamp and rings and time.monotonic() < next_cost_refresh:
                return
            latest = _rings(path)
            if latest is None:
                return
            last_stamp = stamp
            rings = latest
            try:
                log = RingLog(path)
                ok, at = log.verify()
                integrity = {"chain_ok": ok, "tampered_at": at, "rings": len(log)}
            except Exception:
                integrity = {}
            g_sessions = graph_data(rings, days=0, last=8, integrity=integrity, newest_first=True)
            s_sessions = summarize(rings, days=0, last=8, newest_first=True)
            i_sessions = insights_data(rings, days=0, last=8, newest_first=True)
            next_cost_refresh = time.monotonic() + 60

        reload_log(force=True)
        tab_names = [t[0] for t in TABS]

        def current_sessions() -> list[dict[str, Any]]:
            if state.tab == "graph":
                return g_sessions
            if state.tab == "insights":
                return i_sessions
            return s_sessions

        while True:
            reload_log()
            height, width = screen.getmaxyx()
            rows, items, sel_y, split, body_start_y = _build_layout(
                rings,
                width,
                height,
                str(path),
                state=state,
                integrity=integrity,
                graph_sessions=g_sessions,
                summary_sessions=s_sessions,
                insights_sessions=i_sessions,
            )
            screen.erase()
            for y, row in enumerate(rows):
                is_sel = sel_y is not None and y == sel_y
                if is_sel:
                    fill = max(min(split - 1, width) - 1, 0)
                    try:
                        screen.addstr(y, 1, " " * fill, sel_bg)
                    except curses.error:
                        pass
                for x, text, style in row:
                    use_sel = is_sel and x < split - 1
                    attr = (sel_attrs if use_sel else attrs).get(style, 0)
                    try:
                        screen.addstr(y, x, text, attr)
                    except curses.error:
                        continue
            screen.refresh()

            key = screen.getch()
            if key == -1:
                continue
            if key in (ord("q"), ord("Q"), 27):
                return
            if key == ord("1"):
                state.switch_tab("graph")
            elif key == ord("2"):
                state.switch_tab("files")
            elif key == ord("3"):
                state.switch_tab("flagged")
            elif key == ord("4"):
                state.switch_tab("live")
            elif key == ord("5"):
                state.switch_tab("insights")
            elif key in (ord("o"), ord("O")):
                if items and 0 <= state.cursor < len(items):
                    target = _item_file_path(items[state.cursor])
                    if target:
                        _open_file(target)
            elif key in (ord("f"), ord("F")):
                state.switch_tab("graph" if state.tab == "flagged" else "flagged")
            elif key in (9, curses.KEY_RIGHT, ord("l")):
                nxt = (tab_names.index(state.tab) + 1) % len(tab_names)
                state.switch_tab(tab_names[nxt])
            elif key in (curses.KEY_BTAB, curses.KEY_LEFT, ord("h")):
                prv = (tab_names.index(state.tab) - 1) % len(tab_names)
                state.switch_tab(tab_names[prv])
            elif key in (curses.KEY_DOWN, ord("j")):
                state.cursor += 1
            elif key in (curses.KEY_UP, ord("k")):
                state.cursor -= 1
            elif key == curses.KEY_NPAGE:
                state.cursor += max(height - 6, 5)
            elif key == curses.KEY_PPAGE:
                state.cursor -= max(height - 6, 5)
            elif key in (curses.KEY_HOME, ord("g")):
                state.cursor = 0
            elif key in (curses.KEY_END, ord("G")):
                state.cursor = max(len(items) - 1, 0)
            elif key in (10, 13, curses.KEY_ENTER, ord(" ")):
                if items and 0 <= state.cursor < len(items):
                    active_sessions = current_sessions()
                    auto_open = _auto_open_sessions(active_sessions, max(height - 5, 1))
                    _toggle_item(items[state.cursor], state, auto_open, active_sessions)
            elif key in (ord("i"), ord("I")):
                state.show_inspector = not state.show_inspector
            elif key in (ord("a"), ord("A")):
                active_sessions = current_sessions()
                keys = [str(s.get("run") or idx) for idx, s in enumerate(active_sessions)]
                auto_open = _auto_open_sessions(active_sessions, max(height - 5, 1))
                any_closed = any(not state.open_sessions.get(k, k in auto_open) for k in keys)
                for k in keys:
                    state.open_sessions[k] = any_closed
            elif key in (ord("r"), ord("R")):
                reload_log(force=True)
            elif key == curses.KEY_MOUSE:
                try:
                    _, mx, my, _, bstate = curses.getmouse()
                except curses.error:
                    continue
                wheel_up = getattr(curses, "BUTTON4_PRESSED", 0)
                wheel_down = getattr(curses, "BUTTON5_PRESSED", 0)
                if bstate & wheel_up:
                    state.cursor -= 3
                elif bstate & wheel_down:
                    state.cursor += 3
                elif my == 0 and rows:
                    for x, text, _ in rows[0]:
                        if x <= mx < x + _disp_width(text):
                            for tab_id, label in TABS:
                                if label.split()[1] in text:
                                    state.switch_tab(tab_id)
                                    break
                elif my >= body_start_y and mx < split:
                    idx = state.scroll + (my - body_start_y)
                    if 0 <= idx < len(items):
                        clicked_same = idx == state.cursor
                        state.cursor = idx
                        if clicked_same or items[idx].toggle_key:
                            active_sessions = current_sessions()
                            auto_open = _auto_open_sessions(active_sessions, max(height - 5, 1))
                            _toggle_item(items[idx], state, auto_open, active_sessions)

    curses.wrapper(loop)
