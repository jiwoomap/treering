"""Earlier sessions for `treering suggest`, read from what the agents already keep on disk.

A new install has an empty ring log, so `suggest` has nothing to find until a habit repeats
in sessions TreeRing saw. The agents keep their own history: Claude Code transcripts
(`~/.claude/projects/*/*.jsonl`), opencode's database (`opencode.db`) and Grok Build agent
transcripts (`~/.cursor/projects/*/agent-transcripts`). `import_history` turns the prompts,
tool calls and results in them into the payloads the hook would have written and stores
them next to the log, in `<log>.history.jsonl`.

That file is not the ring log: it has no hash chain and no seal, every line is marked
`imported`, and only `suggest` (and the notice built on it) reads it. Reports, summaries
and `verify` see only what the hook recorded. No model call, no network.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from treering.cost import (
    AUTOMATED_PREFIX,
    _claude_transcript,
    _clean_prompt,
    _connect_read_only,
    claude_dir,
)
from treering.cost import opencode_db as _opencode_db
from treering.hook import SUMMARY_LIMIT, _byte_size, _sha, clean_prompt, prompt_source, summarize
from treering.ringlog import Ring, RingLog, rings_since

DEFAULT_DAYS = 30
AGENTS = ("claude", "opencode", "grok-build")
SUFFIX = ".history.jsonl"
MAX_NESTING = 8
_SENT_TAGS = ("<relay", "<wake", "<task-notification", "<agent-message", "<cross-session-message")
# Grok Build transcripts name tools as the agent's API does; the hook sees these names.
GROK_TOOLS = {
    "run_terminal_cmd": "Shell", "run_terminal_command": "Shell", "shell": "Shell",
    "read_file": "Read", "read": "Read", "grep_search": "Grep", "grep": "Grep",
    "codebase_search": "Grep", "edit_file": "Write", "search_replace": "Write",
    "write": "Write", "multi_edit": "Write", "delete_file": "Write",
    # Names the transcripts of current versions use.
    "readfile": "Read", "rg": "Grep", "strreplace": "Write", "applypatch": "Write",
    "delete": "Write",
}  # fmt: skip
# Current transcripts wrap the prompt in <user_query> and stamp each turn with local time:
# <timestamp>Thursday, Aug 6, 2026, 9:41 PM (UTC+9)</timestamp>.
GROK_QUERY = re.compile(r"<user_query>(.*?)</user_query>", re.S)
GROK_STAMP = re.compile(
    r"<timestamp>\s*(?:\w+,\s*)?(\w+ \d+, \d{4}, \d+:\d{2} [AP]M)\s*"
    r"\(UTC([+-]\d+)(?::(\d{2}))?\)\s*</timestamp>"
)


def history_file(log_path: str | Path) -> Path:
    return Path(str(log_path) + SUFFIX)


def _iso(ms: float) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat(timespec="microseconds")


def _norm_ts(ts: Any) -> str:
    try:
        return datetime.fromisoformat(str(ts)).astimezone(UTC).isoformat(timespec="microseconds")
    except ValueError:
        return ""


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(b.get("text") or "") if isinstance(b, dict) else str(b) for b in content
        )
    return "" if content is None else json.dumps(content, default=str)


def _call(module: str, run: str, ts: str, cwd: str, tool: str, use_id: str, args: Any,
          model: str = "") -> dict[str, Any]:  # fmt: skip
    payload = {
        "module": module, "action": f"tool:{tool}", "run_id": run, "ts": ts, "cwd": cwd,
        "tool_use_id": use_id, "summary": summarize(args), "input_hash": _sha(args),
        "decision": "allow",
    }  # fmt: skip
    if model:
        payload["model"] = model
    return payload


def _result(module: str, run: str, ts: str, cwd: str, tool: str, use_id: str, output: Any,
            ok: bool, error: str = "") -> dict[str, Any]:  # fmt: skip
    payload = {
        "module": module, "action": f"result:{tool}", "run_id": run, "ts": ts, "cwd": cwd,
        "tool_use_id": use_id, "output_bytes": _byte_size(output), "ok": ok,
    }  # fmt: skip
    if error:
        payload["error"] = error[:SUMMARY_LIMIT]
    return payload


def _prompt(module: str, run: str, ts: str, cwd: str, text: str,
            source: str = "person") -> dict[str, Any]:  # fmt: skip
    return {
        "module": module, "action": "prompt", "run_id": run, "ts": ts, "cwd": cwd,
        "summary": text[:SUMMARY_LIMIT], "input_hash": _sha(text),
        "prompt_from": source,
    }  # fmt: skip


# Claude Code ------------------------------------------------------------------------------


def claude_transcripts(base: Path | None = None) -> list[Path]:
    projects = (base or claude_dir()) / "projects"
    if not projects.is_dir():
        return []
    # Main transcripts, and the subagent ones newer versions keep beside them.
    found = list(projects.glob("*/*.jsonl")) + list(projects.glob("*/*/subagents/*.jsonl"))
    return sorted(found)


def claude_payloads(path: Path) -> Iterator[dict[str, Any]]:
    """The hook's payloads for one Claude Code transcript."""
    names: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    for line in lines:
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict) or obj.get("type") not in ("user", "assistant"):
            continue
        run = str(obj.get("sessionId") or path.stem)
        ts = _norm_ts(obj.get("timestamp"))
        if not ts:
            continue
        cwd = str(obj.get("cwd") or "")
        msg = obj.get("message") or {}
        content = msg.get("content")
        if obj["type"] == "assistant":
            model = str(msg.get("model") or "")
            for block in content if isinstance(content, list) else ():
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    use_id, tool = str(block.get("id") or ""), str(block.get("name") or "")
                    names[use_id] = tool
                    yield _call("claude-code", run, ts, cwd, tool, use_id,
                                block.get("input") or {}, model)  # fmt: skip
            continue
        if isinstance(content, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in content
        ):
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "tool_result":
                    continue
                use_id = str(block.get("tool_use_id") or "")
                if use_id not in names:
                    continue
                output = _text_of(block.get("content"))
                failed = bool(block.get("is_error"))
                yield _result("claude-code", run, ts, cwd, names[use_id], use_id, output,
                              not failed, output if failed else "")  # fmt: skip
            continue
        if obj.get("isMeta") or obj.get("isSidechain") or obj.get("isCompactSummary"):
            continue
        raw = _text_of(content)
        text = clean_prompt(raw)
        if text and not text.startswith(AUTOMATED_PREFIX):
            yield _prompt("claude-code", run, ts, cwd, text, prompt_source(raw))


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict | list):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _strings(item)


