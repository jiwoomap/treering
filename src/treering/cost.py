"""Dollar figures per request: exact where the agent stores them, estimated elsewhere."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from math import isfinite
from pathlib import Path
from statistics import median
from typing import Any

from treering.codex import codex_responses
from treering.codex_usage import reported_usd

BYTES_PER_TOKEN = 4
BASE_CONTEXT_TOKENS = 20_000
ASSUMED_PRICE_PER_MTOK = {"input": 3.0, "output": 15.0, "cache_read": 0.30}
CACHE_WRITE_RATE = 1.25  # of the input price, when no price is listed
# Codex's `service_tier`: the mode it is listed under, and what it multiplies the price by.
FASTER_TIERS = {
    "priority": ("fast", 2.0),
    "fast": ("fast", 2.0),
    "ultrafast": ("ultrafast", 6.0),
}
BIG_CONTEXT_TOKENS = 200_000
MIN_ESTIMATE_SHOWN = 0.05
MAX_NESTING = 8
BANNER_END = "\n---\n"
AUTOMATED_PREFIX = "<system-reminder>"
SAMPLE_SLACK_MS = 2_000
DAY_MS = 86_400_000
USAGE_KEY = "aiSettings.enterprisePlanUsageSnapshot"
EFFORT_LEVELS = frozenset({"minimal", "low", "medium", "high", "xhigh", "max"})
EFFORT_PARAM_IDS = frozenset({"effort", "reasoning_effort", "reasoning"})
Billed = dict[tuple[int, str], dict[str, Any]]


def _connect_read_only(db: str | Path) -> sqlite3.Connection:
    # A file: URI built from a bare path breaks on Windows drive letters and on any
    # path holding `?`, `#` or `%`; as_uri() percent-encodes it on every platform.
    return sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)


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
        connection = _connect_read_only(db)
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
                    "effort": str(message.get("variant") or "").lower(),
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
        connection = _connect_read_only(db)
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
        connection = _connect_read_only(db)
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
        connection = _connect_read_only(db)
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


def _stamp(value: Any) -> float:
    return float(value) if isinstance(value, int | float) else _ms(str(value))


def effort_from_model(model: str) -> str:
    parts = str(model or "").lower().replace("_", "-").split("-")
    for token in reversed(parts):
        if token in EFFORT_LEVELS:
            return token
    return ""


def cursor_effort(conversation_id: str | None, db: Path | None = None) -> str:
    db = db or cursor_db()
    if not conversation_id or not db.exists():
        return ""
    try:
        connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            row = connection.execute(
                "select value from cursorDiskKV where key = ?",
                (f"composerData:{conversation_id}",),
            ).fetchone()
        finally:
            connection.close()
        if not row or not row[0]:
            return ""
        data = json.loads(row[0])
        selected = (data.get("modelConfig") or {}).get("selectedModels") or []
        for entry in selected:
            for param in entry.get("parameters") or []:
                if str(param.get("id") or "").lower() in EFFORT_PARAM_IDS:
                    val = str(param.get("value") or "").strip().lower()
                    if val:
                        return val
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        return ""
    return ""


def cursor_contexts(
    conversation_id: str | None, db: Path | None = None
) -> tuple[list[tuple[float, int]], int]:
    db = db or cursor_db()
    if not conversation_id or not db.exists():
        return [], 0
    query = (
        "select json_extract(value, '$.createdAt'), "
        "json_extract(value, '$.contextWindowStatusAtCreation.tokensUsed') "
        "from cursorDiskKV where key >= ? and key < ? and json_extract(value, '$.type') = 1"
    )
    prefix = f"bubbleId:{conversation_id}"
    try:
        connection = _connect_read_only(db)
        try:
            rows = connection.execute(query, (prefix + ":", prefix + ";")).fetchall()
            latest = connection.execute(
                "select json_extract(value, '$.contextTokensUsed') from cursorDiskKV where key = ?",
                (f"composerData:{conversation_id}",),
            ).fetchone()
        finally:
            connection.close()
        samples = sorted((_stamp(at), int(used)) for at, used in rows if at and used)
        return [s for s in samples if s[0]], int((latest or (0,))[0] or 0)
    except (sqlite3.Error, ValueError, TypeError):
        return [], 0


def cursor_billing(db: Path | None = None) -> dict[tuple[int, str], dict[str, Any]]:
    db = db or cursor_db()
    if not db.exists():
        return {}
    billed: dict[tuple[int, str], dict[str, Any]] = {}
    try:
        connection = _connect_read_only(db)
        try:
            row = connection.execute(
                "select value from ItemTable where key = ?", (USAGE_KEY,)
            ).fetchone()
        finally:
            connection.close()
        if not row or not row[0]:
            return {}
        raw = row[0].decode("utf-8") if isinstance(row[0], bytes) else row[0]
        for chart in json.loads(raw).get("charts") or []:
            fetched = float(chart.get("fetchedAt") or 0)
            for entry in json.loads(chart.get("response") or "{}").get("dailySpend") or []:
                key = (int(entry["day"]), str(entry["category"]))
                if key in billed and billed[key]["fetched"] > fetched:
                    continue
                billed[key] = {
                    "usd": float(entry.get("spendCents") or 0) / 100,
                    "tokens": int(entry.get("totalTokens") or 0),
                    "complete": key[0] + DAY_MS <= fetched,
                    "fetched": fetched,
                }
    except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
        return {}
    return billed


def _is_variant(category: str, model: str) -> bool:
    rest = category.removeprefix(model)
    if not category.startswith(model):
        return False
    return not rest or (rest[0] == "-" and not rest[1:2].isdigit())


def _billed_by_model(billing: dict[tuple[int, str], dict[str, Any]], models: set[str]) -> Billed:
    days: Billed = {}
    for (day, category), entry in billing.items():
        matches = (model for model in models if _is_variant(category, model))
        model = max(matches, key=len, default=None)
        if model is None:
            continue
        bucket = days.setdefault((day, model), {"usd": 0.0, "tokens": 0, "complete": True})
        bucket["usd"] += entry["usd"]
        bucket["tokens"] += entry["tokens"]
        bucket["complete"] = bucket["complete"] and entry["complete"]
    return days


def _billed_rate(billed: Billed, day: int, model: str) -> float | None:
    bucket = billed.get((day, model))
    if bucket and bucket["tokens"]:
        return bucket["usd"] / bucket["tokens"]
    return None


def price_table_path() -> Path:
    cache_home = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(cache_home) / "opencode" / "models.json"


@lru_cache(maxsize=2)
def _price_table(path: str, stamp: float) -> dict[str, dict[str, float]]:
    listed: dict[str, list[dict[str, Any]]] = {}
    table: dict[str, dict[str, float]] = {}
    cached_share = ASSUMED_PRICE_PER_MTOK["cache_read"] / ASSUMED_PRICE_PER_MTOK["input"]
    try:
        providers = json.loads(Path(path).read_text(encoding="utf-8"))
        for provider in providers.values():
            for model_id, model in (provider.get("models") or {}).items():
                listing = model.get("cost") or {}
                if listing.get("input") and listing.get("output"):
                    listed.setdefault(short_model(model_id), []).append(listing)
        for name, listings in listed.items():
            price = {f: median(float(c[f]) for c in listings) for f in ("input", "output")}
            cached = [float(c["cache_read"]) for c in listings if c.get("cache_read")]
            price["cache_read"] = median(cached) if cached else price["input"] * cached_share
            table[name] = price
    except (OSError, ValueError, TypeError, AttributeError):
        return {}
    return table


def table_price(model: str) -> dict[str, float] | None:
    path = price_table_path()
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return None
    return _price_table(str(path), stamp).get(model)


@lru_cache(maxsize=2)
def _openai_listings(path: str, stamp: float) -> dict[str, dict[str, Any]]:
    try:
        listed = json.loads(Path(path).read_text(encoding="utf-8"))["openai"]["models"]
        return {short_model(name): model for name, model in listed.items()}
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return {}


def openai_price(model: str, context: int = 0, tier: str = "") -> dict[str, float]:
    """OpenAI's own price for one response: its long-context rate when the input is over the
    model's limit, times what a faster `tier` costs."""
    path = price_table_path()
    try:
        listing = _openai_listings(str(path), path.stat().st_mtime).get(model) or {}
    except OSError:
        listing = {}
    try:
        cost = listing["cost"]
        base = float(cost["input"])
        long = [t for t in cost.get("tiers") or [] if context > t["tier"]["size"]]
        rate = max(long, key=lambda t: t["tier"]["size"], default=cost)
        price = {f: float(rate[f]) for f in ("input", "output")}
        for field, share in (("cache_read", 0.1), ("cache_write", CACHE_WRITE_RATE)):
            price[field] = float(rate.get(field) or price["input"] * share)
    except (KeyError, TypeError, ValueError, AttributeError):
        listing, price = {}, dict(table_price(model) or ASSUMED_PRICE_PER_MTOK)
        price.setdefault("cache_write", price["input"] * CACHE_WRITE_RATE)
        base = price["input"]
    faster = FASTER_TIERS.get(tier)
    if faster is None:
        return price
    mode, times = faster
    try:
        times = float(listing["experimental"]["modes"][mode]["cost"]["input"]) / base
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        pass
    return {field: usd * times for field, usd in price.items()}


