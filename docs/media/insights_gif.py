"""Render docs/media/insights-sidebar.gif: versioned skills, phase bars, and hover cards.

Run from the repo root after `uv sync`:  uv run python docs/media/insights_gif.py
Needs node, ffmpeg and Chrome (set CHROME to its binary if it is not in the default macOS path).
Everything is built in a temporary directory from made-up calls; no real log is read.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHROME = os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
WIDTH, HEIGHT = 340, 560
STEP_SECONDS, HOVER_SECONDS = 0.85, 2.8
SESSIONS = [
    (
        "ses_v1",
        "skill v1: broad instructions\n",
        [
            (
                "locate auth token helpers",
                0.24,
                "claude-sonnet-4-6@default",
                [
                    ("Read", {"file_path": "src/auth.py"}, "ok", None),
                    ("Read", {"file_path": "src/session.py"}, "ok", None),
                    ("Read", {"file_path": "src/tokens.py"}, "ok", None),
                    ("Read", {"file_path": "src/middleware.py"}, "ok", None),
                    ("Read", {"file_path": "src/config.py"}, "ok", None),
                    ("Read", {"file_path": "tests/test_auth.py"}, "ok", None),
                ],
            ),
            (
                "fix the login bug",
                1.36,
                "claude-sonnet-4-6@default",
                [
                    ("Read", {"file_path": "src/auth.py"}, "ok", None),
                    ("Edit", {"file_path": "src/auth.py"}, "ok", None),
                    ("Bash", {"command": "pytest -q"}, None, "exit code 1"),
                    ("Bash", {"command": "pytest -k login"}, None, "exit code 1"),
                    ("Edit", {"file_path": "src/auth.py"}, "ok", None),
                    ("Bash", {"command": "pytest -k login"}, None, "exit code 1"),
                    ("Edit", {"file_path": "src/auth.py"}, "ok", None),
                    ("Bash", {"command": "pytest -q"}, {"exit_code": 0}, None),
                ],
            ),
        ],
    ),
    (
        "ses_v2",
        "skill v2: explicit auth paths and test command\n",
        [
            (
                "fix token expiry edge case",
                0.38,
                "claude-sonnet-4-6@default",
                [
                    ("Read", {"file_path": "src/tokens.py"}, "ok", None),
                    ("Edit", {"file_path": "src/tokens.py"}, "ok", None),
                    ("Bash", {"command": "pytest -q"}, {"exit_code": 0}, None),
                ],
            ),
            (
                "tweak error message",
                0.22,
                "claude-sonnet-4-6@default",
                [
                    ("Read", {"file_path": "src/errors.py"}, "ok", None),
                    ("Edit", {"file_path": "src/errors.py"}, "ok", None),
                    ("Edit", {"file_path": "src/auth.py"}, "ok", None),
                ],
            ),
        ],
    ),
]
HOVERS = [
    "tweak error message",
    "fix token expiry edge case",
]
RENDER_JS = """
const fs = require("fs");
const ext = require(process.argv[2]);
for (const frame of JSON.parse(fs.readFileSync(process.argv[3]))) {
  let html = ext.insightsHtml(JSON.parse(fs.readFileSync(frame.json)));
  html = html.replace("<body>", `<body style="width:${frame.width}px">`);
  html = html.replace("</style>", ".force .tip{display:block}</style>");
  if (frame.hover) {
    const card = '<div class="icard';
    const pos = html.indexOf(frame.hover);
    const start = html.lastIndexOf(card, pos);
    const endTag = html.indexOf('"', start + card.length);
    html = html.slice(0, endTag) + " force" + html.slice(endTag);
  }
  fs.writeFileSync(frame.html, html);
}
"""


def _setup_workspace(work: Path) -> tuple[Path, Path, Path]:
    project = work / "app"
    home = work / "home"
    skill_dir = project / ".cursor" / "skills" / "auth-review"
    skill_dir.mkdir(parents=True)
    home.mkdir(parents=True)
    (project / "CLAUDE.md").write_text("# Project harness\nRun pytest -q after edits.\n")
    skill_md = skill_dir / "SKILL.md"
    return project, home, skill_md


def _record(log: Path, project: Path, home: Path, skill_md: Path) -> list[int]:
    from treering import sealing
    from treering.hook import run_hook
    from treering.policy import DEFAULT_RULES
    from treering.ringlog import RingLog

    sealing.seal(log, lambda _prompt: "correct horse battery staple")
    stages, count = [], 0

    for sid, skill_text, requests in SESSIONS:
        skill_md.write_text(skill_text)

        def event(name: str, session_id: str = sid, **fields: object) -> dict[str, object]:
            return {
                "session_id": session_id,
                "hook_event_name": name,
                "cwd": str(project),
                **fields,
            }

        for r_idx, (prompt, _usd, _model, calls) in enumerate(requests):
            run_hook(event("UserPromptSubmit", prompt=prompt), log, home=str(home))
            if r_idx == 0:
                count += 1
                skill_call = {
                    "tool_name": "Read",
                    "tool_input": {"file_path": str(skill_md)},
                    "tool_use_id": f"sk{count}",
                }
                run_hook(
                    event("PreToolUse", **skill_call),
                    log,
                    rules=DEFAULT_RULES,
                    observe=True,
                    home=str(home),
                )
                run_hook(
                    event("PostToolUse", **skill_call, tool_response="ok"),
                    log,
                    home=str(home),
                )
            for idx, (tool, tool_input, response, error) in enumerate(calls):
                count += 1
                call = {"tool_name": tool, "tool_input": tool_input, "tool_use_id": f"t{count}"}
                run_hook(
                    event("PreToolUse", **call),
                    log,
                    rules=DEFAULT_RULES,
                    observe=True,
                    home=str(home),
                )
                if error:
                    run_hook(event("PostToolUseFailure", **call, error=error), log, home=str(home))
                else:
                    run_hook(
                        event("PostToolUse", **call, tool_response=response), log, home=str(home)
                    )
                if idx in (len(calls) // 2 - 1, len(calls) - 1):
                    stages.append(len(RingLog(log)))
    return stages


def _flat_requests() -> list[tuple[str, float, str, int]]:
    rows = []
    for sid, _skill, reqs in SESSIONS:
        for r_idx, (_prompt, usd, model, calls) in enumerate(reqs):
            total = len(calls) + (1 if r_idx == 0 else 0)
            rows.append((sid, usd, model, total))
    return rows


def _progress(slice_rings: list, flat: list[tuple[str, float, str, int]]) -> list[float]:
    ratios: list[float] = []
    req_idx = -1
    calls_seen = 0
    for ring in slice_rings:
        if ring.action == "prompt":
            if req_idx >= 0:
                ratios.append(1.0)
            req_idx += 1
            calls_seen = 0
        elif ring.action.startswith("result:") and req_idx >= 0:
            calls_seen += 1
    if req_idx >= 0:
        total = max(flat[req_idx][3], 1)
        ratios.append(min(calls_seen / total, 1.0))
    return ratios


def _agent_store(
    db: Path,
    starts: list[int],
    progress: list[float],
    flat: list[tuple[str, float, str, int]],
) -> None:
    db.parent.mkdir(parents=True, exist_ok=True)
    if db.exists():
        db.unlink()
    connection = sqlite3.connect(db)
    connection.execute(
        "create table message (id text, session_id text, time_created integer, "
        "time_updated integer, data text)"
    )
    for index, (start, ratio, (sid, usd, model, _calls)) in enumerate(
        zip(starts, progress, flat, strict=False)
    ):
        if ratio <= 0:
            continue
        tokens = {"input": 2, "output": 500, "cache": {"read": 80_000, "write": 100}}
        data = json.dumps(
            {"role": "assistant", "cost": round(usd * ratio, 2), "tokens": tokens, "modelID": model}
        )
        connection.execute(
            "insert into message values (?, ?, ?, ?, ?)",
            (f"m{index}", sid, start + 1, start + 1, data),
        )
    connection.commit()
    connection.close()


def main() -> None:
    work = Path(tempfile.mkdtemp(prefix="treering-insights-gif-"))
    os.environ["XDG_DATA_HOME"] = str(work / "data")
    from treering import cost
    from treering.context import version_stats
    from treering.insights import insights_data
    from treering.ringlog import RingLog

    project, home, skill_md = _setup_workspace(work)
    log = work / "rings.jsonl"
    stages = _record(log, project, home, skill_md)
    rings = RingLog(log).rings()
    starts = [
        int(datetime.fromisoformat(r.ts).timestamp() * 1000) for r in rings if r.action == "prompt"
    ]
    flat = _flat_requests()

    frames, durations = [], []
    for index, count in enumerate(stages):
        slice_rings = rings[:count]
        _agent_store(cost.opencode_db(), starts, _progress(slice_rings, flat), flat)
        sessions = insights_data(slice_rings, days=0, last=0)
        data = work / f"s{index:03}.json"
        data.write_text(json.dumps({"sessions": sessions, "versions": version_stats(sessions)}))
        frames.append({"json": str(data), "hover": None})
        durations.append(STEP_SECONDS)
    durations[-1] = 1.8
    for needle in HOVERS:
        frames.append({"json": frames[len(stages) - 1]["json"], "hover": needle})
        durations.append(HOVER_SECONDS)
    for index, frame in enumerate(frames):
        frame |= {"html": str(work / f"f{index:03}.html"), "width": WIDTH}

    (work / "stub" / "vscode").mkdir(parents=True)
    (work / "stub" / "vscode" / "index.js").write_text("module.exports = {};\n")
    (work / "render.js").write_text(RENDER_JS)
    (work / "frames.json").write_text(json.dumps(frames))
    extension = ROOT / "integrations" / "vscode" / "extension.js"
    subprocess.run(
        ["node", str(work / "render.js"), str(extension), str(work / "frames.json")],
        check=True,
        env={**os.environ, "NODE_PATH": str(work / "stub")},
    )

    listing = []
    for index, (frame, seconds) in enumerate(zip(frames, durations, strict=True)):
        png = work / f"f{index:03}.png"
        subprocess.run(
            [
                CHROME,
                "--headless=new",
                "--disable-gpu",
                "--hide-scrollbars",
                "--force-device-scale-factor=2",
                f"--window-size={WIDTH},{HEIGHT}",
                f"--screenshot={png}",
                f"file://{frame['html']}",
            ],
            check=True,
            capture_output=True,
        )
        listing += [f"file '{png}'", f"duration {seconds}"]
    listing.append(f"file '{work / f'f{len(frames) - 1:03}.png'}'")
    (work / "frames.txt").write_text("\n".join(listing) + "\n")

    out = ROOT / "docs" / "media" / "insights-sidebar.gif"
    palette = "split[a][b];[a]palettegen=max_colors=96[p];[b][p]paletteuse=dither=none"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
            "-i", str(work / "frames.txt"), "-vf", palette, str(out),
        ],
        check=True,
    )  # fmt: skip
    print(f"{out}  {out.stat().st_size // 1024} KB  {len(frames)} frames")
    print(f"frames dir: {work}")


if __name__ == "__main__":
    main()
