"""Dollar figures per request: exact where the agent stores them, estimated elsewhere."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

BYTES_PER_TOKEN = 4
BASE_CONTEXT_TOKENS = 20_000
ASSUMED_PRICE_PER_MTOK = {"input": 3.0, "output": 15.0, "cache_read": 0.30}
BIG_CONTEXT_TOKENS = 200_000
MIN_ESTIMATE_SHOWN = 0.05
MAX_NESTING = 8
BANNER_END = "\n---\n"
AUTOMATED_PREFIX = "<system-reminder>"


def opencode_db() -> Path:
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(data_home) / "opencode" / "opencode.db"


def _opencode_family(connection: sqlite3.Connection, session_id: str) -> list[str]:
    family = [session_id]
    frontier = [session_id]
    try:
        for _ in range(MAX_NESTING):
            if not frontier:
                break
            marks = ",".join("?" for _ in frontier)
            rows = connection.execute(
                f"select id from session where parent_id in ({marks})", frontier
            ).fetchall()
            frontier = [row[0] for row in rows if row[0] and row[0] not in family]
            family.extend(frontier)
    except sqlite3.Error:
        return [session_id]
    return family


def opencode_turns(session_id: str | None, db: Path | None = None) -> list[dict[str, Any]]:
    db = db or opencode_db()
    if not session_id or not db.exists():
        return []
    turns = []
    try:
        connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            family = _opencode_family(connection, session_id)
            marks = ",".join("?" for _ in family)
            rows = connection.execute(
                f"select time_created, data, session_id from message "
                f"where session_id in ({marks}) "
                "order by time_created",
                family,
            ).fetchall()
        finally:
            connection.close()
        for created, data, owner in rows:
            message = json.loads(data)
            if message.get("role") != "assistant":
                continue
            tokens = message.get("tokens") or {}
            cache = tokens.get("cache") or {}
            context = sum(int(v or 0) for v in (tokens.get("input"), *cache.values()))
            turns.append(
                {
                    "ms": int(created),
                    "usd": float(message.get("cost") or 0),
                    "context": context,
                    "model": short_model(message.get("modelID")),
                    "session": owner,
                }
            )
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        return []
    return turns


def cursor_db() -> Path:
    if os.environ.get("TREERING_GROK_BUILD_DB"):
        return Path(os.environ["TREERING_GROK_BUILD_DB"])
    if os.environ.get("TREERING_CURSOR_DB"):
        return Path(os.environ["TREERING_CURSOR_DB"])
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config"))
    grok = base / "Grok Build" / "User" / "globalStorage" / "state.vscdb"
    if grok.exists():
        return grok
    return base / "Cursor" / "User" / "globalStorage" / "state.vscdb"


def _cursor_header(connection: sqlite3.Connection, composer_id: str) -> dict[str, Any] | None:
    row = None
    try:
        row = connection.execute(
            "select isSubagent, subagentTypeName, value from composerHeaders where composerId = ?",
            (composer_id,),
        ).fetchone()
    except sqlite3.Error:
        row = None
    if row:
        subagent, col_kind, raw = bool(row[0]), row[1], row[2]
    else:
        try:
            kv = connection.execute(
                "select value from cursorDiskKV where key = ?",
                (f"composerData:{composer_id}",),
            ).fetchone()
        except sqlite3.Error:
            return None
        if not kv or not kv[0]:
            return None
        subagent, col_kind, raw = False, None, kv[0]
    data = json.loads(raw) if raw else {}
    if not isinstance(data, dict):
        return None
    info = data.get("subagentInfo")
    info = info if isinstance(info, dict) else {}
    return {
        "subagent": subagent or bool(info),
        "kind": str(col_kind or info.get("subagentTypeName") or ""),
        "name": str(data.get("name") or ""),
        "parent": info.get("parentComposerId"),
        "root": info.get("rootParentConversationId"),
    }


def cursor_lineage(conversation_id: str | None, db: Path | None = None) -> tuple[str, str] | None:
    db = db or cursor_db()
    if not conversation_id or not db.exists():
        return None
    try:
        connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            head = _cursor_header(connection, conversation_id)
            if not head or (not head["subagent"] and not head["parent"] and not head["root"]):
                return None
            top = str(head["root"] or head["parent"] or "")
            if not top or top == conversation_id:
                return None
            if not head["root"]:
                for _ in range(MAX_NESTING):
                    above = _cursor_header(connection, top)
                    parent = str((above or {}).get("root") or (above or {}).get("parent") or "")
                    if not parent or parent == top:
                        break
                    top = parent
        finally:
            connection.close()
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        return None
    kind, name = head["kind"], head["name"]
    label = f"{kind}: {name}" if kind and name else (kind or name)
    return top, label


def opencode_lineage(session_id: str | None, db: Path | None = None) -> tuple[str, str] | None:
    db = db or opencode_db()
    if not session_id or not session_id.startswith("ses_") or not db.exists():
        return None
    try:
        connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            look_up = "select parent_id, title from session where id = ?"
            row = connection.execute(look_up, (session_id,)).fetchone()
            if not row or not row[0]:
                return None
            top, title = row[0], row[1] or ""
            for _ in range(MAX_NESTING):
                above = connection.execute(look_up, (top,)).fetchone()
                if not above or not above[0]:
                    break
                top = above[0]
        finally:
            connection.close()
    except sqlite3.Error:
        return None
    return top, title


def _clean_prompt(text: str) -> str:
    text = text.strip()
    if text.startswith("[") and BANNER_END in text:
        text = text.rsplit(BANNER_END, 1)[1]
    return " ".join(text.split())


def opencode_prompts(session_id: str | None, db: Path | None = None) -> list[tuple[int, str]]:
    db = db or opencode_db()
    if not session_id or not session_id.startswith("ses_") or not db.exists():
        return []
    query = (
        "select m.id, m.time_created, m.data, p.data from message m "
        "join part p on p.message_id = m.id where m.session_id = ? "
        "order by m.time_created, p.time_created"
    )
    prompts: dict[str, tuple[int, str]] = {}
    try:
        connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            rows = connection.execute(query, (session_id,)).fetchall()
        finally:
            connection.close()
        for message_id, created, message, part in rows:
            if message_id in prompts or json.loads(message).get("role") != "user":
                continue
            piece = json.loads(part)
            if piece.get("type") != "text" or piece.get("synthetic"):
                continue
            text = _clean_prompt(str(piece.get("text") or ""))
            if text and not text.startswith(AUTOMATED_PREFIX):
                prompts[message_id] = (int(created), text)
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        return []
    return list(prompts.values())


def _ms(ts: str) -> float:
    try:
        return datetime.fromisoformat(ts).timestamp() * 1000
    except ValueError:
        return 0.0


def estimate_calls(calls: list[dict[str, Any]]) -> list[float] | None:
    sized = [c for c in calls if c.get("bytes") is not None or c.get("in_bytes") is not None]
    if not sized:
        return None
    price = ASSUMED_PRICE_PER_MTOK
    context = float(BASE_CONTEXT_TOKENS)
    per_call = []
    for call in calls:
        asked = (call.get("in_bytes") or 0) / BYTES_PER_TOKEN
        answered = (call.get("bytes") or 0) / BYTES_PER_TOKEN
        micro_dollars = context * price["cache_read"] + asked * price["output"]
        micro_dollars += answered * price["input"]
        per_call.append(micro_dollars / 1_000_000)
        context += asked + answered
    return per_call


def estimate(calls: list[dict[str, Any]]) -> float | None:
    per_call = estimate_calls(calls)
    return None if per_call is None else sum(per_call)


def by_model(pairs: list[tuple[str, float]], exact: bool) -> list[dict[str, Any]]:
    totals: dict[str, float] = {}
    for model, usd in pairs:
        if model:
            totals[model] = totals.get(model, 0.0) + usd
    return [
        {
            "model": model,
            "usd": round(usd, 4),
            "exact": exact,
            "text": money({"usd": usd, "exact": exact}),
        }
        for model, usd in totals.items()
    ]


def main_model(pairs: list[tuple[str, float]]) -> str:
    best, best_usd = "", -1.0
    for entry in by_model(pairs, True):
        if entry["usd"] >= best_usd:
            best, best_usd = entry["model"], entry["usd"]
    return best


def _by_subagent(triples: list[tuple[str, str, float]], exact: bool) -> dict[str, Any]:
    grouped: dict[str, list[tuple[str, float]]] = {}
    for sub, model, usd in triples:
        if sub and model:
            grouped.setdefault(sub, []).append((model, usd))
    return {sub: by_model(pairs, exact) for sub, pairs in grouped.items()}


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
            own = [t for t in mine if t["session"] == session.get("run")] or mine
            request["models"] = by_model([(t["model"], t["usd"]) for t in mine], True)
            request["main_model"] = main_model([(t["model"], t["usd"]) for t in own])
            inside = [t for t in mine if t["session"] != session.get("run")]
            request["sub_models"] = _by_subagent(
                [(t["session"], t["model"], t["usd"]) for t in inside], True
            )
        session["cost"] = {"usd": round(sum(t["usd"] for t in turns), 4), "exact": True}
        session["models"] = by_model([(t["model"], t["usd"]) for t in turns], True)
        return
    total, priced = 0.0, False
    spent: list[tuple[str, float]] = []
    for request in requests:
        calls = request["_calls"]
        per_call = estimate_calls(calls)
        usd_of = per_call if per_call is not None else [0.0] * len(calls)
        priced_calls = [
            (c.get("model") or "", c.get("sub") or "", usd)
            for c, usd in zip(calls, usd_of, strict=True)
        ]
        own = [(model, usd) for model, sub, usd in priced_calls if not sub]
        everything = [(model, usd) for model, _, usd in priced_calls]
        request["models"] = by_model(everything, False)
        request["main_model"] = main_model(own or everything)
        request["sub_models"] = _by_subagent([(s, m, u) for m, s, u in priced_calls], False)
        spent += everything
        request["cost"] = None
        if per_call is not None:
            usd = sum(per_call)
            request["cost"] = {"usd": round(usd, 4), "exact": False, "context": None}
            total, priced = total + usd, True
    session["cost"] = {"usd": round(total, 4), "exact": False} if priced else None
    session["models"] = by_model(spent, False)


def short_model(model: Any) -> str:
    name = str(model or "").split("@", 1)[0].rsplit("/", 1)[-1]
    return name


def money(cost: dict[str, Any] | None) -> str:
    if not cost:
        return ""
    usd = cost["usd"]
    if not cost["exact"] and usd < MIN_ESTIMATE_SHOWN:
        return ""
    if usd < 0.005:
        return "<$0.01"
    return f"{'' if cost['exact'] else '~'}${usd:,.2f}"
