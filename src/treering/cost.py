"""Dollar figures per request: exact where the agent stores them, estimated elsewhere."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

BYTES_PER_TOKEN = 4
BASE_CONTEXT_TOKENS = 20_000
ASSUMED_PRICE_PER_MTOK = {"input": 3.0, "output": 15.0, "cache_read": 0.30}
BIG_CONTEXT_TOKENS = 200_000
MIN_ESTIMATE_SHOWN = 0.05


def opencode_db() -> Path:
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(data_home) / "opencode" / "opencode.db"


def opencode_turns(session_id: str | None, db: Path | None = None) -> list[dict[str, Any]]:
    db = db or opencode_db()
    if not session_id or not db.exists():
        return []
    turns = []
    try:
        connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            rows = connection.execute(
                "select time_created, data from message where session_id = ? order by time_created",
                (session_id,),
            ).fetchall()
        finally:
            connection.close()
        for created, data in rows:
            message = json.loads(data)
            if message.get("role") != "assistant":
                continue
            tokens = message.get("tokens") or {}
            cache = tokens.get("cache") or {}
            context = sum(int(v or 0) for v in (tokens.get("input"), *cache.values()))
            turns.append(
                {"ms": int(created), "usd": float(message.get("cost") or 0), "context": context}
            )
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        return []
    return turns


def _ms(ts: str) -> float:
    try:
        return datetime.fromisoformat(ts).timestamp() * 1000
    except ValueError:
        return 0.0


def estimate(calls: list[dict[str, Any]]) -> float | None:
    sized = [c for c in calls if c.get("bytes") is not None or c.get("in_bytes") is not None]
    if not sized:
        return None
    price = ASSUMED_PRICE_PER_MTOK
    context = float(BASE_CONTEXT_TOKENS)
    micro_dollars = 0.0
    for call in calls:
        asked = (call.get("in_bytes") or 0) / BYTES_PER_TOKEN
        answered = (call.get("bytes") or 0) / BYTES_PER_TOKEN
        micro_dollars += context * price["cache_read"] + asked * price["output"]
        micro_dollars += answered * price["input"]
        context += asked + answered
    return micro_dollars / 1_000_000


def price_session(session: dict[str, Any], db: Path | None = None) -> None:
    requests = session["requests"]
    turns = opencode_turns(session.get("run"), db)
    if turns:
        starts = [_ms(r["start"]) for r in requests]
        for index, request in enumerate(requests):
            end = starts[index + 1] if index + 1 < len(starts) else float("inf")
            mine = [t for t in turns if starts[index] <= t["ms"] < end]
            request["cost"] = {
                "usd": round(sum(t["usd"] for t in mine), 4),
                "exact": True,
                "context": max((t["context"] for t in mine), default=0),
            }
        session["cost"] = {"usd": round(sum(t["usd"] for t in turns), 4), "exact": True}
        return
    total, priced = 0.0, False
    for request in requests:
        usd = estimate(request["_calls"])
        request["cost"] = None
        if usd is not None:
            request["cost"] = {"usd": round(usd, 4), "exact": False, "context": None}
            total, priced = total + usd, True
    session["cost"] = {"usd": round(total, 4), "exact": False} if priced else None


def money(cost: dict[str, Any] | None) -> str:
    if not cost:
        return ""
    usd = cost["usd"]
    if not cost["exact"] and usd < MIN_ESTIMATE_SHOWN:
        return ""
    if usd < 0.005:
        return "<$0.01"
    return f"{'' if cost['exact'] else '~'}${usd:,.2f}"
