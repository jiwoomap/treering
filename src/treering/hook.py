from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from treering.codex import exit_code
from treering.context import detect_item_from_call, detect_items_from_prompt, snapshot_context
from treering.cost import cursor_effort, cursor_lineage, effort_from_model, opencode_lineage
from treering.policy import Rule, evaluate, patch_paths
from treering.ringlog import RUN_ID, LogTail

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
    "message",
    "text",
    "content",
    "description",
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
    "stop": "Stop",
}
USAGE_FIELDS = {
    "input_tokens": "input",
    "output_tokens": "output",
    "cache_read_tokens": "cache_read",
    "cache_write_tokens": "cache_write",
}
OPENCODE_SESSION_PREFIX = "ses_"
DEDUPE_WINDOW = 40
DEBUG_ID_KEYS = (
    "tool_name",
    "conversation_id",
    "parent_conversation_id",
    "parent_agent_id",
    "child_conversation_id",
    "subagent_id",
    "subagent_type",
    "parent_tool_call_id",
    "tool_call_id",
)
ADOPTION_WINDOW = 2000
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


_SURROGATE_PAIR = re.compile(r"\\u(d[89ab][0-9a-fA-F]{2})\\u(d[cdef][0-9a-fA-F]{2})", re.I)
_UNICODE_ESCAPE = re.compile(r"\\u([0-9a-fA-F]{4})")
_TRAILING_ESCAPE = re.compile(r"\\(?:u[0-9a-fA-F]{0,3})?$")
_JSON_TEXT_FIELD = re.compile(
    r'"(?:message|text|content|description)"\s*:\s*"((?:[^"\\]|\\.)*)', re.S
)
_LEADING_UPLOAD = re.compile(r'^(?:@"[^"]+"\s+)+(?=<(?:wake|relay)\b)')
_NOISE_TAG = re.compile(
    r"<(?:system-reminder|local-command-caveat|ide_opened_file|ide_selection)\b[^>]*>.*?"
    r"</(?:system-reminder|local-command-caveat|ide_opened_file|ide_selection)>",
    re.S,
)
_MONITOR_TITLE = re.compile(r'^Monitor event:\s*"(.*)"$', re.S)


def _collapse(text: str) -> str:
    return " ".join(html.unescape(text).split())


def _tag_values(text: str, tag: str, attr: str = "") -> list[str]:
    pat = rf"<{tag}\b[^>]*{attr}[^>]*>(.*?)</{tag}>" if attr else rf"<{tag}\b[^>]*>(.*?)</{tag}>"
    return [cleaned for m in re.findall(pat, text, re.S) if (cleaned := _collapse(m))]


def _decode_json_escapes(text: str) -> str:
    text = _TRAILING_ESCAPE.sub("", text)
    text = _SURROGATE_PAIR.sub(
        lambda m: bytes(f"\\u{m.group(1)}\\u{m.group(2)}", "ascii").decode("unicode_escape"),
        text,
    )
    text = _UNICODE_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), text)
    for raw, repl in (("\\n", " "), ("\\r", " "), ("\\t", " "), ('\\"', '"'), ("\\\\", "\\")):
        text = text.replace(raw, repl)
    return " ".join(text.split())


def clean_tool_summary(text: str) -> str:
    """Decode legacy JSON-escaped tool summaries into readable text."""
    stripped = text.lstrip()
    if not stripped.startswith(("{", "[")):
        return text
    try:
        parsed = json.loads(stripped)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        for k in SUMMARY_KEYS:
            if k in parsed and parsed[k]:
                return " ".join(str(parsed[k]).split())[:SUMMARY_LIMIT]
        return json.dumps(
            parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
        )[:SUMMARY_LIMIT]
    match = _JSON_TEXT_FIELD.search(stripped)
    if match:
        return _decode_json_escapes(match.group(1))[:SUMMARY_LIMIT]
    if "\\u" in stripped:
        return _decode_json_escapes(stripped)[:SUMMARY_LIMIT]
    return text


