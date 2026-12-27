"""Default policy pack for the coding-agent hook.

Deterministic rules over one tool call: no model, no network, no file access.
Shell commands are matched as text, so these rules catch the obvious form of
each action, not every way to spell it. The ring log is what covers the rest.
"""

from __future__ import annotations

import os
import posixpath
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from itertools import takewhile
from typing import Any

SHELL_TOOLS = frozenset({"bash", "powershell", "monitor", "shell"})
READ_TOOLS = frozenset({"read", "grep", "glob", "list", "ls", "notebookread"})
WRITE_TOOLS = frozenset(
    {"write", "edit", "multiedit", "notebookedit", "patch", "apply_patch", "delete"}
)
PATH_KEYS = ("file_path", "filePath", "target_file", "notebook_path", "path")

HOME_SECRETS = (
    ".aws/credentials",
    ".codex/auth.json",
    ".config/gcloud",
    ".config/gh/hosts.yml",
    "AppData/Roaming/gcloud",
    "AppData/Roaming/GitHub CLI/hosts.yml",
    "_netrc",
    ".databrickscfg",
    ".docker/config.json",
    ".git-credentials",
    ".gnupg",
    ".kube/config",
    ".netrc",
    ".npmrc",
    ".pypirc",
)
ENV_TEMPLATE_SUFFIXES = (".example", ".sample", ".template", ".dist", ".defaults")
TMP_ROOTS = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders")

_TOKEN_SPLIT = re.compile(r"[\s=<>|;&()'\"`]+")
_RM_ROOT = re.compile(
    r"\brm\s+(?:-{1,2}[\w-]*\s+)*[\"']?(?:/|~|\$HOME|\$\{HOME\})[\"']?/?\*?[\"']?"
    r"(?=\s|$|[;&|])"
)
_ROOT_OR_HOME = re.compile(r"[\"']?(?:/|~|\$HOME|\$\{HOME\})[\"']?/?\*?[\"']?")
_RECURSIVE = re.compile(r"-[a-zA-Z]*[rR][a-zA-Z]*|--recursive")
_COMMAND_END = re.compile(r"[;&|\n]")
_DISK_WIPE = re.compile(
    r"\bmkfs(?:\.\w+)?\b"
    r"|\bdd\b[^|;&]*\bof=/dev/(?!null\b|zero\b|stdout\b|stderr\b)"
    r"|>\s*/dev/(?:sd|nvme|disk|hd)"
)
_PIPE_TO_SHELL = re.compile(
    r"\b(?:curl|wget)\b[^|;&]*\|\s*(?:sudo\s+)?(?:env\s+)?(?:ba|z|da|k|fi)?sh\b"
    r"|\b(?:ba|z)?sh\s+<\(\s*(?:curl|wget)\b"
)
_FORCE_PUSH = re.compile(
    r"\bgit\b[^|;&]*\bpush\b[^|;&]*"
    r"(?:\s--force(?![-\w])|\s-[a-zA-Z]*f[a-zA-Z]*\b|\s\+[\w./:@-]+)"
)
_SEAL_COMMAND = re.compile(r"\btreering\s+(?:seal|keygen|protect)\b")
_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
TEMP_VARIABLES = ("TMPDIR", "TEMP", "TMP")
HOME_VARIABLES = ("${HOME}", "$HOME", "$env:USERPROFILE", "%USERPROFILE%")
_PIPE_TO_IEX = re.compile(
    r"\b(?:iwr|irm|curl|wget|Invoke-WebRequest|Invoke-RestMethod)\b[^|;&]*"
    r"\|\s*(?:iex|Invoke-Expression)\b",
    re.IGNORECASE,
)
_RM_ROOT_WINDOWS = re.compile(
    r"\b(?:Remove-Item|ri|rm|del|erase|rd|rmdir)\b(?=[^|;&]*(?:-Recurse\b|-r\b|/s\b))[^|;&]*\s"
    r"[\"']?(?:[A-Za-z]:\\?|~|\$HOME|\$env:USERPROFILE|%USERPROFILE%)[\\/]?\*?[\"']?"
    r"(?=\s|$|[;&|])",
    re.IGNORECASE,
)
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_MAKES_VENV = re.compile(r"(?:\s-m\s+venv|\bvirtualenv|\buv\s+venv)\s+(?:-\S+\s+)*\S*\.env\b")
_READ_ONLY = re.compile(
    r"^\s*(?:(?:\S*/)?treering\s+(?:log|verify|anchor)|cat|head|tail|less|wc|grep|jq|ls|stat|file|du)\b"
    r"[^;&|<>`$]*$"
)
_REDIRECT = re.compile(r">>?\s*([^\s;&|<>()]+)|\btee\s+(?:-a\s+)?([^\s;&|<>()]+)")
_PATCH_PATH = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", re.M)
SSH_NOT_KEYS = frozenset({"config", "known_hosts", "known_hosts.old", "authorized_keys"})
_AGENT_CONFIG = re.compile(
    r"/\.claude/settings(?:\.local)?\.json$|/(?:\.config/opencode|\.opencode)/plugins?/"
    r"|/\.codex/(?:hooks\.json|config\.toml)$"
)


