"""`treering init`: attach the hook to every coding agent on this machine in one command."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import sys
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from treering.protect import state as protect_state
from treering.ringlog import key_file_for
from treering.sidebar import find_cursor_cli, install_sidebar, remove_sidebar

INSTALL_HINT = "uv tool install treering"
EPHEMERAL_MARKERS = ("/archive-v", "/builds-v", "/.cache/uv/", "/uv/cache/")
TOOL_EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure")
HOOK_EVENTS = (*TOOL_EVENTS, "UserPromptSubmit", "SubagentStart", "SubagentStop", "Stop")
# Codex reads the same three-level shape as Claude Code but has no PostToolUseFailure: a
# failed command arrives as a PostToolUse.
CODEX_HOOK_EVENTS = (
    "PreToolUse",
    "PostToolUse",
    "UserPromptSubmit",
    "SubagentStart",
    "SubagentStop",
    "Stop",
)
CURSOR_HOOK_EVENTS = (
    "preToolUse",
    "postToolUse",
    "postToolUseFailure",
    "beforeSubmitPrompt",
    "subagentStart",
    "subagentStop",
    "stop",
)
PLUGIN_MARK = "treering-managed"
_OURS = re.compile(r"treering(?:\.cli)?(?:\.exe)?[\"']?\s+[\"']?(?:hook|notice)\b", re.IGNORECASE)
_OUR_STATUSLINE = re.compile(
    r"treering(?:\.cli)?(?:\.exe)?[\"']?\s+[\"']?statusline\b", re.IGNORECASE
)
_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9_+=:./-][A-Za-z0-9_+=:./~-]*$")


class InitError(Exception):
    pass


@dataclass
class Plan:
    home: Path
    cwd: Path
    scope: str = "user"
    log: Path | None = None
    observe: bool = False
    disable: list[str] = field(default_factory=list)
    command: list[str] | None = None
    sidebar: bool = False
    notice: bool = True
    statusline: bool = True
    os_notify: bool = False

    @property
    def log_path(self) -> Path:
        return self.log or self.home / ".treering" / "rings.jsonl"

    @property
    def claude_settings(self) -> Path:
        if self.scope == "project":
            return self.cwd / ".claude" / "settings.local.json"
        return Path(os.environ.get("CLAUDE_CONFIG_DIR", self.home / ".claude")) / "settings.json"

    @property
    def codex_hooks(self) -> Path:
        if self.scope == "project":
            return self.cwd / ".codex" / "hooks.json"
        return Path(os.environ.get("CODEX_HOME", self.home / ".codex")) / "hooks.json"

    @property
    def cursor_hooks(self) -> Path:
        base = self.cwd if self.scope == "project" else self.home
        return base / ".cursor" / "hooks.json"

    @property
    def opencode_plugin(self) -> Path:
        if self.scope == "project":
            return self.cwd / ".opencode" / "plugins" / "treering.ts"
        config = Path(os.environ.get("XDG_CONFIG_HOME", self.home / ".config"))
        return config / "opencode" / "plugins" / "treering.ts"


def find_executable() -> list[str]:
    found = shutil.which("treering")
    if not found:
        argv0 = Path(sys.argv[0])
        # uv's launcher drops `.exe` from argv[0] on Windows.
        names = [argv0, argv0.with_name(argv0.name + ".exe")]
        found = next((str(p) for p in names if p.name.startswith("treering") and p.exists()), None)
    if not found:
        raise InitError(f"`treering` is not on PATH. Install it first:\n  {INSTALL_HINT}")
    path = os.path.abspath(found)
    if any(m in path.replace("\\", "/") for m in EPHEMERAL_MARKERS):
        raise InitError(
            f"{path} lives in a throwaway cache (uvx), so a hook pointing at it would "
            f"break when the cache is cleaned. Install it first:\n  {INSTALL_HINT}"
        )
    return [path]


def hook_commands(plan: Plan) -> tuple[list[str], list[str]]:
    base = [*(plan.command or find_executable()), "hook", "--log", str(plan.log_path)]
    pre = [*base, "--policy", "default"]
    for rule in plan.disable:
        pre += ["--disable", rule]
    if plan.observe:
        pre.append("--observe")
    return pre, base


def _on_windows() -> bool:
    return sys.platform == "win32"


def _plain_windows_line(argv: list[str]) -> str | None:
    """A line that cmd, PowerShell and Git Bash all read the same way, if one exists.

    Windows accepts forward slashes, and an unquoted token without spaces or shell
    metacharacters means the same thing in all three shells, so that is the safest form.
    """
    tokens = [arg.replace("\\", "/") for arg in argv]
    if all(_SAFE_TOKEN.match(token) for token in tokens):
        return " ".join(tokens)
    return None


def _powershell_line(argv: list[str]) -> str:
    quoted = ["'" + arg.replace("\\", "/").replace("'", "''") + "'" for arg in argv]
    return "& " + " ".join(quoted)


def claude_handler(argv: list[str], windows: bool | None = None) -> dict[str, Any]:
    """A Claude Code command hook that runs `argv` on this platform.

    On Windows Claude Code runs a hook's command in Git Bash, or in PowerShell when Git
    Bash is missing. When no line reads the same in both, use exec form (`args`), which
    starts treering.exe directly with no shell at all.
    """
    windows = _on_windows() if windows is None else windows
    if not windows:
        return {"type": "command", "command": shlex.join(argv), "timeout": 10}
    line = _plain_windows_line(argv)
    if line is not None:
        return {"type": "command", "command": line, "timeout": 10}
    return {"type": "command", "command": argv[0], "args": argv[1:], "timeout": 10}


def cursor_command(argv: list[str], windows: bool | None = None) -> str:
    """A Grok Build / Cursor hooks.json command that runs `argv` on this platform.

    Grok Build runs hook commands through PowerShell on Windows, so a line that needs
    quoting is written with PowerShell's call operator.
    """
    windows = _on_windows() if windows is None else windows
    if not windows:
        return shlex.join(argv)
    return _plain_windows_line(argv) or _powershell_line(argv)


def _read_settings(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
    except ValueError as e:
        raise InitError(f"{path} is not valid JSON ({e}); left untouched") from e
    if not isinstance(data, dict):
        raise InitError(f"{path} is not a JSON object; left untouched")
    return data


def _write_json(path: Path, data: dict[str, Any]) -> None:
    backup = path.with_name(path.name + ".treering-bak")
    if path.exists() and not backup.exists():
        shutil.copy2(path, backup)
    path = path.resolve()  # a settings file linked from a dotfiles folder stays a link
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _is_ours(handler: Any) -> bool:
    if not isinstance(handler, dict):
        return False
    args = handler.get("args")
    line = " ".join([str(handler.get("command", "")), *(args if isinstance(args, list) else [])])
    return bool(_OURS.search(line))


def _strip_ours(settings: dict[str, Any]) -> bool:
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return False
    changed = False
    for event in list(hooks):
        groups = hooks[event]
        if not isinstance(groups, list):
            continue
        kept = []
        for group in groups:
            handlers = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(handlers, list):
                kept.append(group)
                continue
            rest = [h for h in handlers if not _is_ours(h)]
            changed |= len(rest) != len(handlers)
            if rest:
                kept.append({**group, "hooks": rest})
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if not hooks:
        del settings["hooks"]
    return changed


def install_claude(path: Path, pre: list[str], post: list[str]) -> None:
    settings = _read_settings(path)
    _strip_ours(settings)
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise InitError(f"{path}: `hooks` is not an object; left untouched")
    for event in HOOK_EVENTS:
        argv = pre if event == "PreToolUse" else post
        group: dict[str, Any] = {"hooks": [claude_handler(argv)]}
        if event in TOOL_EVENTS:
            group = {"matcher": "*", **group}
        hooks.setdefault(event, []).append(group)
    _write_json(path, settings)


def install_codex(path: Path, pre: list[str], post: list[str]) -> None:
    settings = _read_settings(path)
    _strip_ours(settings)
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise InitError(f"{path}: `hooks` is not an object; left untouched")
    for event in CODEX_HOOK_EVENTS:
        argv = [*(pre if event == "PreToolUse" else post), "--module", "codex"]
        handler = {"type": "command", "command": cursor_command(argv), "timeout": 10}
        group: dict[str, Any] = {"hooks": [handler]}
        if event in TOOL_EVENTS:
            group = {"matcher": "*", **group}
        hooks.setdefault(event, []).append(group)
    _write_json(path, settings)


def remove_codex(path: Path) -> bool:
    if not path.exists():
        return False
    settings = _read_settings(path)
    if not _strip_ours(settings):
        return False
    _write_json(path, settings)
    return True


def _split_command(cmd: str) -> list[str]:
    if os.name == "nt":
        return [
            p[1:-1] if len(p) >= 2 and p[0] == p[-1] == '"' else p
            for p in shlex.split(cmd, posix=False)
        ]
    return shlex.split(cmd)


def _wrapped(command: str) -> str | None:
    """The person's own status line command that ours runs first, if any."""
    try:
        argv = _split_command(command)
    except ValueError:
        return None
    if "--wrap" in argv[:-1]:
        return argv[argv.index("--wrap") + 1]
    return None


