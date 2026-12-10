"""Render docs/media/suggestions-sidebar.png: the sidebar's Suggestions view on the demo log.

Run from the repo root after `uv sync`:  uv run python docs/media/suggestions_png.py
Needs node and Chrome (set CHROME to its binary if it is not in the default macOS path).
Everything is built in a temporary directory by suggest_feed.py; no real log is read.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHROME = os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
WIDTH, HEIGHT = 360, 370
RENDER = """
const S = require(process.argv[2]);
const data = JSON.parse(require("fs").readFileSync(process.argv[3], "utf8"));
const fresh = new Set(data.suggestions.map((s) => s.id));
let html = S.suggestionsHtml(data, "", fresh);
const frame = "background:#181818;width:344px;box-sizing:border-box";
html = html.replace("<body>", `<body style="${frame}">`);
require("fs").writeFileSync(process.argv[4], html);
"""


def main() -> None:
    sys.path.insert(0, str(Path(__file__).parent))
    from suggest_feed import main as build_demo

    work = Path(tempfile.mkdtemp(prefix="treering-suggestions-png-"))
    build_demo(work)
    data = subprocess.run(
        [sys.executable, "-m", "treering.cli", "suggest", str(work / "rings.jsonl"), "--json"],
        check=True,
        capture_output=True,
        text=True,
        cwd=work / "app",
    ).stdout
    (work / "data.json").write_text(data)
    (work / "render.js").write_text(RENDER)
    html = work / "view.html"
    module = ROOT / "integrations" / "vscode" / "suggestions.js"
    subprocess.run(
        ["node", str(work / "render.js"), str(module), str(work / "data.json"), str(html)],
        check=True,
    )
    out = ROOT / "docs" / "media" / "suggestions-sidebar.png"
    subprocess.run(
        [CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
         "--force-device-scale-factor=2", f"--window-size={WIDTH},{HEIGHT}",
         f"--screenshot={out}", f"file://{html}"],
        check=True, capture_output=True,
    )  # fmt: skip
    print(json.dumps({"wrote": str(out)}))


if __name__ == "__main__":
    main()