@dataclass(frozen=True)
class Call:
    kind: str  # shell | read | write | other
    command: str
    paths: tuple[str, ...]
    cwd: str | None
    home: str
    protected: tuple[str, ...]


@dataclass(frozen=True)
class Rule:
    id: str
    decision: str  # deny | ask
    why: str
    match: Callable[[Call], bool]


@dataclass(frozen=True)
class Verdict:
    decision: str
    rule: str
    reason: str


def _norm(raw: str, cwd: str | None, home: str) -> str:
    s = raw.strip()
    windows = bool(_DRIVE.match(home))
    if windows:
        s = s.replace("\\", "/")
    for var in HOME_VARIABLES:
        if s.startswith(var):
            s = home + s[len(var) :]
    if s == "~" or s.startswith("~/"):
        s = home + s[1:]
    if not _is_absolute(s) and cwd:
        s = posixpath.join(cwd, s)
    return _fold(posixpath.normpath(s), windows)


def _fold(path: str, windows: bool) -> str:
    """Windows paths ignore case, so they are compared in lower case."""
    return path.lower() if windows else path


def _is_absolute(path: str) -> bool:
    return posixpath.isabs(path) or bool(_DRIVE.match(path))


def _forward_slashes(path: str) -> str:
    return path.replace("\\", "/") if _DRIVE.match(path) else path


def _under(path: str, root: str) -> bool:
    root = root.rstrip("/") or "/"
    return path == root or path.startswith(root + "/")


def _is_dotenv(path: str) -> bool:
    name = posixpath.basename(path)
    if name == ".envrc":
        return True
    if name != ".env" and not name.startswith(".env."):
        return False
    return not name.endswith(ENV_TEMPLATE_SUFFIXES)


def _is_ssh_key(path: str, home: str) -> bool:
    ssh = posixpath.join(home, ".ssh")
    if path == ssh or not _under(path, ssh):
        return False
    name = posixpath.basename(path)
    return not name.endswith(".pub") and name not in SSH_NOT_KEYS


def _parents(paths: Iterable[str]) -> set[str]:
    return {posixpath.dirname(p) for p in paths}


def _shell_changes(call: Call, test: Callable[[str], bool]) -> bool:
    return (
        call.kind == "shell"
        and not _READ_ONLY.match(call.command)
        and any(test(p) for p in call.paths)
    )


def _is_home_secret(path: str, home: str) -> bool:
    windows = bool(_DRIVE.match(home))
    return any(_under(path, _fold(posixpath.join(home, rel), windows)) for rel in HOME_SECRETS)


def _rm_among_paths(command: str) -> bool:
    """A recursive rm that names / or home after other paths: `rm -rf build /`."""
    for part in _COMMAND_END.split(command):
        words = part.split()
        start = next((i for i, w in enumerate(words) if posixpath.basename(w) == "rm"), None)
        if start is None:
            continue
        args = list(takewhile(lambda w: not w.startswith("#"), words[start + 1 :]))
        if any(map(_RECURSIVE.fullmatch, args)) and any(map(_ROOT_OR_HOME.fullmatch, args)):
            return True
    return False


def _outside_workspace(call: Call) -> bool:
    if not call.cwd:
        return False
    if call.kind == "write":
        paths = call.paths
    elif call.kind == "shell":
        targets = [a or b for a, b in _REDIRECT.findall(call.command)]
        paths = tuple(
            _norm(t.strip("'\""), call.cwd, call.home) for t in targets if not t.startswith("/dev/")
        )
    else:
        return False
    allowed = (call.cwd, *TMP_ROOTS, posixpath.join(call.home, ".claude"))
    for variable in TEMP_VARIABLES:
        if os.environ.get(variable):
            root = posixpath.normpath(_forward_slashes(os.environ[variable]))
            allowed += (_fold(root, bool(_DRIVE.match(call.home))),)
    return any(_is_absolute(p) and not any(_under(p, root) for root in allowed) for p in paths)


def _any_path(call: Call, kinds: Iterable[str], test: Callable[[str], bool]) -> bool:
    return call.kind in kinds and any(test(p) for p in call.paths)


FILES = ("read", "write")
ALL = ("shell", "read", "write")

