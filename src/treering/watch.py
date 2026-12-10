"""`treering watch`: follow the ring log while the agent works."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from treering.hook import clean_tool_summary
from treering.ringlog import Ring, RingLog
from treering.summary import agent_of

SUMMARY_WIDTH = 64
LINE_WIDTH = 38 + SUMMARY_WIDTH
_COLOR = {"deny": "1;31", "ask": "1;33"}
_DIM = "2"


def _paint(text: str, code: str, color: bool) -> str:
    return f"\033[{code}m{text}\033[0m" if color else text


def _local_clock(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts).astimezone().strftime("%H:%M:%S")
    except ValueError:
        return ts[11:19]


def is_flagged(ring: Ring) -> bool:
    return bool(ring.payload.get("rule"))


def format_call(ring: Ring, color: bool = False) -> str | None:
    if not ring.action.startswith("tool:"):
        return None
    p = ring.payload
    summary = clean_tool_summary(str(p.get("summary", ""))).replace("\n", " ")
    if len(summary) > SUMMARY_WIDTH:
        summary = summary[: SUMMARY_WIDTH - 1] + "…"
    tool = ring.action.removeprefix("tool:")
    line = f"{_local_clock(ring.ts)}  {agent_of(ring):<11} {tool:<10} {summary}"
    if not is_flagged(ring):
        return _paint(line, _DIM, color)
    would = p.get("would")
    outcome = f"would {would}" if would else str(p.get("decision"))
    flag = f"⚠ {p['rule']} ({outcome})"
    code = _COLOR.get(str(would or p.get("decision")), _COLOR["ask"])
    return f"{line:<{LINE_WIDTH}} {_paint(flag, code, color)}"


def _emit(line: str) -> None:
    print(line, flush=True)


def _rings(path: Path) -> list[Ring] | None:
    if not path.exists():
        return []
    try:
        return RingLog(path).rings()
    except ValueError:
        return None


def follow(
    path: Path,
    flagged_only: bool = False,
    last: int = 10,
    color: bool = False,
    poll: float = 0.5,
    out: Callable[[str], None] = _emit,
    keep_going: Callable[[], bool] = lambda: True,
) -> None:
    def show(rings: list[Ring]) -> None:
        for ring in rings:
            line = format_call(ring, color)
            if line and (is_flagged(ring) or not flagged_only):
                out(line)

    rings = _rings(path) or []
    calls = [r for r in rings if format_call(r) and (is_flagged(r) or not flagged_only)]
    show(calls[-last:] if last else [])
    seen = len(rings)
    while keep_going():
        time.sleep(poll)
        rings = _rings(path)
        if rings is None or len(rings) <= seen:
            continue
        show(rings[seen:])
        seen = len(rings)