def _kept_statusline(settings_path: Path) -> Path:
    """The person's own status line, kept as it was so `--remove` can put it back on any
    platform (a Windows command line does not split back reliably)."""
    return settings_path.with_name(settings_path.name + ".treering-statusline")


def _restore_statusline(settings: dict[str, Any], settings_path: Path) -> bool:
    line = settings.get("statusLine")
    if not isinstance(line, dict) or not _OUR_STATUSLINE.search(str(line.get("command", ""))):
        return False
    kept = _kept_statusline(settings_path)
    if kept.is_file():
        try:
            mine = json.loads(kept.read_text(encoding="utf-8"))
        except ValueError:
            mine = None
        kept.unlink()
        if isinstance(mine, dict) and mine.get("command"):
            settings["statusLine"] = mine
            return True
    own = _wrapped(str(line["command"]))
    if own:
        settings["statusLine"] = {**line, "command": own}
    else:
        del settings["statusLine"]
    return True


def install_claude_extras(path: Path, plan: Plan) -> list[str]:
    """The Stop notice and the status line count. Neither reaches the model: the notice is a
    `systemMessage` and a status line is drawn by Claude Code itself. A status line the person
    already has keeps running; ours only adds the count after it."""
    if not (plan.notice or plan.statusline):
        return []
    base = [*(plan.command or find_executable())]
    log = ["--log", str(plan.log_path)]
    settings = _read_settings(path)
    lines: list[str] = []
    if plan.notice:
        argv = [*base, "notice", *log, *(["--os"] if plan.os_notify else [])]
        hooks = settings.setdefault("hooks", {})
        if not isinstance(hooks, dict):
            raise InitError(f"{path}: `hooks` is not an object; left untouched")
        handler = claude_handler(argv)
        hooks.setdefault("Stop", []).append({"hooks": [handler]})
        lines.append("notice    new suggestions show under the agent's answer (no tokens)")
        if plan.os_notify:
            lines.append("          and as a system notification")
    if plan.statusline:
        line = settings.get("statusLine")
        kept = _kept_statusline(path)
        if isinstance(line, dict) and _OUR_STATUSLINE.search(str(line.get("command", ""))):
            try:
                mine = json.loads(kept.read_text(encoding="utf-8")) if kept.is_file() else {}
            except ValueError:
                mine = {}
            own = str(mine.get("command") or "") or _wrapped(str(line["command"]))
        elif isinstance(line, dict) and line.get("command"):
            own = str(line["command"])
            kept.write_text(json.dumps(line, indent=2) + "\n", encoding="utf-8")
        else:
            own, line = None, {"type": "command"}
        argv = [*base, "statusline", *log, *(["--wrap", own] if own else [])]
        # A status line is one command line, never exec form: the same quoting as Grok Build's.
        settings["statusLine"] = {**line, "type": "command", "command": cursor_command(argv)}
        kept = ", after your own status line" if own else ""
        lines.append(f"status    open suggestion count in the status line{kept}")
    _write_json(path, settings)
    return lines


