"""What the person's own Codex account says a thread cost.

Codex can answer this itself: `codex app-server` has `account/usage/read`, which uses Codex's
own sign-in, so TreeRing never sees a token. It goes over the network, so `treering codex-usage
--off` stops it, and the views never wait for it: they show what was fetched before, the
estimate for the rest, and start a fetch in the background for what is missing.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from treering.notice import load_state, save_state

APPS = ("ChatGPT.app", "Codex.app")
FETCH_TIMEOUT = 60.0
RETRY_SECONDS = 60.0  # doubles with each try for the same token count
MAX_TRIES = 6
MAX_THREADS = 50


def usage_file() -> Path:
    cache_home = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(cache_home) / "treering" / "codex-usage.json"


def is_on() -> bool:
    return not load_state(usage_file()).get("off")


def set_on(on: bool) -> None:
    """Off also forgets what was fetched."""
    save_state(usage_file(), {"threads": _threads()} if on else {"off": True})


def _threads() -> dict[str, dict[str, Any]]:
    threads = load_state(usage_file()).get("threads")
    if not isinstance(threads, dict):
        return {}
    return {name: known for name, known in threads.items() if isinstance(known, dict)}


def binaries() -> list[str]:
    """The app's own copy first: it is the one that is kept up to date and signed in."""
    if os.environ.get("TREERING_CODEX_BIN"):
        chosen = shutil.which(os.environ["TREERING_CODEX_BIN"])
        return [chosen] if chosen else []
    inside = "Contents/Resources/codex-cli/bin/codex"
    found = [str(Path("/Applications") / app / inside) for app in APPS]
    found = [path for path in found if os.access(path, os.X_OK)]
    on_path = shutil.which("codex")
    return [*found, on_path] if on_path else found


def _ask(binary: str, threads: list[str]) -> dict[str, dict[str, Any]]:
    """`{thread: {usd, tokens}}` for the threads the account has a dollar figure for."""
    try:
        server = subprocess.Popen(
            [binary, "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return {}
    assert server.stdin and server.stdout
    timer = threading.Timer(FETCH_TIMEOUT, server.kill)
    timer.start()
    found: dict[str, dict[str, Any]] = {}

    def send(message: dict[str, Any]) -> None:
        server.stdin.write(json.dumps(message) + "\n")  # type: ignore[union-attr]
        server.stdin.flush()  # type: ignore[union-attr]

    def call(number: int, method: str, params: dict[str, Any]) -> Any:
        send({"id": number, "method": method, "params": params})
        for line in server.stdout:  # type: ignore[union-attr]
            try:
                answer = json.loads(line)
            except ValueError:
                continue
            if isinstance(answer, dict) and answer.get("id") == number:
                return answer.get("result")
        return None

    try:
        client = {"name": "treering", "title": "TreeRing", "version": "1"}
        if call(0, "initialize", {"clientInfo": client}) is None:
            return {}
        send({"method": "initialized"})
        for number, thread in enumerate(threads, 1):
            reported = _reported(call(number, "account/usage/read", {"threadId": thread}))
            if reported:
                found[thread] = reported
    except (OSError, ValueError):
        pass
    finally:
        timer.cancel()
        server.kill()
        server.communicate()
    return found


def _reported(result: Any) -> dict[str, Any] | None:
    usage = result.get("threadUsage") if isinstance(result, dict) else None
    if not isinstance(usage, dict):
        return None
    # Null means unknown. Zero is what a flat plan is billed, which says nothing of the cost.
    micros = usage.get("nativeUsageUsdMicros")
    if not isinstance(micros, int) or micros <= 0:
        return None
    groups = [g for g in usage.get("groups") or [] if isinstance(g, dict)]
    return {"usd": micros / 1e6, "tokens": sum(g.get("totalTokens") or 0 for g in groups)}


def fetch(threads: Iterable[str]) -> int:
    """Ask the account about these threads and keep the answers. How many it knew."""
    asked = list(dict.fromkeys(threads))[:MAX_THREADS]
    found: dict[str, dict[str, Any]] = {}
    for binary in binaries() if asked else []:
        found = _ask(binary, asked)
        if found:
            break
    state = load_state(usage_file())
    if found and not state.get("off"):
        known = _threads()
        for thread, reported in found.items():
            known[thread] = known.get(thread, {}) | reported
        save_state(usage_file(), state | {"threads": known})
    return len(found)


def reported_usd(tokens: dict[str, int]) -> dict[str, float]:
    """What the account reports for each thread, given the tokens its rollout file adds up to.
    An amount for another token count is out of date, so it is left out and fetched again."""
    state = load_state(usage_file())
    if state.get("off") or not binaries():
        return {}
    known, now = _threads(), time.time()
    fresh: dict[str, float] = {}
    due = []
    for thread, count in tokens.items():
        mine = known.setdefault(thread, {})
        if mine.get("tokens") == count and mine.get("usd"):
            fresh[thread] = float(mine["usd"])
            continue
        tries = mine.get("tries", 0) if mine.get("wanted") == count else 0
        waited = now - mine.get("asked", 0)
        if (
            len(due) < MAX_THREADS
            and tries < MAX_TRIES
            and waited >= RETRY_SECONDS * 2 ** max(tries - 1, 0)
        ):
            mine.update(wanted=count, tries=tries + 1, asked=now)
            due.append(thread)
    if due:
        try:
            save_state(usage_file(), state | {"threads": known})
        except OSError:
            return fresh
        _fetch_later(due)
    return fresh


def _fetch_later(threads: list[str]) -> None:
    try:
        subprocess.Popen(
            [sys.executable, "-m", "treering.codex_usage", *threads],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        return


if __name__ == "__main__":
    fetch(sys.argv[1:])
