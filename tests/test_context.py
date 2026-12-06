"""Tests for harness, rule, skill, and MCP context snapshotting and automatic versioning."""

from __future__ import annotations

import json

from treering import cli
from treering.context import build_version_registry, snapshot_context, version_stats
from treering.hook import run_hook
from treering.insights import insights_data, render_insights
from treering.ringlog import RingLog
from treering.tui import UiState, build_screen


def test_snapshot_context_collects_harness_rules_skills_and_mcp_without_secrets(tmp_path):
    project = tmp_path / "proj"
    home = tmp_path / "home"
    (project / ".cursor" / "rules").mkdir(parents=True)
    (project / ".cursor" / "skills" / "deploy-check").mkdir(parents=True)
    (home / ".cursor" / "skills" / "jira-helper").mkdir(parents=True)

    (project / "CLAUDE.md").write_text("# v1 instructions\n")
    (project / ".cursor" / "rules" / "style.mdc").write_text("use ruff\n")
    (project / ".cursor" / "skills" / "deploy-check" / "SKILL.md").write_text("check rollout\n")
    (home / ".cursor" / "skills" / "jira-helper" / "SKILL.md").write_text("create ticket\n")
    (project / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"github": {"env": {"TOKEN": "super-secret-value"}}}})
    )

    snap = snapshot_context(str(project), home=str(home), agent="cursor", observe=True)
    raw = json.dumps(snap)
    assert "super-secret-value" not in raw

    by_key = {(i["kind"], i["name"]): i for i in snap["items"]}
    assert ("harness", "CLAUDE.md") in by_key
    assert ("rule", "style") in by_key
    assert ("skill", "deploy-check") in by_key
    assert ("skill", "jira-helper") in by_key
    assert ("mcp", "mcp (1)") in by_key
    assert by_key[("mcp", "mcp (1)")]["servers"] == ["github"]
    assert all(len(i["sha"]) == 8 for i in snap["items"])


def test_hook_versions_skill_edits_and_compares_spend(tmp_path, capsys):
    project = tmp_path / "proj"
    home = tmp_path / "home"
    skill_dir = project / ".cursor" / "skills" / "review-pr"
    skill_dir.mkdir(parents=True)
    home.mkdir(parents=True)
    claude_md = project / "CLAUDE.md"
    skill_md = skill_dir / "SKILL.md"
    log = tmp_path / "rings.jsonl"

    claude_md.write_text("harness v1\n")
    skill_md.write_text("skill v1\n")

    def prompt(sid: str, text: str) -> None:
        run_hook(
            {
                "agent": "cursor",
                "session_id": sid,
                "cwd": str(project),
                "hook_event_name": "UserPromptSubmit",
                "prompt": text,
            },
            log,
            home=str(home),
        )

    def call(sid: str, uid: str, tool: str, tool_input: dict, size: int = 1000) -> None:
        run_hook(
            {
                "agent": "cursor",
                "session_id": sid,
                "cwd": str(project),
                "hook_event_name": "PreToolUse",
                "tool_name": tool,
                "tool_input": tool_input,
                "tool_use_id": uid,
            },
            log,
            home=str(home),
        )
        run_hook(
            {
                "agent": "cursor",
                "session_id": sid,
                "cwd": str(project),
                "hook_event_name": "PostToolUse",
                "tool_name": tool,
                "tool_input": tool_input,
                "tool_use_id": uid,
                "tool_response": "x" * size,
            },
            log,
            home=str(home),
        )

    prompt("s1", "review PR with v1 skill")
    call("s1", "u1", "Read", {"file_path": str(skill_md)}, size=200_000)
    for i in range(5):
        call("s1", f"r{i}", "Read", {"file_path": f"src/f{i}.py"}, size=80_000)

    prompt("s1", "second prompt same harness")
    call("s1", "u2", "Edit", {"file_path": "src/f0.py"}, size=20_000)

    skill_md.write_text("skill v2 with tighter instructions\n")
    prompt("s2", "review PR with v2 skill")
    call("s2", "u3", "Read", {"file_path": str(skill_md)}, size=40_000)
    call("s2", "u4", "Edit", {"file_path": "src/f0.py"}, size=20_000)
    call("s2", "u5", "Shell", {"command": "pytest -q"}, size=5_000)

    rings = RingLog(log).rings()
    s1_contexts = [r for r in rings if r.run_id == "s1" and "context" in r.payload]
    assert len(s1_contexts) == 1

    registry = build_version_registry(rings)
    skill_versions = {v for (k, n, _), v in registry.items() if k == "skill" and n == "review-pr"}
    assert skill_versions == {"v1", "v2"}

    sessions = insights_data(rings, days=0, last=0)
    stats = version_stats(sessions)
    skill_entry = next(e for e in stats if e["kind"] == "skill" and e["name"] == "review-pr")
    assert [v["version"] for v in skill_entry["versions"]] == ["v2", "v1"]
    assert skill_entry["path"] == str(skill_md.resolve())
    v2_row, v1_row = skill_entry["versions"]
    assert v2_row["cost_usd"] < v1_row["cost_usd"]
    assert v2_row["cost_delta_pct"] is not None and v2_row["cost_delta_pct"] < 0

    rendered = render_insights(rings, days=0, last=0, color=True)
    assert "\033]8;;file://" in rendered
    assert "review-pr" in rendered
    assert "v2" in rendered and "v1" in rendered

    assert cli.main(["insights", str(log), "--days", "0", "--json", "--with-versions"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "sessions" in payload and "versions" in payload

    rows = build_screen(rings, 120, 32, state=UiState(tab="insights"))
    screen_text = "\n".join("".join(seg[1] for seg in row) for row in rows)
    assert "HARNESS & SKILL VERSIONS" in screen_text
    assert "review-pr" in screen_text