def remove_claude(path: Path) -> bool:
    if not path.exists():
        return False
    settings = _read_settings(path)
    stripped = _strip_ours(settings)
    restored = _restore_statusline(settings, path)
    if not (stripped or restored):
        return False
    _write_json(path, settings)
    return True


def render_plugin(pre: list[str], post: list[str]) -> str:
    template = resources.files("treering").joinpath("opencode_plugin.ts").read_text("utf-8")
    return template.replace("__PRE__", json.dumps(pre)).replace("__POST__", json.dumps(post))


def install_opencode(path: Path, pre: list[str], post: list[str]) -> None:
    if path.exists() and PLUGIN_MARK not in path.read_text(encoding="utf-8"):
        raise InitError(f"{path} exists and was not written by treering; left untouched")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_plugin(pre, post), encoding="utf-8")


def remove_opencode(path: Path) -> bool:
    if not path.exists() or PLUGIN_MARK not in path.read_text(encoding="utf-8"):
        return False
    path.unlink()
    return True


def _strip_cursor(config: dict[str, Any]) -> bool:
    hooks = config.get("hooks")
    if not isinstance(hooks, dict):
        return False
    changed = False
    for event in list(hooks):
        entries = hooks[event]
        if not isinstance(entries, list):
            continue
        rest = [e for e in entries if not _is_ours(e)]
        changed |= len(rest) != len(entries)
        if rest:
            hooks[event] = rest
        else:
            del hooks[event]
    return changed