def clean_prompt(text: str) -> str:
    """Extract the human-readable prompt from Claude Code XML wrapper envelopes."""
    cleaned = _NOISE_TAG.sub("", text).strip()
    if not cleaned:
        return ""
    has_upload = bool(_LEADING_UPLOAD.match(cleaned))
    body = _LEADING_UPLOAD.sub("", cleaned).strip()

    if body.startswith("<wake"):
        picked = (
            _tag_values(body, "message", r'\btrigger="true"')
            or _tag_values(body, "message", r'\bfrom="human"')
            or _tag_values(body, "message")
        )
        if picked:
            return picked[-1]
        return "[image] [mention]" if has_upload else "[mention]"

    if body.startswith("<relay"):
        picked = (
            _tag_values(body, "note")
            or _tag_values(body, "message", r'\bfrom="human"')
            or _tag_values(body, "message")
            or _tag_values(body, "cited")
        )
        if picked:
            return picked[0] if _tag_values(body, "note") else picked[-1]
        return "[coordinator relay]"

    if body.startswith("<task-notification"):
        summaries = _tag_values(body, "summary")
        events = _tag_values(body, "event")
        if summaries:
            summary = summaries[0]
            mon = _MONITOR_TITLE.match(summary)
            if mon:
                label = mon.group(1)
                ev = events[0].strip("[]") if events else ""
                return f"[monitor] {ev} · {label}" if ev else f"[monitor] {label}"
            return f"[task] {summary} · {events[0]}" if events else f"[task] {summary}"
        task_ids = _tag_values(body, "task-id")
        return f"[task] {task_ids[0]}" if task_ids else "[task notification]"

    if "<command-name>" in body:
        cmds = _tag_values(body, "command-name")
        args = _tag_values(body, "command-args")
        if cmds:
            return f"{cmds[0]} {args[0]}".strip() if args else cmds[0]

    return " ".join(cleaned.split())


# The Codex app asks the model for a suggested next message in a session of its own.
CODEX_APP_PROMPT = "This is an app-generated request"


def prompt_source(text: str) -> str:
    """Who a raw prompt came from: "person", "relay" (another agent's note) or
    "notification" (a harness event). Read it before `clean_prompt` takes the wrapper off."""
    body = _LEADING_UPLOAD.sub("", _NOISE_TAG.sub("", text).strip()).strip()
    human = bool(_tag_values(body, "message", r'\bfrom="human"'))
    if body.startswith("<relay"):
        # The same choice as clean_prompt: a note wins over a person's message beside it.
        return "person" if human and not _tag_values(body, "note") else "relay"
    if body.startswith(("<agent-message", "<cross-session-message")):
        return "relay"
    if body.startswith(("<task-notification", CODEX_APP_PROMPT)):
        return "notification"
    if body.startswith("<wake") and "<message" in body:
        trigger = re.search(r'<message\b[^>]*\btrigger="true"[^>]*>', body)
        if trigger and 'from="' in trigger.group(0) and 'from="human"' not in trigger.group(0):
            return "notification"
    return "person"


def main_text(tool_input: Any) -> str:
    """What a call is about, uncut: its command, file path, URL, ..."""
    if isinstance(tool_input, dict):
        for k in SUMMARY_KEYS:
            if k in tool_input and tool_input[k]:
                return str(tool_input[k])
    return json.dumps(
        tool_input, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )


def summarize(tool_input: Any) -> str:
    return main_text(tool_input)[:SUMMARY_LIMIT]


PATCH_JOIN = ", "


def summarize_patch(paths: list[str]) -> str:
    """The files a patch touches, whole paths only: `a.py, b.py, +3 more`."""
    shown = list(paths)
    while True:
        rest = len(paths) - len(shown)
        text = PATCH_JOIN.join([*shown, *([f"+{rest} more"] if rest else [])])
        if len(text) <= SUMMARY_LIMIT or len(shown) <= 1:
            return text[:SUMMARY_LIMIT]
        shown.pop()


def _lock_on_windows(lock: Any) -> bool:
    try:
        import msvcrt
    except ImportError:
        return False
    deadline = time.monotonic() + 10.0
    while True:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.005)


def _unlock_on_windows(lock: Any) -> None:
    try:
        import msvcrt

        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
    except (ImportError, OSError):
        pass


@contextmanager
def _locked(log_path: Path):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    lock = open(str(log_path) + ".lock", "a+b")
    win_locked = False
    try:
        try:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX)
        except ImportError:
            win_locked = _lock_on_windows(lock)
        yield
    finally:
        if win_locked:
            _unlock_on_windows(lock)
        lock.close()


def _decide(text: str, deny: list[str], ask: list[str]) -> tuple[str, str | None]:
    for pat in deny:
        if re.search(pat, text):
            return "deny", f"treering: matched deny rule /{pat}/"
    for pat in ask:
        if re.search(pat, text):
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


def _is_codex(event: dict[str, Any]) -> bool:
    """Codex can also run hooks written for Claude Code, such as an imported plugin's, which
    do not say `--module codex`. Its events have a `turn_id`; Claude Code's do not."""
    transcript = str(event.get("transcript_path") or "").replace("\\", "/")
    return bool(event.get("turn_id")) or transcript.rsplit("/", 1)[-1].startswith("rollout-")


