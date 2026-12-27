"""Suggestions in a terminal Claude Code, at no token cost.

`treering notice` runs as a Stop hook. When the log holds suggestions a person has not been
told about yet, it prints `{"systemMessage": ...}`: Claude Code shows that line to the person
and never adds it to the model's context. It prints nothing otherwise, never blocks the stop
and always exits 0. Each suggestion is announced once; the ids announced so far live in the
same state file as the dismissed ones.

`treering statusline` prints the count of open suggestions for Claude Code's status line,
after whatever status line command the person already had (`--wrap`). It only reads the
state file the notice left behind, so it stays fast however long the log grows.

`--os` adds a macOS (or Linux) system notification. It is off unless a person asks for it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

NOTIFIED_KEEP = 500
# The person waits while this runs and the hook is stopped after 10 seconds, so a busy month is
# looked at from its latest rings back. `treering suggest` looks at all of it.
MOST_RINGS = 50_000
WRAP_TIMEOUT = 5.0
TITLE = "TreeRing"


def load_state(state: Path) -> dict[str, Any]:
    if not state.is_file():
        return {}
    try:
        data = json.loads(state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(state: Path, data: dict[str, Any]) -> None:
    state.parent.mkdir(parents=True, exist_ok=True)
    tmp = state.with_name(state.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(state)


def is_off(state: Path) -> bool:
    return bool(load_state(state).get("off"))


def set_off(state: Path, off: bool) -> None:
    """The person's switch for suggestions, shared by the sidebar, the notice and the status
    line. Off: no notification, no badge, no line under the answer, nothing in the status line.
    `treering suggest` still answers when asked."""
    saved = load_state(state)
    saved["off"] = off
    save_state(state, saved)


def message(fresh: list[dict[str, Any]], total: int) -> str:
    """The one line shown under the agent's last answer."""
    first = fresh[0]["title"]
    more = len(fresh) - 1
    head = f"TreeRing: {first}" + (f" (+{more} more)" if more else "")
    them = {1: "it", 2: "both"}.get(total, f"all {total}")
    return f"💡 {head}. Run `treering suggest` to see {them}."


def os_notify(text: str) -> bool:
    """Fire and forget; a missing notifier is not an error."""
    if sys.platform == "darwin" and shutil.which("osascript"):
        body = text.replace("\\", "\\\\").replace('"', '\\"')
        argv = ["osascript", "-e", f'display notification "{body}" with title "{TITLE}"']
    elif shutil.which("notify-send"):
        argv = ["notify-send", TITLE, text]
    else:
        return False
    try:
        subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return False
    return True


def notice(log: Path, use_os: bool = False) -> str | None:
    """Refresh the cached suggestions; return the line to show, or None when nothing is new."""
    from treering.history import suggest_rings
    from treering.suggest import DEFAULT_DAYS, state_file, suggest

    state = state_file(log)
    if not log.is_file() or is_off(state):
        return None
    data = suggest(suggest_rings(log, DEFAULT_DAYS, MOST_RINGS)[0], limit=0, state=state)
    shown = data["suggestions"]
    saved = load_state(state)
    told = [str(x) for x in saved.get("notified", [])]
    fresh = [s for s in shown if s["id"] not in told]
    saved["open"] = [s["id"] for s in shown]
    saved["notified"] = (told + [s["id"] for s in fresh])[-NOTIFIED_KEEP:]
    save_state(state, saved)
    if not fresh:
        return None
    text = message(fresh, len(shown))
    if use_os:
        os_notify(text.removeprefix("💡 ").replace("`", ""))
    return text


def run_notice(log: Path, use_os: bool = False) -> int:
    """The Stop hook: a JSON line on stdout or nothing, and exit 0 whatever happens."""
    try:
        sys.stdin.read() if not sys.stdin.isatty() else None
    except (OSError, ValueError):
        pass
    try:
        text = notice(log, use_os)
    except Exception:  # a notice must never get in the way of the agent
        return 0
    if text:
        print(json.dumps({"systemMessage": text}, ensure_ascii=False))
    return 0


def settled(log: Path, suggestion_id: str) -> None:
    """A suggestion applied or accepted: off the status line now, not at the next stop."""
    from treering.suggest import state_file

    state = state_file(log)
    saved = load_state(state)
    if suggestion_id in saved.get("open", []):
        saved["open"] = [i for i in saved["open"] if i != suggestion_id]
        save_state(state, saved)


def open_count(log: Path) -> int:
    from treering.suggest import state_file

    saved = load_state(state_file(log))
    if saved.get("off"):
        return 0
    gone = {str(x) for x in saved.get("dismissed", [])}
    return len([i for i in saved.get("open", []) if i not in gone])


def badge(count: int, colour: bool = True) -> str:
    if not count:
        return ""
    text = f"💡 {count} TreeRing suggestion{'s' if count != 1 else ''}"
    return f"\033[33m{text}\033[0m" if colour else text


def statusline(log: Path, wrap: str | None, stdin: str, colour: bool = True) -> str:
    """The person's own status line (if any) with the suggestion count after it."""
    own = ""
    if wrap:
        try:
            done = subprocess.run(
                wrap,
                shell=True,
                input=stdin,
                capture_output=True,
                text=True,
                timeout=WRAP_TIMEOUT,
            )
            own = done.stdout.rstrip("\n")
        except (OSError, subprocess.SubprocessError):
            own = ""
    try:
        mark = badge(open_count(log), colour)
    except Exception:
        mark = ""
    if not mark:
        return own
    if not own:
        return mark
    lines = own.split("\n")
    lines[-1] = f"{lines[-1]}  {mark}"
    return "\n".join(lines)


def run_statusline(log: Path, wrap: str | None, plain: bool = False) -> int:
    try:
        stdin = "" if sys.stdin.isatty() else sys.stdin.read()
    except (OSError, ValueError):
        stdin = ""
    out = statusline(log, wrap, stdin, colour=not plain)
    if out:
        print(out)
    return 0