def install_cursor(path: Path, pre: list[str], post: list[str]) -> None:
    config = _read_settings(path)
    _strip_cursor(config)
    config.setdefault("version", 1)
    hooks = config.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise InitError(f"{path}: `hooks` is not an object; left untouched")
    for event in CURSOR_HOOK_EVENTS:
        argv = pre if event == "preToolUse" else post
        hooks.setdefault(event, []).append({"command": cursor_command(argv)})
    _write_json(path, config)


def remove_cursor(path: Path) -> bool:
    if not path.exists():
        return False
    config = _read_settings(path)
    if not _strip_cursor(config):
        return False
    _write_json(path, config)
    return True


INSTALLERS = {
    "claude": install_claude,
    "codex": install_codex,
    "opencode": install_opencode,
    "grok-build": install_cursor,
    "cursor": install_cursor,
}
REMOVERS = {
    "claude": remove_claude,
    "codex": remove_codex,
    "opencode": remove_opencode,
    "grok-build": remove_cursor,
    "cursor": remove_cursor,
}


def detect_agents(home: Path) -> list[str]:
    found = []
    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR", home / ".claude"))
    config = Path(os.environ.get("XDG_CONFIG_HOME", home / ".config"))
    if claude.exists() or shutil.which("claude"):
        found.append("claude")
    if Path(os.environ.get("CODEX_HOME", home / ".codex")).exists() or shutil.which("codex"):
        found.append("codex")
    if (config / "opencode").exists() or shutil.which("opencode"):
        found.append("opencode")
    if (home / ".cursor").exists() or find_cursor_cli():
        found.append("grok-build")
    return found


def run(plan: Plan, agents: list[str], remove: bool = False) -> list[str]:
    lines: list[str] = []
    targets = {
        "claude": plan.claude_settings,
        "codex": plan.codex_hooks,
        "opencode": plan.opencode_plugin,
        "grok-build": plan.cursor_hooks,
        "cursor": plan.cursor_hooks,
    }
    if remove:
        for agent in agents:
            removed = REMOVERS[agent](targets[agent])
            label = "grok-build" if agent == "cursor" else agent
            lines.append(
                f"{label:<10} {'removed from' if removed else 'not found in'} {targets[agent]}"
            )
            if agent in ("cursor", "grok-build") and plan.sidebar:
                lines.append(remove_sidebar())
        return lines

    pre, post = hook_commands(plan)
    for agent in agents:
        INSTALLERS[agent](targets[agent], pre, post)
        label = "grok-build" if agent == "cursor" else agent
        lines.append(f"{label:<10} hook installed in {targets[agent]}")
        if agent == "claude":
            lines += install_claude_extras(targets[agent], plan)
        if agent == "codex":
            lines.append(
                "          Codex runs a new hook only after you trust it: open Codex, type"
            )
            lines.append(
                "          `/hooks` (in the app: Settings > Hooks) and trust the treering ones"
            )
        if agent in ("cursor", "grok-build") and plan.sidebar:
            lines.append(install_sidebar())
    lines.append(f"log       {plan.log_path}")
    if key_file_for(plan.log_path).exists():
        lines.append("seal      on")
    else:
        lines.append("seal      OFF. Turning it on is a job for a person, not for the agent:")
        lines.append("          open your own terminal, run `treering seal`, and type a passphrase")
    level = protect_state(plan.log_path)
    if level == "off":
        lines.append("protect   off: run `treering protect` yourself so the log cannot be deleted")
    elif level != "unsupported":
        lines.append(f"protect   on ({level} level)")
    mode = "log only (nothing is blocked)" if plan.observe else "enforcing"
    lines.append(f"policy    default pack, {mode}; see `treering rules`")
    lines.append(
        "Restart the agent to load the hook, then run `treering report` to see what it did."
    )
    return lines