def _turns(calls: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    turns: list[list[dict[str, Any]]] = []
    busy_until = 0.0
    for call in calls:
        began = _ms(call.get("ts") or "")
        same_use = bool(turns and call.get("use")) and call["use"] == turns[-1][-1].get("use")
        if turns and (same_use or (began and began < busy_until)):
            turns[-1].append(call)
        else:
            turns.append([call])
            busy_until = 0.0
        busy_until = max(busy_until, _ms(call.get("done") or ""))
    return turns


def _spread(calls: list[dict[str, Any]], start: float, end: float | None) -> None:
    turns = _turns(calls)
    context = start
    for index, turn in enumerate(turns):
        if end:
            context = start + (end - start) * index / len(turns)
        for call in turn:
            asked = (call.get("in_bytes") or 0) / BYTES_PER_TOKEN
            answered = (call.get("bytes") or 0) / BYTES_PER_TOKEN
            call["tokens"] = (context / len(turn), asked, answered)
        if not end:
            context += sum(sum(call["tokens"][1:]) for call in turn)


def _request_spans(session: dict[str, Any]) -> list[tuple[float, float | None]]:
    samples, latest = cursor_contexts(session.get("run"))
    starts = [_ms(r["start"]) for r in session["requests"]]
    matched: dict[int, int] = {}
    for at, used in samples:
        begun = [i for i, start in enumerate(starts) if start <= at + SAMPLE_SLACK_MS]
        if begun:
            matched.setdefault(min(begun, key=lambda i: abs(starts[i] - at)), used)
    spans: list[tuple[float, float | None]] = []
    for index, start in enumerate(starts):
        earlier = [used for at, used in samples if at < start]
        begin = matched.get(index) or (earlier[-1] if earlier else BASE_CONTEXT_TOKENS)
        after = matched.get(index + 1) if index + 1 < len(starts) else latest
        spans.append((float(begin), float(after) if after and after > begin else None))
    return spans


def _price_grok_build(session: dict[str, Any], billed: Billed) -> None:
    for request, (start, end) in zip(session["requests"], _request_spans(session), strict=True):
        streams: dict[str, list[dict[str, Any]]] = {}
        for call in request["_calls"]:
            streams.setdefault(call.get("sub") or "", []).append(call)
        for sub, calls in streams.items():
            _spread(calls, BASE_CONTEXT_TOKENS if sub else start, None if sub else end)
        for call in request["_calls"]:
            shared, asked, answered = call.pop("tokens")
            model = call.get("model") or ""
            day = int(_ms(call.get("ts") or "") // DAY_MS) * DAY_MS
            rate = _billed_rate(billed, day, model)
            if rate is not None:
                call["usd"] = (shared + asked + answered) * rate
                call["billed"] = (day, model)
                continue
            price = table_price(model)
            call["fallback"] = "list" if price else "assumed"
            price = price or ASSUMED_PRICE_PER_MTOK
            micro_dollars = shared * price["cache_read"] + asked * price["output"]
            call["usd"] = (micro_dollars + answered * price["input"]) / 1_000_000


def _turn_usd(usage: dict[str, Any], billed: Billed) -> dict[str, Any]:
    model = str(usage.get("model") or "")
    day = int(_ms(usage.get("ts") or "") // DAY_MS) * DAY_MS
    fed, said = usage.get("input", 0), usage.get("output", 0)
    turn: dict[str, Any] = {"model": model}
    rate = _billed_rate(billed, day, model)
    if rate is not None:
        return turn | {"usd": (fed + said) * rate, "billed": (day, model)}
    price = table_price(model)
    turn["fallback"] = "list" if price else "assumed"
    price = price or ASSUMED_PRICE_PER_MTOK
    read = usage.get("cache_read", 0)
    micro_dollars = max(fed - read, 0) * price["input"] + read * price["cache_read"]
    micro_dollars += said * price["output"]
    return turn | {"usd": micro_dollars / 1_000_000}


def _use_reported_usage(session: dict[str, Any], billed: Billed) -> None:
    for request in session["requests"]:
        usage = request.get("_usage")
        if not usage:
            continue
        request["_turn"] = [_turn_usd(u, billed) for u in usage]
        for call in request["_calls"]:
            if not call.get("sub"):
                call["usd"] = 0.0
                call.pop("billed", None)
                call.pop("fallback", None)


def _cap_at_billed(sessions: list[dict[str, Any]], billed: Billed) -> None:
    groups: dict[Any, list[dict[str, Any]]] = {}
    for session in sessions:
        for request in session["requests"]:
            for call in request["_calls"] + request.get("_turn", []):
                if call.get("billed"):
                    groups.setdefault(call["billed"], []).append(call)
    for key, calls in groups.items():
        bucket = billed.get(key)
        total = sum(call["usd"] for call in calls)
        if bucket and bucket["complete"] and total > bucket["usd"]:
            for call in calls:
                call["usd"] *= bucket["usd"] / total


def price_sessions(sessions: list[dict[str, Any]]) -> None:
    grok_build = [s for s in sessions if s.get("agent") == "grok-build"]
    if grok_build:
        models = {
            item["model"]
            for session in grok_build
            for request in session["requests"]
            for item in request["_calls"] + request["_usage"]
            if item.get("model")
        }
        billed = _billed_by_model(cursor_billing(), models)
        for session in grok_build:
            _price_grok_build(session, billed)
            _use_reported_usage(session, billed)
        _cap_at_billed(grok_build, billed)
    unpriced = _price_codex([s for s in sessions if s.get("agent") == "codex"])
    for session in [s for s in sessions if s.get("agent") != "codex"] + unpriced:
        price_session(session)


def _price_codex(sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Price Codex sessions from their tokens, or from what the person's Codex account reports
    where it does. Returns the sessions that have no tokens to go by."""
    turns_of = [(session, codex_turns(session.get("run"))) for session in sessions]
    tokens: dict[str, int] = {}
    estimated: dict[str, float] = {}
    for turn in (t for _, turns in turns_of for t in turns):
        thread = turn["session"]
        if not turn["plan"]:  # an API key has no account to ask
            continue
        tokens[thread] = tokens.get(thread, 0) + turn["tokens"]
        estimated[thread] = estimated.get(thread, 0.0) + turn["usd"]
    reported = reported_usd(tokens) if tokens else {}
    unpriced = []
    for session, turns in turns_of:
        if not turns:
            unpriced.append(session)
            continue
        for turn in turns:
            thread = turn["session"]
            if thread in reported and estimated[thread]:
                turn["usd"] *= reported[thread] / estimated[thread]
        _apply_turns(session, turns, False)
        costs = [r["cost"] for r in session["requests"]]
        for cost in (session["cost"], *costs):
            cost["counted"] = True
        if all(turn["session"] in reported for turn in turns):
            for cost in costs:
                cost["note"] = "estimated share of what your Codex account reports"
            rest = session["cost"].get("note")
            note = "as reported by your Codex account"
            session["cost"] |= {"exact": True, "note": f"{note}; {rest}" if rest else note}
            if len(session["models"]) == 1:
                session["models"] = by_model([(t["model"], t["usd"]) for t in turns], True)
    return unpriced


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


def claude_dir() -> Path:
    if os.environ.get("TREERING_CLAUDE_DIR"):
        return Path(os.environ["TREERING_CLAUDE_DIR"])
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        return Path(os.environ["CLAUDE_CONFIG_DIR"])
    return Path.home() / ".claude"


def _claude_transcript(session_id: str | None, base: Path | None = None) -> Path | None:
    if not session_id or any(ch in session_id for ch in ("/", "\\", "..")):
        return None
    projects = (base or claude_dir()) / "projects"
    if not projects.is_dir():
        return None
    try:
        for entry in projects.iterdir():
            candidate = entry / f"{session_id}.jsonl"
            if candidate.is_file():
                return candidate
    except OSError:
        return None
    return None


def _claude_model_price(model: str) -> dict[str, float]:
    listed = table_price(model)
    if listed:
        return {**listed, "cache_write": listed["input"] * 1.25}
    lower = model.lower()
    if "haiku" in lower:
        return {"input": 0.8, "output": 4.0, "cache_read": 0.08, "cache_write": 1.0}
    if "opus" in lower:
        return {"input": 5.0, "output": 25.0, "cache_read": 0.50, "cache_write": 6.25}
    return {"input": 3.0, "output": 15.0, "cache_read": 0.30, "cache_write": 3.75}


def claude_prompts(session_id: str | None, base: Path | None = None) -> list[tuple[float, str]]:
    """Read raw user prompt timestamps and text from a Claude Code transcript."""
    path = _claude_transcript(session_id, base)
    if path is None:
        return []
    prompts: list[tuple[float, str]] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if obj.get("type") != "user":
            continue
        content = (obj.get("message") or {}).get("content")
        if isinstance(content, str):
            text = content.strip()
        elif isinstance(content, list):
            parts = [
                str(block.get("text") or "")
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            ]
            text = "\n".join(p for p in parts if p).strip()
        else:
            continue
        ms = _ms(str(obj.get("timestamp") or ""))
        if text and ms:
            prompts.append((ms, text))
    prompts.sort(key=lambda item: item[0])
    return prompts


@dataclass(frozen=True)
class ClaudeTotals:
    """Session amounts reported by Claude Code, including background models."""

    usd: float
    models: dict[str, float]


def _amount(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if isfinite(value) and value >= 0 else None


def _claude_totals(state: dict[str, Any], turns: list[dict[str, Any]]) -> ClaudeTotals | None:
    if not state or state.get("hasUnknownModelCost"):
        return None
    models: dict[str, float] = {}
    usage = state.get("modelUsage") or {}
    if isinstance(usage, dict):
        for name, info in usage.items():
            usd = _amount(info.get("costUSD")) if isinstance(info, dict) else None
            model = short_model(name)
            if usd is not None and model and model != "<synthetic>":
                models[model] = models.get(model, 0.0) + usd
    total = _amount(state.get("totalCostUSD"))
    if total is None:
        if not models or len(models) != len(usage) or any(t["model"] not in models for t in turns):
            return None
        total = sum(models.values())
    return ClaudeTotals(total, models)


def _allocate_claude_cost(turns: list[dict[str, Any]], totals: ClaudeTotals) -> None:
    groups: dict[str | None, list[dict[str, Any]]] = {}
    for turn in turns:
        name = turn["model"]
        groups.setdefault(name if name in totals.models else None, []).append(turn)
    remaining = max(0.0, totals.usd - sum(totals.models.values()))
    for model, group in groups.items():
        target = totals.models[model] if model is not None else remaining
        raw = sum(t["usd"] for t in group)
        for turn in group:
            turn["usd"] = target * turn["usd"] / raw if raw else target / len(group)


def claude_turns(
    session_id: str | None, base: Path | None = None
) -> tuple[list[dict[str, Any]], ClaudeTotals | None]:
    """Separate estimated turn shares from the latest complete session totals. Subagents have
    transcripts of their own, in `<session>/subagents/agent-<id>.jsonl`."""
    path = _claude_transcript(session_id, base)
    if path is None:
        return [], None
    by_id, cost_state = _transcript_turns(path, session_id, session_id)
    for sub in sorted((path.with_suffix("") / "subagents").glob("*.jsonl")):
        found, _ = _transcript_turns(sub, session_id, sub.stem.removeprefix("agent-"))
        by_id = found | by_id  # a forked subagent's file may repeat its parent's responses

    turns = sorted(by_id.values(), key=lambda t: t["ms"])
    totals = _claude_totals(cost_state, turns)
    if totals:
        _allocate_claude_cost(turns, totals)
    return turns, totals


def _transcript_turns(
    path: Path, session_id: str | None, owner: str | None
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """One transcript's model responses by message id, and the totals it ends with."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}, {}

    by_id: dict[str, dict[str, Any]] = {}
    cost_state: dict[str, Any] = {}
    for line in lines:
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        kind = obj.get("type")
        if kind == "cost-state":
            if obj.get("sessionId", session_id) == session_id:
                cost_state = obj
            continue
        if kind != "assistant":
            continue
        msg = obj.get("message") or {}
        usage = msg.get("usage")
        if not isinstance(usage, dict):
            continue
        mid = str(msg.get("id") or obj.get("requestId") or obj.get("uuid") or "")
        ms = _ms(str(obj.get("timestamp") or ""))
        if not mid or not ms:
            continue
        model = short_model(msg.get("model"))
        if model == "<synthetic>":
            continue
        cost_state = {}
        inp = int(usage.get("input_tokens") or 0)
        out = int(usage.get("output_tokens") or 0)
        read = int(usage.get("cache_read_input_tokens") or 0)
        write = int(usage.get("cache_creation_input_tokens") or 0)
        price = _claude_model_price(model)
        est = (
            inp * price["input"]
            + out * price["output"]
            + read * price["cache_read"]
            + write * price["cache_write"]
        ) / 1_000_000
        by_id[mid] = {
            "ms": ms,
            "usd": est,
            "context": inp + read + write,
            "model": model,
            "session": owner,
        }
    return by_id, cost_state


def codex_turns(session_id: str | None, base: Path | None = None) -> list[dict[str, Any]]:
    """Each model response of a Codex session and its subagents, priced from its tokens."""
    turns = []
    for response in codex_responses(session_id, base):
        usage, model = response["usage"], short_model(response["model"])
        sent, cached = usage["input"], usage["cached"]  # `input` counts the cached ones too
        # Codex credits have no charge for writing the cache; an API key pays for it.
        written = 0 if response["plan"] else usage["written"]
        price = openai_price(model, sent, response["tier"])
        turns.append(
            {
                "ms": _ms(response["ts"]),
                "usd": (
                    max(sent - cached - written, 0) * price["input"]
                    + cached * price["cache_read"]
                    + written * price["cache_write"]
                    + usage["output"] * price["output"]
                )
                / 1_000_000,
                "context": sent,
                "tokens": sent + usage["output"],
                "plan": response["plan"],
                "model": model,
                "effort": response["effort"],
                "session": response["thread"],
            }
        )
    turns.sort(key=lambda t: t["ms"])
    return turns


def _apply_turns(
    session: dict[str, Any],
    turns: list[dict[str, Any]],
    exact: bool,
    totals: ClaudeTotals | None = None,
) -> None:
    requests = session["requests"]
    starts = [_ms(r["start"]) for r in requests]
    assigned = 0.0
    for index, request in enumerate(requests):
        end = starts[index + 1] if index + 1 < len(starts) else float("inf")
        mine = [t for t in turns if starts[index] <= t["ms"] < end]
        usd = sum(t["usd"] for t in mine)
        assigned += usd
        request["cost"] = {
            "usd": round(usd, 4),
            "exact": exact,
            "context": max((t["context"] for t in mine), default=0),
        }
        if not exact:
            request["cost"]["note"] = (
                "estimated share of Claude Code session cost" if totals else "estimated from tokens"
            )
        own = [t for t in mine if t["session"] == session.get("run")] or mine
        request["models"] = by_model([(t["model"], t["usd"]) for t in mine], exact)
        request["main_model"] = main_model([(t["model"], t["usd"]) for t in own])
        efforts = [t.get("effort") for t in own if t.get("effort")]
        if efforts:
            request["effort"] = str(efforts[-1])
        inside = [t for t in mine if t["session"] != session.get("run")]
        request["sub_models"] = _by_subagent(
            [(t["session"], t["model"], t["usd"]) for t in inside], exact
        )
    total = totals.usd if totals else sum(t["usd"] for t in turns)
    cost: dict[str, Any] = {"usd": round(total, 4), "exact": exact or totals is not None}
    unassigned = round(total - assigned, 4)
    if unassigned > 0:
        cost["unassigned_usd"] = unassigned
        reason = "before the first recorded request" if exact else "not attributed to requests"
        label = money({"usd": unassigned, "exact": cost["exact"]})
        cost["note"] = f"includes {label} {reason}" if label else f"some spend {reason}"
    session["cost"] = cost
    if totals and totals.models:
        session["models"] = by_model(list(totals.models.items()), True)
    else:
        session["models"] = by_model([(t["model"], t["usd"]) for t in turns], exact)


def _rate_note(fallbacks: set[str]) -> str:
    if fallbacks:
        return f"missing daily billing data; used {' and '.join(sorted(fallbacks))} rates"
    return "estimated using the model's daily billed rate"


def price_session(session: dict[str, Any], db: Path | None = None) -> None:
    requests = session["requests"]
    turns = opencode_turns(session.get("run"), db)
    if turns:
        _apply_turns(session, turns, True)
        return
    if session.get("agent") == "claude-code":
        cc_turns, totals = claude_turns(session.get("run"))
        if cc_turns or totals:
            _apply_turns(session, cc_turns, False, totals)
            return
    total, priced = 0.0, False
    spent: list[tuple[str, float]] = []
    fallbacks: set[str] = set()
    for request in requests:
        calls = request["_calls"]
        preset = bool(calls) and all("usd" in c for c in calls)
        per_call = [c["usd"] for c in calls] if preset else estimate_calls(calls)
        usd_of = per_call if per_call is not None else [0.0] * len(calls)
        turn = request.get("_turn") or []
        priced_calls = [
            (c.get("model") or "", c.get("sub") or "", usd)
            for c, usd in zip(calls, usd_of, strict=True)
        ] + [(t["model"], "", t["usd"]) for t in turn]
        own = [(model, usd) for model, sub, usd in priced_calls if not sub]
        everything = [(model, usd) for model, _, usd in priced_calls]
        request["models"] = by_model(everything, False)
        request["main_model"] = main_model(own or everything)
        request["sub_models"] = _by_subagent([(s, m, u) for m, s, u in priced_calls], False)
        spent += everything
        request["cost"] = None
        if per_call is not None or turn:
            usd = sum(per_call or []) + sum(t["usd"] for t in turn)
            request["cost"] = {"usd": round(usd, 4), "exact": False, "context": None}
            if turn:
                request["cost"]["reported"] = True
            if session.get("agent") == "grok-build":
                sources = {item["fallback"] for item in calls + turn if item.get("fallback")}
                request["cost"]["note"] = _rate_note(sources)
                fallbacks.update(sources)
            total, priced = total + usd, True
    session["cost"] = {"usd": round(total, 4), "exact": False} if priced else None
    if fallbacks:
        session["cost"]["note"] = _rate_note(fallbacks)
    session["models"] = by_model(spent, False)


def short_model(model: Any) -> str:
    name = str(model or "").split("@", 1)[0].rsplit("/", 1)[-1]
    return name


def money(cost: dict[str, Any] | None) -> str:
    if not cost:
        return ""
    usd = cost["usd"]
    # Priced from the agent's own token counts, a small amount is not a guess.
    counted = cost.get("counted") and usd > 0
    if not cost["exact"] and not counted and usd < MIN_ESTIMATE_SHOWN:
        return ""
    if usd < 0.005:
        return "<$0.01"
    return f"{'' if cost['exact'] else '~'}${usd:,.2f}"
