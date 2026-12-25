"""What Codex keeps on disk about a session: `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl`.

Its hooks carry neither a command's exit code nor token counts; both are in the session's
rollout file. OpenAI does not call that format stable, so everything here is best effort: a
line that is not understood is skipped, and the caller goes without.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

TAIL_BYTES = 1 << 20
TOKEN_FIELDS = {
    "input_tokens": "input",
    "cached_input_tokens": "cached",
    "cache_write_input_tokens": "written",
    "output_tokens": "output",
}


def codex_dir() -> Path:
    for name in ("TREERING_CODEX_DIR", "CODEX_HOME"):
        if os.environ.get(name):
            return Path(os.environ[name])
    return Path.home() / ".codex"


def _entries(lines: Iterator[str] | list[str]) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        payload = entry.get("payload") if isinstance(entry, dict) else None
        if isinstance(payload, dict):
            yield entry, payload


def exit_code(transcript: Any, tool_use_id: Any) -> int | None:
    """How a command ended, from the end of the session's rollout file."""
    if not transcript or not tool_use_id:
        return None
    try:
        with open(str(transcript), "rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(size - TAIL_BYTES, 0))
            tail = f.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return None
    mine = [line for line in reversed(tail) if str(tool_use_id) in line]
    for _, payload in _entries(mine):
        item = payload.get("item")
        if isinstance(item, dict) and item.get("id") == tool_use_id:
            code = item.get("exit_code")
            if isinstance(code, int):
                return code
    return None


_owners: dict[str, tuple[str, str]] = {}


def _owner(path: str) -> tuple[str, str]:
    """(session, thread) a rollout file belongs to. A subagent has a file of its own that
    names its parent's session. The first line never changes, so it is read once."""
    if path in _owners:
        return _owners[path]
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            first = f.readline()
    except OSError:
        return "", ""
    for entry, payload in _entries([first]):
        if entry.get("type") == "session_meta":
            thread = str(payload.get("id") or "")
            _owners[path] = (str(payload.get("session_id") or thread), thread)
            return _owners[path]
    return "", ""


def rollouts(session_id: str | None, base: Path | None = None) -> list[tuple[Path, str]]:
    """The session's rollout file and its subagents', each with its thread id."""
    if not session_id:
        return []
    root = base or codex_dir()
    paths = [
        *(root / "sessions").glob("*/*/*/rollout-*.jsonl"),
        *(root / "archived_sessions").glob("rollout-*.jsonl"),
    ]
    found = []
    for path in sorted(paths):
        session, thread = _owner(str(path))
        if session == session_id:
            found.append((path, thread))
    return found


def _tokens(usage: Any) -> dict[str, int]:
    if not isinstance(usage, dict):
        return {}
    counts = {}
    for field, name in TOKEN_FIELDS.items():
        value = usage.get(field)
        counts[name] = value if isinstance(value, int) and value > 0 else 0
    return counts if counts["input"] or counts["output"] else {}


def _file_responses(path: Path, thread: str) -> list[dict[str, Any]]:
    """Newer versions write a `token_usage_record` per model response. Older ones only have
    `token_count` events, which repeat the last count when nothing new was used."""
    records: list[dict[str, Any]] = []
    counted: list[dict[str, Any]] = []
    model = effort = tier = ""
    plan = False
    total: Any = None
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for entry, payload in _entries(lines):
        kind = entry.get("type")
        seen = {
            "ts": str(entry.get("timestamp") or ""),
            "thread": thread,
            "effort": effort,
            "tier": tier,
        }
        if kind == "turn_context":
            model = str(payload.get("model") or model)
            effort = str(payload.get("effort") or "").lower()
        elif kind == "token_usage_record":
            # A forked subagent's file may start with its parent's records.
            if payload.get("thread_id") not in (None, thread):
                continue
            usage = _tokens(payload.get("usage"))
            if usage:
                records.append(seen | {"model": payload.get("model") or model, "usage": usage})
        elif kind == "event_msg" and payload.get("type") == "thread_settings_applied":
            settings = payload.get("thread_settings")
            if isinstance(settings, dict):
                tier = str(settings.get("service_tier") or "").lower()
        elif kind == "event_msg" and payload.get("type") == "token_count":
            limits = payload.get("rate_limits")
            if isinstance(limits, dict) and limits.get("plan_type"):
                plan = True
            info = payload.get("info")
            if not isinstance(info, dict) or info.get("total_token_usage") == total:
                continue
            total = info.get("total_token_usage")
            usage = _tokens(info.get("last_token_usage"))
            if usage:
                counted.append(seen | {"model": model, "usage": usage})
    # The plan is only named after the first response, and holds for the whole file.
    return [r | {"plan": plan} for r in records or counted]


def codex_responses(session_id: str | None, base: Path | None = None) -> list[dict[str, Any]]:
    """Every model response in the session: `ts`, `thread`, `model`, `effort`, `usage`,
    `tier` (the speed it ran at) and `plan` (signed in with ChatGPT, not an API key)."""
    return [r for path, thread in rollouts(session_id, base) for r in _file_responses(path, thread)]