def _codex_permission(decision: str, reason: str) -> str:
    """Codex does not support `ask` from a hook: it reports the hook as failed and runs the
    call anyway, so a rule that wants a human has to deny."""
    if decision == "ask":
        reason = f"{reason} (needs a human; run it yourself)"
    return _permission("deny", reason)


def _child_conversation(event: dict[str, Any]) -> str | None:
    child = event.get("child_conversation_id") or event.get("conversation_id")
    parent = event.get("parent_conversation_id") or event.get("parent_agent_id")
    return str(child) if child and parent and child != parent else None


def _adopt_by_parent(log: LogTail, payload: dict[str, Any]) -> None:
    run_id = payload.get(RUN_ID)
    agent_id = payload.get("agent_id")
    having = ('"child_run"', '"agent_id"') if run_id else ()
    for ring in log.recent(ADOPTION_WINDOW, *having):
        if ring.payload.get("child_run") == run_id or (
            agent_id and ring.payload.get("agent_id") == agent_id and ring.run_id != run_id
        ):
            payload[RUN_ID] = ring.run_id
            payload.setdefault(
                "agent_id",
                ring.payload.get("agent_id") or ring.payload.get("child_run") or run_id,
            )
            if ring.payload.get("agent_type"):
                payload.setdefault("agent_type", ring.payload["agent_type"])
            return


def _from_cursor(event: dict[str, Any]) -> dict[str, Any]:
    child = _child_conversation(event)
    return event | {
        "agent": "grok-build",
        "hook_event_name": CURSOR_EVENTS[event["hook_event_name"]],
        "session_id": (
            event.get("parent_conversation_id")
            or event.get("parent_agent_id")
            or event.get("conversation_id")
        ),
        "agent_id": (
            event.get("subagent_id")
            or event.get("parent_tool_call_id")
            or event.get("agent_id")
            or child
        ),
        "agent_type": event.get("subagent_type") or event.get("agent_type"),
        "model_id": event.get("subagent_model") or event.get("model_id"),
        "child_run": child,
        "tool_response": event.get("tool_output", event.get("tool_response")),
        "error": event.get("error_message", event.get("error")),
    }


def _usage(event: dict[str, Any]) -> dict[str, int]:
    usage = {}
    for field, name in USAGE_FIELDS.items():
        value = event.get(field)
        if isinstance(value, int | float) and not isinstance(value, bool) and value >= 0:
            usage[name] = int(value)
    return usage if "input" in usage or "output" in usage else {}


READ_TOOLS = frozenset({"read", "view", "read_file", "notebookread"})
READ_PATH_KEYS = ("file_path", "filePath", "target_file", "path")
READ_SLICE_LIMIT = 8 << 20


def _line_number(value: Any) -> int:
    try:
        return max(int(value), 0)
    except (TypeError, ValueError):
        return 0


def read_size(tool_input: Any, cwd: str | None = None) -> int:
    """How many bytes a file read hands the model, measured on the file itself.

    Grok Build gives the hook a short note instead of the text it read, so the size of the
    hook's `tool_output` says almost nothing about the tokens a read cost. The file is still
    there when the hook runs: its size, or the size of the lines read (offset and limit), is
    what the model got. 0 when there is no such file."""
    if not isinstance(tool_input, dict):
        return 0
    raw = next((tool_input[k] for k in READ_PATH_KEYS if tool_input.get(k)), None)
    if not raw:
        return 0
    path = Path(str(raw)).expanduser()
    if not path.is_absolute() and cwd:
        path = Path(cwd) / path
    try:
        size = path.stat().st_size if path.is_file() else 0
    except OSError:
        return 0
    start = _line_number(tool_input.get("offset") or tool_input.get("start_line_one_indexed"))
    limit = _line_number(tool_input.get("limit"))
    end = _line_number(tool_input.get("end_line_one_indexed"))
    if not (start or limit or end) or size > READ_SLICE_LIMIT:
        return size
    first = max(start - 1, 0)  # line numbers count from 1
    if end:
        limit = max(end - first, 0)
    try:
        with path.open("rb") as f:
            lines = f.read().splitlines(keepends=True)
    except OSError:
        return size
    return sum(len(x) for x in lines[first : first + limit if limit else None])


def _byte_size(value: Any) -> int:
    if value is None:
        return 0
    text = value if isinstance(value, str) else _canonical(value)
    return len(text.encode("utf-8"))


