"""Snapshot, version, and aggregate active agent harness, rules, skills, and MCP servers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tomllib
from collections import defaultdict
from pathlib import Path
from typing import Any

from treering.ringlog import Ring

MAX_CONTEXT_ITEMS = 32
HARNESS_PROJECT_FILES = (
    "CLAUDE.md",
    ".claude/CLAUDE.md",
    "AGENTS.md",
    ".cursorrules",
    ".github/copilot-instructions.md",
)
HARNESS_USER_FILES = (".claude/CLAUDE.md",)
RULE_GLOBS = (
    ".cursor/rules/*.mdc",
    ".cursor/rules/*.md",
    ".claude/rules/*.md",
)
SKILL_GLOBS = (
    ".cursor/skills/*/SKILL.md",
    ".claude/skills/*/SKILL.md",
    ".agents/skills/*/SKILL.md",
    "skills/*/SKILL.md",
)
MCP_PROJECT_FILES = (".mcp.json", ".cursor/mcp.json")
MCP_USER_FILES = {
    "grok-build": (".cursor/mcp.json",),
    "cursor": (".cursor/mcp.json",),
    "claude-code": (".claude.json",),
    "opencode": (".config/opencode/opencode.json",),
}
CODEX_SKILL_GLOB = "skills/*/SKILL.md"
HARNESS_BASENAMES = frozenset({"CLAUDE.md", "AGENTS.md", ".cursorrules", "copilot-instructions.md"})
RULE_SUFFIXES = (".mdc",)
RULE_BASENAMES = frozenset({"RULE.md"})
READ_TOOLS = frozenset({"Read", "read", "View", "view"})
SKILL_TOOLS = frozenset({"Skill", "skill"})
MCP_RE = re.compile(r"^mcp__([^_][^_]*?)__")
ALWAYS_APPLY_RE = re.compile(r"^\s*alwaysApply\s*:\s*true\b", re.IGNORECASE | re.MULTILINE)
PROMPT_SKILL_RE = re.compile(r"(?:^|[\s(])[/\$]([A-Za-z0-9][A-Za-z0-9._-]{1,63})(?=$|[\s),.:;!?])")


def _file_sha(path: Path) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    return hashlib.sha256(data).hexdigest()[:8]


def _text_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def _is_always_rule(path: Path) -> bool:
    if "/.claude/rules/" in path.as_posix():
        return True
    try:
        with path.open("rb") as f:
            head = f.read(1024).decode("utf-8", errors="ignore")
    except OSError:
        return False
    if not head.startswith("---"):
        return False
    end = head.find("\n---", 3)
    if end == -1:
        return False
    return bool(ALWAYS_APPLY_RE.search(head[3:end]))


def _is_item_always(item: dict[str, Any]) -> bool:
    if isinstance(item.get("always"), bool):
        return item["always"]
    kind = str(item.get("kind") or "")
    if kind == "harness":
        return True
    if kind == "rule":
        raw_path = str(item.get("path") or "")
        if "/.claude/rules/" in raw_path:
            return True
        if raw_path:
            p = Path(raw_path)
            if p.is_file():
                return _is_always_rule(p)
    return False


def _mcp_servers(path: Path) -> list[str]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, dict):
        return []
    servers = raw.get("mcpServers") or raw.get("mcp") or {}
    if not isinstance(servers, dict):
        return []
    return sorted(str(k) for k in servers if k)


def _add_file_item(
    items: list[dict[str, Any]],
    seen: set[str],
    *,
    kind: str,
    name: str,
    path: Path,
    scope: str,
    always: bool = False,
) -> None:
    if len(items) >= MAX_CONTEXT_ITEMS or not path.is_file():
        return
    try:
        resolved = str(path.resolve())
    except OSError:
        resolved = str(path)
    key = f"{kind}:{resolved}"
    if key in seen:
        return
    sha = _file_sha(path)
    if not sha:
        return
    seen.add(key)
    entry: dict[str, Any] = {
        "kind": kind,
        "name": name,
        "path": resolved,
        "sha": sha,
        "scope": scope,
    }
    if always:
        entry["always"] = True
    items.append(entry)


def _codex_mcp_item(path: Path, scope: str) -> dict[str, Any] | None:
    try:
        config = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    servers = config.get("mcp_servers")
    if not isinstance(servers, dict) or not servers:
        return None
    names = sorted(map(str, servers))
    return {
        "kind": "mcp",
        "name": f"mcp ({len(names)})",
        "path": str(path.resolve()),
        "sha": _text_sha(",".join(names)),
        "scope": scope,
        "servers": names[:12],
    }


def _add_codex_items(
    items: list[dict[str, Any]], seen: set[str], root: Path | None, home: Path, use_env: bool
) -> None:
    """What only Codex loads: its own AGENTS.md, skills and the MCP servers in config.toml."""
    moved = os.environ.get("CODEX_HOME") if use_env else None
    base = Path(moved) if moved else home / ".codex"
    _add_file_item(
        items, seen, kind="harness", name="~/.codex/AGENTS.md", path=base / "AGENTS.md",
        scope="user", always=True,
    )  # fmt: skip
    for path in sorted(base.glob(CODEX_SKILL_GLOB)):
        _add_file_item(items, seen, kind="skill", name=path.parent.name, path=path, scope="user")
    configs = [(base / "config.toml", "user")]
    if root and root != home:
        configs.insert(0, (root / ".codex" / "config.toml", "project"))
    items.extend(item for path, scope in configs if (item := _codex_mcp_item(path, scope)))


def snapshot_context(
    cwd: str | None,
    home: str | None = None,
    agent: str = "claude-code",
    observe: bool = True,
    rules_count: int = 0,
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    root = Path(cwd).expanduser() if cwd else None
    home_dir = Path(home).expanduser() if home else Path.home()

    if root and root.is_dir():
        for rel in HARNESS_PROJECT_FILES:
            p = root / rel
            _add_file_item(
                items, seen, kind="harness", name=rel, path=p, scope="project", always=True
            )
        for pat in RULE_GLOBS:
            for p in sorted(root.glob(pat)):
                _add_file_item(
                    items,
                    seen,
                    kind="rule",
                    name=p.stem,
                    path=p,
                    scope="project",
                    always=_is_always_rule(p),
                )
        for pat in SKILL_GLOBS:
            for p in sorted(root.glob(pat)):
                _add_file_item(
                    items, seen, kind="skill", name=p.parent.name, path=p, scope="project"
                )
        for rel in MCP_PROJECT_FILES:
            p = root / rel
            servers = _mcp_servers(p)
            if servers:
                resolved = str(p.resolve())
                sha = _text_sha(",".join(servers))
                items.append(
                    {
                        "kind": "mcp",
                        "name": f"mcp ({len(servers)})",
                        "path": resolved,
                        "sha": sha,
                        "scope": "project",
                        "servers": servers[:12],
                    }
                )

    if home_dir.is_dir():
        for rel in HARNESS_USER_FILES:
            p = home_dir / rel
            _add_file_item(
                items, seen, kind="harness", name=f"~/{rel}", path=p, scope="user", always=True
            )
        for pat in RULE_GLOBS:
            for p in sorted(home_dir.glob(pat)):
                _add_file_item(
                    items,
                    seen,
                    kind="rule",
                    name=p.stem,
                    path=p,
                    scope="user",
                    always=_is_always_rule(p),
                )
        for pat in SKILL_GLOBS:
            for p in sorted(home_dir.glob(pat)):
                _add_file_item(items, seen, kind="skill", name=p.parent.name, path=p, scope="user")
        for rel in MCP_USER_FILES.get(agent, ()):
            p = home_dir / rel
            servers = _mcp_servers(p)
            if servers:
                resolved = str(p.resolve())
                sha = _text_sha(",".join(servers))
                items.append(
                    {
                        "kind": "mcp",
                        "name": f"mcp ({len(servers)})",
                        "path": resolved,
                        "sha": sha,
                        "scope": "user",
                        "servers": servers[:12],
                    }
                )

    if agent == "codex":
        _add_codex_items(items, seen, root, home_dir, home is None)

    canonical = json.dumps(items, sort_keys=True, separators=(",", ":"))
    return {
        "bundle_sha": _text_sha(canonical),
        "mode": "observe" if observe else "enforce",
        "rules": rules_count,
        "items": items,
    }


def detect_items_from_prompt(
    prompt: str,
    snapshot_items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not prompt or not snapshot_items:
        return []
    skills_by_name = {
        str(i["name"]).lower(): i
        for i in snapshot_items
        if isinstance(i, dict) and i.get("kind") == "skill" and i.get("name")
    }
    if not skills_by_name:
        return []
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for token in PROMPT_SKILL_RE.findall(prompt):
        key = token.lower()
        item = skills_by_name.get(key)
        if item and key not in seen:
            seen.add(key)
            found.append(
                {
                    "kind": "skill",
                    "name": str(item["name"]),
                    "path": str(item.get("path") or ""),
                    "sha": str(item.get("sha") or ""),
                    "scope": str(item.get("scope") or ""),
                }
            )
    return found


def _resolve_path(raw: str, cwd: str | None) -> Path:
    p = Path(raw).expanduser()
    if not p.is_absolute() and cwd:
        p = Path(cwd).expanduser() / p
    return p


def detect_item_from_call(
    tool: str,
    tool_input: Any,
    cwd: str | None = None,
) -> dict[str, Any] | None:
    mcp_match = MCP_RE.match(tool)
    if mcp_match:
        server = mcp_match.group(1)
        return {"kind": "mcp", "name": server, "path": "", "sha": "", "scope": "call"}

    if tool in SKILL_TOOLS and isinstance(tool_input, dict):
        name = str(tool_input.get("skill") or tool_input.get("name") or "").strip()
        if name:
            return {"kind": "skill", "name": name, "path": "", "sha": "", "scope": "call"}
        return None

    if tool not in READ_TOOLS or not isinstance(tool_input, dict):
        return None

    raw = ""
    for key in ("file_path", "filePath", "target_file", "path"):
        if tool_input.get(key):
            raw = str(tool_input[key])
            break
    if not raw:
        return None

    p = _resolve_path(raw, cwd)
    name = p.name
    kind = ""
    label = ""
    if name == "SKILL.md":
        kind = "skill"
        label = p.parent.name or "skill"
    elif name in RULE_BASENAMES or name.endswith(RULE_SUFFIXES):
        kind = "rule"
        label = p.parent.name if name in RULE_BASENAMES else p.stem
    elif name in HARNESS_BASENAMES:
        kind = "harness"
        label = name
    elif "/.claude/rules/" in p.as_posix() or "/.cursor/rules/" in p.as_posix():
        kind = "rule"
        label = p.stem
    else:
        return None

    try:
        resolved = str(p.resolve()) if p.exists() else str(p)
    except OSError:
        resolved = str(p)
    sha = _file_sha(p) if p.is_file() else ""
    cwd_resolved = ""
    if cwd:
        try:
            cwd_resolved = str(Path(cwd).expanduser().resolve())
        except OSError:
            cwd_resolved = str(Path(cwd).expanduser())
    scope = "project" if cwd_resolved and resolved.startswith(cwd_resolved) else "user"
    return {"kind": kind, "name": label, "path": resolved, "sha": sha, "scope": scope}


def _ring_context_items(ring: Ring) -> list[dict[str, Any]]:
    ctx = ring.payload.get("context")
    if isinstance(ctx, dict) and isinstance(ctx.get("items"), list):
        return [i for i in ctx["items"] if isinstance(i, dict) and i.get("kind") and i.get("name")]
    return []


def _ring_ref_item(ring: Ring) -> dict[str, Any] | None:
    ref = ring.payload.get("harness_ref")
    if isinstance(ref, dict) and ref.get("kind") and ref.get("name"):
        return ref
    if not ring.action.startswith("tool:"):
        return None
    tool = ring.action.removeprefix("tool:")
    summary = str(ring.payload.get("summary") or "")
    if not summary and not MCP_RE.match(tool):
        return None
    fake_input = {"file_path": summary} if tool in READ_TOOLS else {"skill": summary}
    return detect_item_from_call(tool, fake_input, ring.payload.get("cwd"))


def _ring_prompt_refs(
    ring: Ring,
    known: dict[tuple[str, str], dict[str, Any]],
) -> list[dict[str, Any]]:
    refs = ring.payload.get("prompt_refs")
    if isinstance(refs, list):
        return [r for r in refs if isinstance(r, dict) and r.get("kind") and r.get("name")]
    if ring.action == "prompt" and ring.payload.get("summary") and known:
        return detect_items_from_prompt(str(ring.payload["summary"]), list(known.values()))
    return []


def build_version_registry(rings: list[Ring]) -> dict[tuple[str, str, str], str]:
    order: dict[tuple[str, str], list[str]] = defaultdict(list)
    for ring in rings:
        for item in _ring_context_items(ring):
            sha = str(item.get("sha") or "")
            if not sha:
                continue
            key = (str(item["kind"]), str(item["name"]))
            if sha not in order[key]:
                order[key].append(sha)
        for pref in ring.payload.get("prompt_refs") or ():
            if isinstance(pref, dict) and pref.get("sha"):
                key = (str(pref["kind"]), str(pref["name"]))
                sha = str(pref["sha"])
                if sha not in order[key]:
                    order[key].append(sha)
        ref = _ring_ref_item(ring)
        if ref and ref.get("sha"):
            key = (str(ref["kind"]), str(ref["name"]))
            sha = str(ref["sha"])
            if sha not in order[key]:
                order[key].append(sha)
    registry: dict[tuple[str, str, str], str] = {}
    for (kind, name), shas in order.items():
        for idx, sha in enumerate(shas, 1):
            registry[(kind, name, sha)] = f"v{idx}"
    return registry


def session_context(
    session_rings: list[Ring],
    registry: dict[tuple[str, str, str], str],
) -> dict[str, Any]:
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    mode = ""
    bundle_sha = ""
    rules_count = 0

    for ring in session_rings:
        ctx = ring.payload.get("context")
        if isinstance(ctx, dict):
            mode = str(ctx.get("mode") or mode)
            bundle_sha = str(ctx.get("bundle_sha") or bundle_sha)
            if isinstance(ctx.get("rules"), int):
                rules_count = ctx["rules"]
            for raw in _ring_context_items(ring):
                kind = str(raw["kind"])
                name = str(raw["name"])
                sha = str(raw.get("sha") or "")
                version = registry.get((kind, name, sha), "v1" if sha else "")
                key = (kind, name)
                prev = by_key.get(key)
                is_always = _is_item_always(raw) or bool((prev or {}).get("always"))
                entry = {
                    "kind": kind,
                    "name": name,
                    "path": str(raw.get("path") or (prev or {}).get("path") or ""),
                    "sha": sha or (prev or {}).get("sha", ""),
                    "version": version or (prev or {}).get("version", ""),
                    "scope": str(raw.get("scope") or (prev or {}).get("scope") or ""),
                    "always": is_always,
                    "attribution": "always" if is_always else "invoked",
                    "used": bool((prev or {}).get("used")),
                }
                if raw.get("servers"):
                    entry["servers"] = list(raw["servers"])
                by_key[key] = entry

        for pref in _ring_prompt_refs(ring, by_key):
            kind = str(pref["kind"])
            name = str(pref["name"])
            sha = str(pref.get("sha") or "")
            key = (kind, name)
            prev = by_key.get(key)
            final_sha = sha or (prev or {}).get("sha", "")
            version = registry.get((kind, name, final_sha), (prev or {}).get("version", ""))
            if not version and final_sha:
                version = "v1"
            by_key[key] = {
                "kind": kind,
                "name": name,
                "path": str(pref.get("path") or (prev or {}).get("path") or ""),
                "sha": final_sha,
                "version": version,
                "scope": str(pref.get("scope") or (prev or {}).get("scope") or ""),
                "always": False,
                "attribution": "invoked",
                "used": True,
            }

        ref = _ring_ref_item(ring)
        if ref:
            kind = str(ref["kind"])
            name = str(ref["name"])
            sha = str(ref.get("sha") or "")
            key = (kind, name)
            prev = by_key.get(key)
            final_sha = sha or (prev or {}).get("sha", "")
            version = registry.get((kind, name, final_sha), (prev or {}).get("version", ""))
            if not version and final_sha:
                version = "v1"
            is_always = _is_item_always(ref) or bool((prev or {}).get("always"))
            by_key[key] = {
                "kind": kind,
                "name": name,
                "path": str(ref.get("path") or (prev or {}).get("path") or ""),
                "sha": final_sha,
                "version": version,
                "scope": str(ref.get("scope") or (prev or {}).get("scope") or ""),
                "always": is_always,
                "attribution": "always" if is_always else "invoked",
                "used": True,
            }

    kind_rank = {"harness": 0, "rule": 1, "skill": 2, "mcp": 3}
    visible = [
        item
        for item in by_key.values()
        if item.get("used") or (item.get("always") and item["kind"] != "mcp")
    ]
    items = sorted(
        visible,
        key=lambda i: (kind_rank.get(i["kind"], 9), not i["used"], i["name"]),
    )
    return {
        "mode": mode,
        "bundle_sha": bundle_sha,
        "rules": rules_count,
        "items": items,
    }


def request_contexts(
    session_rings: list[Ring],
    registry: dict[tuple[str, str, str], str],
) -> list[dict[str, Any]]:
    groups: list[list[Ring]] = []
    for ring in session_rings:
        if ring.action == "prompt":
            groups.append([ring])
            continue
        if not groups:
            groups.append([])
        groups[-1].append(ring)

    active: dict[tuple[str, str], dict[str, Any]] = {}
    carried_sha: dict[tuple[str, str], str] = {}
    had_snapshot = False
    out: list[dict[str, Any]] = []

    for group in groups:
        before = {k: dict(v) for k, v in active.items()}
        saw_snapshot_here = False
        changes: list[dict[str, Any]] = []
        invoked_here: set[tuple[str, str]] = set()
        mcp_here: dict[tuple[str, str], dict[str, Any]] = {}

        for ring in group:
            ctx = ring.payload.get("context")
            if isinstance(ctx, dict):
                saw_snapshot_here = True
                for raw in _ring_context_items(ring):
                    kind = str(raw["kind"])
                    name = str(raw["name"])
                    sha = str(raw.get("sha") or "")
                    version = registry.get((kind, name, sha), "v1" if sha else "")
                    key = (kind, name)
                    prev = active.get(key)
                    is_always = _is_item_always(raw) or bool((prev or {}).get("always"))
                    entry = {
                        "kind": kind,
                        "name": name,
                        "path": str(raw.get("path") or (prev or {}).get("path") or ""),
                        "sha": sha or (prev or {}).get("sha", ""),
                        "version": version or (prev or {}).get("version", ""),
                        "scope": str(raw.get("scope") or (prev or {}).get("scope") or ""),
                        "always": is_always,
                    }
                    if raw.get("servers"):
                        entry["servers"] = list(raw["servers"])
                    active[key] = entry

            for pref in _ring_prompt_refs(ring, active):
                kind = str(pref["kind"])
                name = str(pref["name"])
                sha = str(pref.get("sha") or "")
                key = (kind, name)
                prev = active.get(key)
                final_sha = sha or (prev or {}).get("sha", "")
                version = registry.get((kind, name, final_sha), (prev or {}).get("version", ""))
                if not version and final_sha:
                    version = "v1"
                active[key] = {
                    "kind": kind,
                    "name": name,
                    "path": str(pref.get("path") or (prev or {}).get("path") or ""),
                    "sha": final_sha,
                    "version": version,
                    "scope": str(pref.get("scope") or (prev or {}).get("scope") or ""),
                    "always": False,
                }
                invoked_here.add(key)
                carried_sha[key] = final_sha or "*"

            ref = _ring_ref_item(ring)
            if ref:
                kind = str(ref["kind"])
                name = str(ref["name"])
                sha = str(ref.get("sha") or "")
                key = (kind, name)
                if kind == "mcp":
                    mcp_here[key] = {
                        "kind": "mcp",
                        "name": name,
                        "path": str(ref.get("path") or ""),
                        "sha": sha,
                        "version": registry.get((kind, name, sha), "v1" if sha else ""),
                        "scope": str(ref.get("scope") or "call"),
                        "always": False,
                    }
                    continue
                prev = active.get(key)
                final_sha = sha or (prev or {}).get("sha", "")
                version = registry.get((kind, name, final_sha), (prev or {}).get("version", ""))
                if not version and final_sha:
                    version = "v1"
                is_always = _is_item_always(ref) or bool((prev or {}).get("always"))
                active[key] = {
                    "kind": kind,
                    "name": name,
                    "path": str(ref.get("path") or (prev or {}).get("path") or ""),
                    "sha": final_sha,
                    "version": version,
                    "scope": str(ref.get("scope") or (prev or {}).get("scope") or ""),
                    "always": is_always,
                }
                invoked_here.add(key)
                if not is_always:
                    carried_sha[key] = final_sha or "*"

        if had_snapshot or before:
            for key, cur in active.items():
                prev = before.get(key)
                cur_sha = cur.get("sha") or ""
                if prev and prev.get("sha") and cur_sha and prev["sha"] != cur_sha:
                    old_v = prev.get("version") or "v1"
                    new_v = cur.get("version") or "v2"
                    changes.append(
                        {
                            "kind": cur["kind"],
                            "name": cur["name"],
                            "path": cur.get("path", ""),
                            "from_version": old_v,
                            "to_version": new_v,
                            "from_sha": prev["sha"],
                            "to_sha": cur_sha,
                            "change": "updated",
                            "label": f"{cur['name']} {old_v}→{new_v}",
                        }
                    )
                elif not prev and saw_snapshot_here and had_snapshot and cur_sha:
                    new_v = cur.get("version") or "v1"
                    changes.append(
                        {
                            "kind": cur["kind"],
                            "name": cur["name"],
                            "path": cur.get("path", ""),
                            "from_version": "",
                            "to_version": new_v,
                            "from_sha": "",
                            "to_sha": cur_sha,
                            "change": "added",
                            "label": f"{cur['name']} +{new_v}",
                        }
                    )

        if saw_snapshot_here:
            had_snapshot = True

        req_items: list[dict[str, Any]] = []
        for key, item in active.items():
            is_always = _is_item_always(item)
            if item["kind"] == "mcp":
                req_items.append(
                    {
                        **item,
                        "always": False,
                        "attribution": "invoked",
                        "attributed": False,
                        "used": False,
                    }
                )
            elif is_always:
                req_items.append(
                    {
                        **item,
                        "always": True,
                        "attribution": "always",
                        "attributed": True,
                        "used": key in invoked_here,
                    }
                )
            else:
                cur_sha = item.get("sha") or ""
                was_invoked = key in invoked_here
                prev_used_sha = carried_sha.get(key)
                carried = prev_used_sha is not None and (
                    prev_used_sha == "*" or not cur_sha or prev_used_sha == cur_sha
                )
                attributed = was_invoked or carried
                req_items.append(
                    {
                        **item,
                        "always": False,
                        "attribution": "invoked",
                        "attributed": attributed,
                        "used": attributed,
                    }
                )
        for mitem in mcp_here.values():
            req_items.append(
                {
                    **mitem,
                    "always": False,
                    "attribution": "invoked",
                    "attributed": True,
                    "used": True,
                }
            )

        kind_rank = {"harness": 0, "rule": 1, "skill": 2, "mcp": 3}
        changes.sort(key=lambda c: (kind_rank.get(c["kind"], 9), c["name"]))
        out.append({"items": req_items, "changes": changes})
    return out


def _money_text(usd: float, exact: bool = True) -> str:
    if usd <= 0:
        return ""
    prefix = "" if exact else "~"
    if usd < 0.01:
        return f"<{prefix}$0.01"
    return f"{prefix}${usd:.2f}"


def version_stats(sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    meta: dict[tuple[str, str], dict[str, Any]] = {}
    seen_sessions: dict[tuple[str, str, str], set[str]] = defaultdict(set)

    for session in sessions:
        run_id = str(session.get("run") or "")
        session_items = (session.get("context") or {}).get("items") or []
        reqs = session.get("requests") or []
        has_req_ctx = any(r.get("context_items") for r in reqs)

        if has_req_ctx:
            entries_to_score = [
                (
                    r.get("context_items") or session_items,
                    1,
                    int(r.get("calls") or 0),
                    1 if r.get("friction") else 0,
                    float((r.get("cost") or {}).get("usd") or 0.0),
                    bool((r.get("cost") or {}).get("exact", True)),
                    str(r.get("start") or session.get("start") or ""),
                    str(r.get("end") or session.get("end") or ""),
                )
                for r in reqs
            ]
        elif session_items:
            cost_obj = session.get("cost") or {}
            entries_to_score = [
                (
                    session_items,
                    len(reqs),
                    sum(int(r.get("calls") or 0) for r in reqs),
                    sum(1 for r in reqs if r.get("friction")),
                    float(cost_obj.get("usd") or 0.0),
                    bool(cost_obj.get("exact", True)),
                    str(session.get("start") or ""),
                    str(session.get("end") or ""),
                )
            ]
        else:
            continue

        for items, req_n, calls, fric_n, usd, exact, start, end in entries_to_score:
            for item in items:
                kind = str(item.get("kind") or "")
                name = str(item.get("name") or "")
                if not kind or not name:
                    continue
                is_always = _is_item_always(item)
                is_attributed = (
                    bool(item["attributed"])
                    if "attributed" in item
                    else (is_always or bool(item.get("used")))
                )
                if not is_attributed:
                    continue
                attribution = str(item.get("attribution") or ("always" if is_always else "invoked"))
                sha = str(item.get("sha") or "")
                version = str(item.get("version") or ("v1" if sha else "unversioned"))
                vkey = f"{version}:{sha}"
                mkey = (kind, name)
                if mkey not in meta or (item.get("path") and not meta[mkey]["path"]):
                    meta[mkey] = {
                        "kind": kind,
                        "name": name,
                        "path": str(item.get("path") or ""),
                        "scope": str(item.get("scope") or ""),
                        "attribution": attribution,
                    }
                elif meta[mkey].get("attribution") != "always" and attribution == "always":
                    meta[mkey]["attribution"] = "always"
                row = buckets[mkey].setdefault(
                    vkey,
                    {
                        "version": version,
                        "sha": sha,
                        "sessions": 0,
                        "requests": 0,
                        "calls": 0,
                        "friction_reqs": 0,
                        "cost_usd": 0.0,
                        "exact": exact,
                        "first_seen": start,
                        "last_seen": end,
                        "used_sessions": 0,
                    },
                )
                skey = (kind, name, vkey)
                if run_id not in seen_sessions[skey]:
                    seen_sessions[skey].add(run_id)
                    row["sessions"] += 1
                    if item.get("used"):
                        row["used_sessions"] += 1
                row["requests"] += req_n
                row["calls"] += calls
                row["friction_reqs"] += fric_n
                row["cost_usd"] += usd
                row["exact"] = row["exact"] and exact
                if start and (not row["first_seen"] or start < row["first_seen"]):
                    row["first_seen"] = start
                if end and (not row["last_seen"] or end > row["last_seen"]):
                    row["last_seen"] = end

    def _ver_num(v: str) -> int:
        return int(v[1:]) if v.startswith("v") and v[1:].isdigit() else 0

    kind_rank = {"harness": 0, "rule": 1, "skill": 2, "mcp": 3}
    out: list[dict[str, Any]] = []
    for mkey, versions_map in buckets.items():
        rows = sorted(
            versions_map.values(),
            key=lambda r: (_ver_num(r["version"]), r["last_seen"]),
        )
        prev_avg: float | None = None
        enriched_rows: list[dict[str, Any]] = []
        for row in rows:
            reqs_n = row["requests"] or 1
            avg_cost = row["cost_usd"] / reqs_n if row["cost_usd"] > 0 else 0.0
            avg_calls = round(row["calls"] / reqs_n, 1) if row["calls"] else 0.0
            fric_rate = round(row["friction_reqs"] * 100 / reqs_n) if row["requests"] else 0
            delta_pct: int | None = None
            if prev_avg and prev_avg > 0 and avg_cost > 0:
                delta_pct = round((avg_cost - prev_avg) * 100 / prev_avg)
            if avg_cost > 0:
                prev_avg = avg_cost
            enriched_rows.append(
                {
                    **row,
                    "cost_usd": round(row["cost_usd"], 4),
                    "cost_text": _money_text(row["cost_usd"], row["exact"]),
                    "avg_cost_usd": round(avg_cost, 4),
                    "avg_cost_text": _money_text(avg_cost, row["exact"]),
                    "avg_calls": avg_calls,
                    "friction_rate": fric_rate,
                    "cost_delta_pct": delta_pct,
                }
            )
        enriched_rows.reverse()
        info = meta[mkey]
        out.append({**info, "versions": enriched_rows})

    out.sort(
        key=lambda e: (
            len(e["versions"]) <= 1,
            kind_rank.get(e["kind"], 9),
            -sum(v["used_sessions"] for v in e["versions"]),
            e["name"],
        )
    )
    return out


def osc8_link(label: str, path: str, color: bool) -> str:
    if not color or not path:
        return label
    p = Path(path)
    uri = p.as_uri() if p.is_absolute() else path
    return f"\033]8;;{uri}\033\\{label}\033]8;;\033\\"


def format_context_line(ctx: dict[str, Any] | None, color: bool = False) -> str:
    if not ctx:
        return ""
    items = ctx.get("items") or []
    if not items:
        return ""
    icons = {"harness": "⚙", "rule": "§", "skill": "★", "mcp": "◈"}
    parts: list[str] = []
    for item in items[:8]:
        icon = icons.get(item.get("kind", ""), "·")
        ver = f" {item['version']}" if item.get("version") else ""
        label = f"{icon} {item['name']}{ver}"
        parts.append(osc8_link(label, str(item.get("path") or ""), color))
    more = len(items) - 8
    if more > 0:
        parts.append(f"+{more}")
    return " · ".join(parts)