def sent_by_agents(run_id: str | None, base: Path | None = None) -> set[str]:
    """`input_hash` of every prompt in a Claude Code session that no person wrote, for rings
    written before the hook recorded `prompt_from`. A note that arrives while the agent works
    is not a `user` entry but a queued one or an attachment, so every text counts."""
    path = _claude_transcript(run_id, base)
    if path is None:
        return set()
    found: set[str] = set()
    try:
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if not any(tag in line for tag in _SENT_TAGS):
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(obj, dict) or obj.get("type") == "assistant":
                    continue
                message = obj.get("message")
                content = message.get("content") if isinstance(message, dict) else None
                for text in (*_strings(obj), _text_of(content)):
                    if any(tag in text for tag in _SENT_TAGS) and prompt_source(text) != "person":
                        # The hook hashes the text as sent, the history import the clean one.
                        found |= {_sha(text), _sha(text.strip()), _sha(clean_prompt(text))}
    except OSError:
        return found
    return found


# opencode ---------------------------------------------------------------------------------


def opencode_payloads(db: Path | None = None, since_ms: float = 0) -> Iterator[dict[str, Any]]:
    """The hook's payloads for every opencode session in its database; a subagent's session
    counts as part of the session that started it, as the hook records it."""
    db = db or _opencode_db()
    if not db.is_file():
        return
    try:
        connection = _connect_read_only(db)
    except sqlite3.Error:
        return
    try:
        sessions = {
            row[0]: (row[1], str(row[2] or ""))
            for row in connection.execute("select id, parent_id, directory from session")
        }
        rows = connection.execute(
            "select m.session_id, m.time_created, m.data, p.data from message m "
            "join part p on p.message_id = m.id where m.time_created >= ? "
            "order by m.time_created, p.time_created",
            (int(since_ms),),
        ).fetchall()
    except sqlite3.Error:
        return
    finally:
        connection.close()

    def top(session: str) -> str:
        for _ in range(MAX_NESTING):
            parent = sessions.get(session, (None, ""))[0]
            if not parent:
                break
            session = parent
        return session

    prompted: set[str] = set()
    for session, created, message, part in rows:
        try:
            msg, piece = json.loads(message), json.loads(part)
        except (TypeError, ValueError):
            continue
        if not isinstance(msg, dict) or not isinstance(piece, dict):
            continue
        run, cwd = top(str(session)), sessions.get(session, (None, ""))[1]
        if msg.get("role") == "user":
            mid = str(msg.get("id") or created)
            if session != run or mid in prompted or piece.get("type") != "text":
                continue
            if piece.get("synthetic"):
                continue
            text = _clean_prompt(str(piece.get("text") or ""))
            if text and not text.startswith(AUTOMATED_PREFIX):
                prompted.add(mid)
                yield _prompt("opencode", run, _iso(created), cwd, text)
            continue
        if piece.get("type") != "tool":
            continue
        state = piece.get("state") or {}
        status = state.get("status")
        if status not in ("completed", "error"):
            continue
        times = state.get("time") or {}
        start = float(times.get("start") or created)
        end = float(times.get("end") or start)
        tool, use_id = str(piece.get("tool") or ""), str(piece.get("callID") or "")
        model = str(msg.get("modelID") or "")
        yield _call("opencode", run, _iso(start), cwd, tool, use_id, state.get("input") or {},
                    model)  # fmt: skip
        failed = status == "error"
        output = state.get("error") if failed else state.get("output")
        yield _result("opencode", run, _iso(end), cwd, tool, use_id, output or "", not failed,
                      str(output or "") if failed else "")  # fmt: skip