def _model_name(event: dict[str, Any]) -> str:
    model = event.get("model_id") or event.get("model")
    if isinstance(model, dict):
        model = model.get("modelID") or model.get("id")
    return str(model or "").split("@", 1)[0].rsplit("/", 1)[-1]


def _model_effort(event: dict[str, Any], conversation_id: str) -> str:
    for key in ("effort", "reasoning_effort", "variant"):
        val = event.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip().lower()
    for key in ("model", "model_id"):
        raw = event.get(key)
        if isinstance(raw, dict):
            raw = raw.get("modelID") or raw.get("id")
        found = effort_from_model(str(raw or ""))
        if found:
            return found
    if conversation_id:
        return cursor_effort(conversation_id)
    return ""


_CODEX_EXIT = re.compile(r"Exit code: (-?\d+)\n")


def _codex_succeeded(event: dict[str, Any]) -> bool | None:
    """Codex hands the hook the output alone. A patch's output starts with its exit code; a
    command's is only in the session transcript."""
    response = event.get("tool_response")
    if event.get("tool_name") == "apply_patch" and isinstance(response, str):
        found = _CODEX_EXIT.match(response)
        return int(found.group(1)) == 0 if found else None
    if event.get("tool_name") == "Bash":
        code = exit_code(event.get("transcript_path"), event.get("tool_use_id"))
        return None if code is None else code == 0
    return _succeeded(response)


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


def _last_bundle_sha(log: LogTail, run_id: Any) -> str | None:
    if not run_id:
        return None
    for ring in log.recent(ADOPTION_WINDOW, '"bundle_sha"'):
        if ring.run_id != run_id:
            continue
        ctx = ring.payload.get("context")
        if isinstance(ctx, dict) and ctx.get("bundle_sha"):
            return str(ctx["bundle_sha"])
    return None


