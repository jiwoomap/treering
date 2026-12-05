from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from treering.policy import Rule, evaluate
from treering.ringlog import RUN_ID, RingLog

DEFAULT_LOG = Path(os.environ.get("TREERING_LOG", Path.home() / ".treering" / "rings.jsonl"))
SUMMARY_KEYS = (
    "command",
    "file_path",
    "filePath",
    "target_file",
    "path",
    "pattern",
    "url",
    "query",
    "prompt",
)
SUMMARY_LIMIT = 200
ALWAYS_ENFORCED = frozenset({"treering-key", "treering-log", "treering-log-shell", "treering-seal"})
CURSOR_EVENTS = {
    "preToolUse": "PreToolUse",
    "postToolUse": "PostToolUse",
    "postToolUseFailure": "PostToolUseFailure",
    "beforeSubmitPrompt": "UserPromptSubmit",
    "subagentStart": "SubagentStart",
    "subagentStop": "SubagentStop",
}
OPENCODE_SESSION_PREFIX = "ses_"
DEDUPE_WINDOW = 40
DEDUPE_SECONDS = 2
EXIT_CODE_KEYS = ("exitCode", "exit_code", "returncode")


@dataclass(frozen=True)
class HookResult:
    stdout: str | None
    exit_code: int


def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def _sha(obj: Any) -> str:
    return hashlib.sha256(_canonical(obj).encode()).hexdigest()


def summarize(tool_input: Any) -> str:
    if isinstance(tool_input, dict):
        for k in SUMMARY_KEYS:
            if k in tool_input and tool_input[k]:
                return str(tool_input[k])[:SUMMARY_LIMIT]
    return _canonical(tool_input)[:SUMMARY_LIMIT]


def _lock_on_windows(lock: Any) -> None:
    try:
        import msvcrt

        msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
    except (ImportError, OSError):
        return


@contextmanager
def _locked(log_path: Path):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    lock = open(str(log_path) + ".lock", "w")
    try:
        import fcntl

        fcntl.flock(lock, fcntl.LOCK_EX)
    except ImportError:
        _lock_on_windows(lock)
    try:
        yield
    finally:
        lock.close()


def _decide(summary: str, deny: list[str], ask: list[str]) -> tuple[str, str | None]:
    for pat in deny:
        if re.search(pat, summary):
            return "deny", f"treering: matched deny rule /{pat}/"
    for pat in ask:
        if re.search(pat, summary):
            return "ask", f"treering: matched ask rule /{pat}/"
    return "allow", None


def _permission(decision: str, reason: str) -> str:
    return json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": decision,
                "permissionDecisionReason": reason,
            }
        }
    )


def _cursor_permission(decision: str, reason: str) -> str:
    if decision == "ask":
        reason = f"{reason} (needs a human; run it yourself)"
    return json.dumps({"permission": "deny", "user_message": reason, "agent_message": reason})


def _from_cursor(event: dict[str, Any]) -> dict[str, Any]:
    return event | {
        "agent": "cursor",
        "hook_event_name": CURSOR_EVENTS[event["hook_event_name"]],
        "session_id": event.get("conversation_id"),
        "tool_response": event.get("tool_output", event.get("tool_response")),
        "error": event.get("error_message", event.get("error")),
    }


def _byte_size(value: Any) -> int:
    if value is None:
        return 0
    text = value if isinstance(value, str) else _canonical(value)
    return len(text.encode("utf-8"))


def _succeeded(response: Any) -> bool | None:
    if isinstance(response, str):
        try:
            response = json.loads(response)
        except ValueError:
            return None
    if not isinstance(response, dict):
        return None
    for key in EXIT_CODE_KEYS:
        if isinstance(response.get(key), int):
            return response[key] == 0
    if response.get("is_error") or response.get("interrupted"):
        return False
    return None


def _already_recorded(log: RingLog, payload: dict[str, Any]) -> bool:
    recent = log.rings()[-DEDUPE_WINDOW:]
    same = [r for r in recent if r.action == payload["action"] and r.run_id == payload.get(RUN_ID)]
    use_id = payload.get("tool_use_id")
    if use_id:
        return any(
            r.payload.get("tool_use_id") == use_id
            and r.payload.get("input_hash") == payload.get("input_hash")
            for r in same
        )
    if payload["action"].startswith(("tool:", "result:")):
        return False
    if not recent or recent[-1] not in same:
        return False
    last = recent[-1]
    if last.payload.get("summary") != payload.get("summary"):
        return False
    age = datetime.now(UTC) - datetime.fromisoformat(last.ts)
    return age.total_seconds() < DEDUPE_SECONDS