# Grok Build -------------------------------------------------------------------------------


def grok_transcripts(home: Path | None = None) -> list[Path]:
    if home is None and os.environ.get("TREERING_CURSOR_PROJECTS"):
        projects = Path(os.environ["TREERING_CURSOR_PROJECTS"])
    else:
        projects = (home or Path.home()) / ".cursor" / "projects"
    if not projects.is_dir():
        return []
    return sorted(projects.glob("*/agent-transcripts/*/*.jsonl")) + sorted(
        projects.glob("*/agent-transcripts/*.jsonl")
    )


def _project_dir(slug: str) -> str:
    """The folder a Grok Build project slug stands for (`Users-me-src-app` for
    /Users/me/src/app), found by trying which dashes are separators; '' when none exists."""
    parts = [p for p in slug.split("-") if p]
    roots = [Path("/")] if os.name != "nt" else []
    if os.name == "nt" and parts and len(parts[0]) == 1:
        roots, parts = [Path(f"{parts[0]}:/")], parts[1:]

    def walk(base: Path, rest: list[str], depth: int) -> Path | None:
        if not rest:
            return base
        if depth > 40:
            return None
        for n in range(1, len(rest) + 1):
            for joiner in ("-", "_", ".", " "):
                if n == 1 and joiner != "-":
                    continue
                candidate = base / joiner.join(rest[:n])
                if candidate.is_dir():
                    found = walk(candidate, rest[n:], depth + 1)
                    if found:
                        return found
        return None

    for root in roots:
        found = walk(root, parts, 0)
        if found:
            return found.as_posix()
    return ""