def _already_recorded(log: LogTail, payload: dict[str, Any]) -> bool:
    use_id = payload.get("tool_use_id")
    if use_id:
        action = payload["action"].lower()
        return any(
            r.payload.get("tool_use_id") == use_id and r.action.lower() == action
            for r in log.recent(DEDUPE_WINDOW)
        )
    if payload["action"].startswith(("tool:", "result:")):
        return False
    last = next(log.recent(1), None)
    if last is None or last.action != payload["action"] or last.run_id != payload.get(RUN_ID):
        return False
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
    elif module == "claude-code" and _is_codex(event):
        module = "codex"
    name = str(event.get("hook_event_name", ""))
    tool = str(event.get("tool_name", "?"))
    tool_input = event.get("tool_input", {})
    text = main_text(tool_input)
    summary = text[:SUMMARY_LIMIT]
    if tool.lower() == "apply_patch" and (patched := patch_paths(tool_input)):
        summary = summarize_patch(patched)
        text = PATCH_JOIN.join(patched)
    payload: dict[str, Any] = {
        RUN_ID: event.get("session_id"),
        "module": str(event.get("agent", module)),
        "tool_use_id": event.get("tool_use_id"),
        "cwd": event.get("cwd"),
        "summary": summary,
        "input_hash": _sha(tool_input),
        "input_bytes": _byte_size(tool_input),
    }
    model = _model_name(event)
    if model:
        payload["model"] = model
    conv_id = str(event.get("conversation_id") or "") if cursor else ""
    effort = _model_effort(event, conv_id)
    if effort:
        payload["effort"] = effort

    session = str(payload[RUN_ID] or "")
    if payload["module"] == "claude-code" and session.startswith(OPENCODE_SESSION_PREFIX):
        payload["module"] = "opencode"
    lineage = None
    if payload["module"] == "opencode":
        lineage = opencode_lineage(session)
        if event.get("parent_session_id"):
            parent = str(event["parent_session_id"])
            top = lineage[0] if lineage else (opencode_lineage(parent) or (parent, ""))[0]
            title = str(event.get("agent_type") or (lineage or ("", ""))[1])
            lineage = (top, title)
    elif payload["module"] in ("cursor", "grok-build"):
        if event.get("child_run"):
            if name == "UserPromptSubmit":
                return HookResult(json.dumps({"continue": True}), 0)
            if not event.get("agent_type"):
                found = cursor_lineage(str(event["child_run"]))
                if found and found[1]:
                    event = event | {"agent_type": found[1]}
        else:
            lineage = cursor_lineage(session)
    if lineage:
        if name == "UserPromptSubmit":
            return HookResult(json.dumps({"continue": True}) if cursor else None, 0)
        payload[RUN_ID] = lineage[0]
        kind = event.get("agent_type") or lineage[1] or "subagent"
        extra = {"agent_id": event.get("agent_id") or session, "agent_type": kind}
        if cursor:
            extra["child_run"] = session
        event = event | extra
    duration = event.get("duration_ms", event.get("duration"))
    if isinstance(duration, int | float):
        payload["duration_ms"] = duration
    for key in ("agent_id", "agent_type", "child_run"):
        if event.get(key):
            payload[key] = str(event[key])

    stdout = None
    if name == "PreToolUse":
        decision, reason = _decide(text, deny or [], ask or [])
        payload["action"] = f"tool:{tool}"
        ref = detect_item_from_call(tool, tool_input, event.get("cwd"))
        if ref:
            payload["harness_ref"] = ref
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
                permission = _permission
                if cursor:
                    permission = _cursor_permission
                elif payload["module"] == "codex":
                    permission = _codex_permission
                stdout = permission(decision, reason)
    elif name == "PostToolUse":
        response = event.get("tool_response")
        payload |= {
            "action": f"result:{tool}",
            "output_hash": _sha(response),
            "output_bytes": _byte_size(response),
        }
        if cursor and tool.lower() in READ_TOOLS:
            measured = read_size(tool_input, event.get("cwd"))
            if measured > payload["output_bytes"]:
                payload |= {"output_bytes": measured, "output_measured": True}
        codex = payload["module"] == "codex"
        ok = _codex_succeeded(event) if codex else _succeeded(response)
        if ok is not None:
            payload["ok"] = ok
    elif name == "PostToolUseFailure":
        error = str(event.get("error") or "")[:SUMMARY_LIMIT]
        payload |= {"action": f"result:{tool}", "ok": False, "error": error}
    elif name == "UserPromptSubmit":
        prompt = str(event.get("prompt", ""))
        payload |= {
            "action": "prompt",
            "summary": clean_prompt(prompt)[:SUMMARY_LIMIT],
            "input_hash": _sha(prompt),
            "prompt_from": prompt_source(prompt),
        }
        if cursor:
            stdout = json.dumps({"continue": True})
    elif name == "Stop":
        payload |= {"action": "event:Stop", "summary": str(event.get("generation_id") or "")}
        usage = _usage(event)
        if usage:
            payload["usage"] = usage
        if cursor:
            stdout = json.dumps({})
    else:
        payload |= {"action": f"event:{name or 'unknown'}"}
        if event.get("agent_type"):
            task = " ".join(str(event.get("task") or event.get("description") or "").split())
            label = f"{event['agent_type']}: {task}" if task else str(event["agent_type"])
            payload["summary"] = label[:SUMMARY_LIMIT]

    try:
        with _locked(log_path):
            log = LogTail(log_path)
            if cursor and not payload.get("child_run"):
                _adopt_by_parent(log, payload)
            if name in ("UserPromptSubmit", "PreToolUse"):
                last_sha = _last_bundle_sha(log, payload.get(RUN_ID))
                if name == "UserPromptSubmit" or last_sha is None:
                    snap = snapshot_context(
                        event.get("cwd"),
                        home=home,
                        agent=payload["module"],
                        observe=observe,
                        rules_count=len(rules),
                    )
                    if snap["items"] and snap["bundle_sha"] != last_sha:
                        payload["context"] = snap
                    if name == "UserPromptSubmit":
                        prompt_refs = detect_items_from_prompt(
                            str(event.get("prompt", "")), snap["items"]
                        )
                        if prompt_refs:
                            payload["prompt_refs"] = prompt_refs
            if not _already_recorded(log, payload):
                log.append(**payload)
    except Exception as e:
        # A log that cannot be written must not undo a rule's deny or ask.
        if name != "PreToolUse" or not stdout:
            raise
        print(f"treering hook: not recorded: {e}", file=sys.stderr)
    return HookResult(stdout, 0)


def _debug_dump(event: Any) -> None:
    target = os.environ.get("TREERING_DEBUG_EVENTS")
    if not target or not isinstance(event, dict):
        return
    shape = {"event": event.get("hook_event_name"), "keys": sorted(event)}
    shape |= {key: str(event[key])[:40] for key in DEBUG_ID_KEYS if event.get(key)}
    with open(target, "a", encoding="utf-8") as f:
        f.write(json.dumps(shape) + "\n")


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
        _debug_dump(event)
        result = run_hook(event, log_path, deny, ask, module, rules, observe)
    except Exception as e:
        print(f"treering hook: {e}", file=sys.stderr)
        return 1
    if result.stdout:
        print(result.stdout)
    return result.exit_code