def run_hook(
    event: dict[str, Any],
    log_path: Path = DEFAULT_LOG,
    deny: list[str] | None = None,
    ask: list[str] | None = None,
    module: str = "claude-code",
    rules: tuple[Rule, ...] = (),
    observe: bool = False,
    home: str | None = None,
) -> HookResult:
    cursor = event.get("hook_event_name") in CURSOR_EVENTS
    if cursor:
        event = _from_cursor(event)
    name = str(event.get("hook_event_name", ""))
    tool = str(event.get("tool_name", "?"))
    tool_input = event.get("tool_input", {})
    summary = summarize(tool_input)
    payload: dict[str, Any] = {
        RUN_ID: event.get("session_id"),
        "module": str(event.get("agent", module)),
        "tool_use_id": event.get("tool_use_id"),
        "cwd": event.get("cwd"),
        "summary": summary,
        "input_hash": _sha(tool_input),
        "input_bytes": _byte_size(tool_input),
    }

    session = str(payload[RUN_ID] or "")
    if payload["module"] == "claude-code" and session.startswith(OPENCODE_SESSION_PREFIX):
        payload["module"] = "opencode"
    duration = event.get("duration_ms", event.get("duration"))
    if isinstance(duration, int | float):
        payload["duration_ms"] = duration
    for key in ("agent_id", "agent_type"):
        if event.get(key):
            payload[key] = str(event[key])

    stdout = None
    if name == "PreToolUse":
        decision, reason = _decide(summary, deny or [], ask or [])
        payload["action"] = f"tool:{tool}"
        if decision != "deny" and rules:
            verdict = evaluate(
                tool,
                tool_input,
                cwd=event.get("cwd"),
                home=home,
                protected=[str(log_path)],
                rules=rules,
            )
            if verdict and (decision == "allow" or verdict.decision == "deny"):
                decision, reason = verdict.decision, verdict.reason
                payload["rule"] = verdict.rule
        if reason:
            payload["reason"] = reason
        if observe and decision != "allow" and payload.get("rule") not in ALWAYS_ENFORCED:
            payload |= {"decision": "allow", "would": decision}
        else:
            payload["decision"] = decision
            if reason:
                stdout = (_cursor_permission if cursor else _permission)(decision, reason)
    elif name == "PostToolUse":
        response = event.get("tool_response")
        payload |= {
            "action": f"result:{tool}",
            "output_hash": _sha(response),
            "output_bytes": _byte_size(response),
        }
        ok = _succeeded(response)
        if ok is not None:
            payload["ok"] = ok
    elif name == "PostToolUseFailure":
        error = str(event.get("error") or "")[:SUMMARY_LIMIT]
        payload |= {"action": f"result:{tool}", "ok": False, "error": error}
    elif name == "UserPromptSubmit":
        prompt = str(event.get("prompt", ""))
        payload |= {
            "action": "prompt",
            "summary": prompt[:SUMMARY_LIMIT],
            "input_hash": _sha(prompt),
        }
        if cursor:
            stdout = json.dumps({"continue": True})
    else:
        payload |= {"action": f"event:{name or 'unknown'}"}
        if event.get("agent_type"):
            payload["summary"] = str(event["agent_type"])

    with _locked(log_path):
        log = RingLog(log_path)
        if not _already_recorded(log, payload):
            log.append(**payload)
    return HookResult(stdout, 0)


def main_from_stdin(
    log_path: Path,
    deny: list[str],
    ask: list[str],
    module: str,
    rules: tuple[Rule, ...] = (),
    observe: bool = False,
) -> int:
    try:
        event = json.load(sys.stdin)
        result = run_hook(event, log_path, deny, ask, module, rules, observe)
    except Exception as e:
        print(f"treering hook: {e}", file=sys.stderr)
        return 1
    if result.stdout:
        print(result.stdout)
    return result.exit_code