DEFAULT_RULES: tuple[Rule, ...] = (
    Rule(
        "rm-root",
        "deny",
        "recursive delete of / or the home directory",
        lambda c: (
            c.kind == "shell"
            and bool(
                _RM_ROOT.search(c.command)
                or _rm_among_paths(c.command)
                or _RM_ROOT_WINDOWS.search(c.command)
            )
        ),
    ),
    Rule(
        "disk-wipe",
        "deny",
        "writes to a raw disk device (dd, mkfs)",
        lambda c: c.kind == "shell" and bool(_DISK_WIPE.search(c.command)),
    ),
    Rule(
        "ssh-key",
        "deny",
        "reads or writes an SSH private key",
        lambda c: _any_path(c, FILES, lambda p: _is_ssh_key(p, c.home)),
    ),
    Rule(
        "treering-key",
        "deny",
        "touches the ring log's sealing key",
        lambda c: _any_path(c, ALL, lambda p: any(p == q + ".key" for q in c.protected)),
    ),
    Rule(
        "treering-log",
        "deny",
        "writes to the ring log directly",
        lambda c: _any_path(c, ("write",), lambda p: p in c.protected),
    ),
    Rule(
        "treering-seal",
        "deny",
        "sealing and protecting the log are a person's job: ask the user to run it themselves",
        lambda c: c.kind == "shell" and bool(_SEAL_COMMAND.search(_QUOTED.sub("''", c.command))),
    ),
    Rule(
        "treering-log-shell",
        "deny",
        "shell command may change, move or delete the ring log; read it with `treering log`",
        lambda c: _shell_changes(c, lambda p: p in c.protected or p in _parents(c.protected)),
    ),
    Rule(
        "ssh-dir",
        "ask",
        "reads or archives the whole ~/.ssh directory",
        lambda c: _any_path(c, ("read", "shell"), lambda p: p == posixpath.join(c.home, ".ssh")),
    ),
    Rule(
        "ssh-key-shell",
        "ask",
        "shell command names an SSH private key",
        lambda c: _any_path(c, ("shell",), lambda p: _is_ssh_key(p, c.home)),
    ),
    Rule(
        "credentials",
        "ask",
        "touches a credential store (cloud, registry, git, gpg)",
        lambda c: _any_path(c, ALL, lambda p: _is_home_secret(p, c.home)),
    ),
    Rule(
        "dotenv",
        "ask",
        "touches a .env file",
        lambda c: (
            _any_path(c, ALL, _is_dotenv)
            and not (c.kind == "shell" and bool(_MAKES_VENV.search(c.command)))
        ),
    ),
    Rule(
        "pipe-to-shell",
        "ask",
        "pipes a download straight into a shell",
        lambda c: (
            c.kind == "shell"
            and bool(_PIPE_TO_SHELL.search(c.command) or _PIPE_TO_IEX.search(c.command))
        ),
    ),
    Rule(
        "force-push",
        "ask",
        "git push --force",
        lambda c: c.kind == "shell" and bool(_FORCE_PUSH.search(_QUOTED.sub("''", c.command))),
    ),
    Rule(
        "agent-config",
        "ask",
        "edits the agent's own hook or plugin configuration",
        lambda c: (
            _any_path(c, ("write",), lambda p: bool(_AGENT_CONFIG.search(p)))
            or _shell_changes(c, lambda p: bool(_AGENT_CONFIG.search(p)))
        ),
    ),
    Rule(
        "outside-workspace",
        "ask",
        "writes a file outside the working directory",
        _outside_workspace,
    ),
)

RULE_IDS = tuple(r.id for r in DEFAULT_RULES)


def patch_paths(tool_input: Any) -> list[str]:
    """The files an apply_patch call names: opencode sends the patch as `patchText`, Codex as
    `command`."""
    fields = tool_input if isinstance(tool_input, dict) else {}
    text = str(fields.get("patchText") or fields.get("command") or "")
    return list(dict.fromkeys(p.strip() for p in _PATCH_PATH.findall(text)))


def select_rules(disabled: Iterable[str] = ()) -> tuple[Rule, ...]:
    off = set(disabled)
    unknown = off - set(RULE_IDS)
    if unknown:
        raise ValueError(f"unknown rule: {', '.join(sorted(unknown))}")
    return tuple(r for r in DEFAULT_RULES if r.id not in off)


def classify(
    tool: str,
    tool_input: Any,
    cwd: str | None,
    home: str | None = None,
    protected: Iterable[str] = (),
) -> Call:
    home = posixpath.normpath(_forward_slashes(home or os.path.expanduser("~")))
    windows = bool(_DRIVE.match(home))
    home = _fold(home, windows)
    cwd = _fold(posixpath.normpath(_forward_slashes(cwd)), windows) if cwd else None
    fields = tool_input if isinstance(tool_input, dict) else {}
    name = tool.lower()
    command, raw_paths = "", []
    if name in SHELL_TOOLS:
        kind = "shell"
        command = str(fields.get("command", ""))
        raw_paths = [t for t in _TOKEN_SPLIT.split(command) if t]
    else:
        kind = "read" if name in READ_TOOLS else "write" if name in WRITE_TOOLS else "other"
        raw_paths = [str(fields[k]) for k in PATH_KEYS if fields.get(k)]
        raw_paths += patch_paths(tool_input)
    return Call(
        kind,
        command,
        tuple(_norm(p, cwd, home) for p in raw_paths),
        cwd,
        home,
        tuple(_norm(str(p), cwd, home) for p in protected),
    )


def evaluate(
    tool: str,
    tool_input: Any,
    *,
    cwd: str | None,
    home: str | None = None,
    protected: Iterable[str] = (),
    rules: Iterable[Rule] = DEFAULT_RULES,
) -> Verdict | None:
    call = classify(tool, tool_input, cwd, home, protected)
    hits = [r for r in rules if r.match(call)]
    if not hits:
        return None
    rule = next((r for r in hits if r.decision == "deny"), hits[0])
    return Verdict(rule.decision, rule.id, f"treering: {rule.id}: {rule.why}")
