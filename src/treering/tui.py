"""`treering ui`: a full-screen terminal dashboard over the ring log."""

from __future__ import annotations

import locale
from collections import Counter
from pathlib import Path

from treering.ringlog import Ring
from treering.summary import agent_of
from treering.watch import _local_clock, _rings, is_flagged

Segment = tuple[int, str, str]
MIN_LEFT = 30
LEFT_MARGIN = 4
KEYS_HELP = "q quit   f flagged only   live: updates as the agent works"


def _clip(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    return text[: max(width - 1, 0)] + "…" if width > 0 else ""


def _tool(ring: Ring) -> str:
    return ring.action.removeprefix("tool:")


def _summary(ring: Ring) -> str:
    return str(ring.payload.get("summary", "")).replace("\n", " ")


def _outcome(ring: Ring) -> str:
    would = ring.payload.get("would")
    return f"would {would}" if would else str(ring.payload.get("decision"))


def _style(ring: Ring) -> str:
    if not is_flagged(ring):
        return "dim"
    return "deny" if "deny" in _outcome(ring) else "ask"


def build_screen(
    rings: list[Ring],
    width: int,
    height: int,
    title: str = "",
    flagged_only: bool = False,
) -> list[list[Segment]]:
    calls = [r for r in rings if r.action.startswith("tool:")]
    flagged = [r for r in calls if is_flagged(r)]
    blocked = sum(1 for r in flagged if r.payload.get("decision") == "deny")
    sessions = len({r.run_id for r in calls})
    split = min(max(width * 11 // 20, MIN_LEFT), width)
    right_width = max(width - split - 2, 0)
    body = max(height - 4, 1)

    stats = f"{sessions} sessions · {len(calls)} calls · {len(flagged)} flagged · {blocked} blocked"
    stats = _clip(stats, max(width - 2, 0))
    stats_x = max(width - len(stats) - 1, 1)
    rows: list[list[Segment]] = [
        [
            (1, _clip(f"TreeRing  {title}", stats_x - 3), "title"),
            (stats_x, stats, "title"),
        ],
        [(0, "─" * width, "line")],
    ]

    shown = flagged if flagged_only else calls
    left: list[Segment] = [(1, "FLAGGED CALLS" if flagged_only else "LIVE", "head")]
    left_rows = [left]
    for ring in shown[-(body - 1) :] if body > 1 else []:
        text = f"{_local_clock(ring.ts)} {agent_of(ring):<11} {_tool(ring):<8} {_summary(ring)}"
        mark = f"  ⚠ {ring.payload['rule']}" if is_flagged(ring) else ""
        room = split - LEFT_MARGIN - len(mark)
        line = _clip(_clip(text, room) + mark, split - LEFT_MARGIN)
        left_rows.append([(1, line, _style(ring))])

    by_rule = Counter(str(r.payload["rule"]) for r in flagged)
    right_rows: list[list[Segment]] = [
        [(split + 1, _clip("FLAGGED", right_width), "head")],
        [
            (
                split + 1,
                _clip(" · ".join(f"{k} {n}" for k, n in by_rule.most_common()), right_width),
                "dim",
            )
        ],
    ]
    for ring in reversed(flagged[-(body - 2) :] if body > 2 else []):
        text = (
            f"{_local_clock(ring.ts)} {ring.payload['rule']} ({_outcome(ring)})  {_summary(ring)}"
        )
        right_rows.append([(split + 1, _clip(text, right_width), _style(ring))])

    for i in range(body):
        row: list[Segment] = [(split - 1, "│", "line")]
        if i < len(left_rows):
            row += left_rows[i]
        if i < len(right_rows):
            row += right_rows[i]
        rows.append(row)

    rows.append([(0, "─" * width, "line")])
    rows.append([(1, _clip(KEYS_HELP, width - 2), "dim")])
    return [[segment for segment in row if segment[1]] for row in rows]


def run(path: Path, poll: float = 0.5) -> None:
    import curses

    locale.setlocale(locale.LC_ALL, "")

    def loop(screen: curses.window) -> None:
        curses.curs_set(0)
        curses.use_default_colors()
        for pair, colour in enumerate(
            (curses.COLOR_YELLOW, curses.COLOR_RED, curses.COLOR_CYAN), 1
        ):
            curses.init_pair(pair, colour, -1)
        attrs = {
            "ask": curses.color_pair(1) | curses.A_BOLD,
            "deny": curses.color_pair(2) | curses.A_BOLD,
            "title": curses.color_pair(3) | curses.A_BOLD,
            "head": curses.A_BOLD,
            "line": curses.A_DIM,
            "dim": curses.A_DIM,
        }
        screen.timeout(int(poll * 1000))
        rings: list[Ring] = []
        flagged_only = False
        while True:
            latest = _rings(path)
            if latest is not None:
                rings = latest
            height, width = screen.getmaxyx()
            screen.erase()
            for y, row in enumerate(build_screen(rings, width, height, str(path), flagged_only)):
                for x, text, style in row:
                    try:
                        screen.addstr(y, x, text, attrs[style])
                    except curses.error:
                        continue
            screen.refresh()
            key = screen.getch()
            if key in (ord("q"), ord("Q")):
                return
            if key == ord("f"):
                flagged_only = not flagged_only

    curses.wrapper(loop)