def _grok_stamp(text: str) -> float | None:
    """Milliseconds since the epoch for a turn's <timestamp>, or None."""
    found = GROK_STAMP.search(text)
    if not found:
        return None
    try:
        local = datetime.strptime(found.group(1), "%b %d, %Y, %I:%M %p")
    except ValueError:
        return None
    hours = int(found.group(2))
    minutes = int(found.group(3) or 0) * (1 if hours >= 0 else -1)
    utc = local - timedelta(hours=hours, minutes=minutes)
    return utc.replace(tzinfo=UTC).timestamp() * 1000


def _grok_prompt(text: str) -> str:
    queries = GROK_QUERY.findall(text)
    if queries:
        text = " ".join(queries)
    else:
        text = re.sub(r"<timestamp>.*?</timestamp>", " ", text, flags=re.S)
        text = re.sub(r"</?user_query>", " ", text)
    return " ".join(text.split())


def grok_payloads(path: Path) -> Iterator[dict[str, Any]]:
    """The hook's payloads for one Grok Build agent transcript. Only prompts carry a time,
    to the minute; the calls after one are spaced two milliseconds apart."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        end_ms = path.stat().st_mtime * 1000
    except OSError:
        return
    run = path.stem
    folder = path.parent.parent if path.parent.name == run else path.parent
    slug = folder.parent.name
    cwd = _project_dir(slug)
    objs = []
    for line in lines:
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            objs.append(obj)
    names: dict[str, str] = {}
    # Calls are spaced two milliseconds apart after their turn's stamped prompt; without
    # stamps, they end at the file's last change.
    stamps = [
        _grok_stamp(_text_of((o.get("message") or {}).get("content")))
        for o in objs if o.get("role") == "user" and isinstance(o.get("message"), dict)
    ]  # fmt: skip
    first = next((x for x in stamps if x is not None), None)
    clock = (first if first is not None else end_ms - len(objs) * 2) - 2
    for i, obj in enumerate(objs):
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
        role = str(obj.get("role") or msg.get("role") or obj.get("type") or "")
        content = msg.get("content")
        blocks = content if isinstance(content, list) else []
        is_prompt = role == "user" and not any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in blocks
        )
        clock += 2
        if is_prompt:
            stamped = _grok_stamp(_text_of(content))
            if stamped is not None and stamped > clock:
                clock = stamped
        ts = _norm_ts(obj.get("timestamp")) or _iso(clock)
        if is_prompt:
            text = _grok_prompt(_text_of(content))
            if text:
                yield _prompt("grok-build", run, ts, cwd, text)
            continue
        for n, block in enumerate(blocks):
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                raw = str(block.get("name") or "")
                tool = GROK_TOOLS.get(raw.lower(), raw)
                use_id = str(block.get("id") or f"{run}:{i}:{n}")
                names[use_id] = tool
                args = block.get("input") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {"command": args} if tool == "Shell" else {"patch": args}
                yield _call("grok-build", run, ts, cwd, tool, use_id, args)
            elif block.get("type") == "tool_result":
                use_id = str(block.get("tool_use_id") or "")
                if use_id in names:
                    output = _text_of(block.get("content"))
                    failed = bool(block.get("is_error"))
                    yield _result("grok-build", run, ts, cwd, names[use_id], use_id, output,
                                  not failed, output if failed else "")  # fmt: skip


# Import and load --------------------------------------------------------------------------


def collect(
    agents: Iterable[str] = AGENTS,
    days: int = DEFAULT_DAYS,
    claude_base: Path | None = None,
    opencode: Path | None = None,
    home: Path | None = None,
) -> list[dict[str, Any]]:
    """Payloads from the agents' own history, oldest first, for the last `days` days."""
    since = datetime.now(UTC) - timedelta(days=days) if days else None
    since_ms = since.timestamp() * 1000 if since else 0
    cutoff = since.isoformat() if since else ""

    def fresh(path: Path) -> bool:
        try:
            return path.stat().st_mtime * 1000 >= since_ms
        except OSError:
            return False

    out: list[dict[str, Any]] = []
    agents = set(agents)
    if "claude" in agents:
        for path in claude_transcripts(claude_base):
            if fresh(path):
                out.extend(claude_payloads(path))
    if "opencode" in agents:
        out.extend(opencode_payloads(opencode, since_ms))
    if "grok-build" in agents or "cursor" in agents:
        for path in grok_transcripts(home):
            if fresh(path):
                out.extend(grok_payloads(path))
    out = [p for p in out if p["ts"] >= cutoff and p.get("run_id")]
    out.sort(key=lambda p: p["ts"])
    return out


def import_history(
    log_path: str | Path,
    agents: Iterable[str] = AGENTS,
    days: int = DEFAULT_DAYS,
    **where: Any,
) -> dict[str, Any]:
    """Write `<log>.history.jsonl` again from the agents' history. Sessions the hook already
    recorded are left out. Returns how many sessions and calls per agent it holds."""
    recorded = {r.run_id for r in _log_rings(log_path)}
    payloads = [p for p in collect(agents, days, **where) if p["run_id"] not in recorded]
    target = history_file(log_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as f:
        for payload in payloads:
            f.write(json.dumps({**payload, "imported": True}, ensure_ascii=False) + "\n")
    os.replace(tmp, target)
    return {"path": str(target), **counts(payloads)}


def counts(payloads: Iterable[dict[str, Any]]) -> dict[str, Any]:
    sessions: dict[str, set[str]] = defaultdict(set)
    calls: dict[str, int] = defaultdict(int)
    for p in payloads:
        sessions[p["module"]].add(str(p["run_id"]))
        if str(p["action"]).startswith("tool:"):
            calls[p["module"]] += 1
    return {
        "sessions": sum(len(s) for s in sessions.values()),
        "agents": {m: {"sessions": len(s), "calls": calls[m]} for m, s in sorted(sessions.items())},
    }


def _log_rings(log_path: str | Path) -> list[Ring]:
    path = Path(log_path)
    return RingLog(path).rings() if path.is_file() else []


def history_rings(log_path: str | Path, rings: list[Ring] | None = None) -> list[Ring]:
    """The imported rings, minus any part of a session from the moment the hook recorded it
    (a session resumed after the install is in both)."""
    path = history_file(log_path)
    if not path.is_file():
        return []
    rings = _log_rings(log_path) if rings is None else rings
    first: dict[str | None, str] = {}
    for ring in rings:
        if ring.run_id not in first or ring.ts < first[ring.run_id]:
            first[ring.run_id] = ring.ts
    out: list[Ring] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            payload = json.loads(line)
        except ValueError:
            continue
        if not isinstance(payload, dict):
            continue
        run = payload.get("run_id")
        start = first.get(None if run is None else str(run))
        if start is not None and str(payload.get("ts", "")) >= start:
            continue
        out.append(Ring(-1, "", "", payload, None))
    return out


def suggest_rings(log_path: str | Path, days: int = 0, most: int = 0) -> tuple[list[Ring], int]:
    """What `suggest` reads: the imported history first, then the ring log; and the number
    of imported sessions in it. With `days`, older rings of the log are not read, nor any
    before its last `most`: enough to find the suggestions, not to number a skill's versions."""
    if days and Path(log_path).is_file():
        # A day to spare, in case the clock was once set back.
        since = datetime.now(UTC) - timedelta(days=days + 1)
        rings = rings_since(log_path, since.isoformat(), most)
    else:
        rings = _log_rings(log_path)
    earlier = history_rings(log_path, rings)
    return earlier + rings, len({r.run_id for r in earlier})


def render_import(result: dict[str, Any]) -> str:
    labels = {"claude-code": "Claude Code", "opencode": "opencode", "grok-build": "Grok Build"}
    if not result["sessions"]:
        return f"history   no earlier sessions found; {result['path']} is empty"
    parts = [
        f"{labels.get(m, m)} {c['sessions']} sessions ({c['calls']} calls)"
        for m, c in result["agents"].items()
    ]
    return f"history   {', '.join(parts)} -> {result['path']}"
