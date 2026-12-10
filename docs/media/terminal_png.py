"""Render docs/media/terminal-notice.png: how suggestions show up in a terminal Claude Code.

Run from the repo root after `uv sync`:  uv run python docs/media/terminal_png.py
Needs Chrome (set CHROME to its binary if it is not in the default macOS path).

The words are real: the demo log from suggest_feed.py goes through `treering notice` (the
Stop hook) and `treering statusline --wrap` (with a stand-in for a person's own status
line). The frame around them is drawn here to look like Claude Code in a terminal, with the
opt-in macOS notification in the corner; it is an illustration, not a capture.
"""

from __future__ import annotations

import html
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHROME = os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
WIDTH, HEIGHT = 900, 420
OWN_STATUSLINE = "printf '~/app  Opus'"

PAGE = """<!doctype html><meta charset="utf-8"><style>
body {{ margin:0; background:#1e1e1e; font:14px/1.55 Menlo, monospace; color:#d4d4d4; }}
.win {{ margin:92px 18px 18px; border-radius:10px; background:#141414; overflow:hidden;
        box-shadow:0 8px 30px #0008; position:relative; height:{h}px; }}
.bar {{ height:28px; background:#2a2a2a; display:flex; align-items:center; padding-left:12px; }}
.bar i {{ width:12px; height:12px; border-radius:50%; margin-right:8px; display:inline-block; }}
.term {{ padding:14px 18px; white-space:pre-wrap; }}
.you {{ color:#9a9a9a; }} .dot {{ color:#e8e8e8; }} .dim {{ color:#7a7a7a; }}
.note {{ color:#e5c07b; }} .rule {{ color:#444; }} .status {{ color:#9a9a9a; }}
.badge {{ color:#e5c07b; }}
.toast {{ position:absolute; right:22px; top:10px; width:330px; background:#3a3a3cee;
          border-radius:14px; padding:10px 14px; font:13px/1.35 -apple-system, sans-serif;
          color:#f2f2f2; box-shadow:0 4px 20px #0009; }}
.toast b {{ display:block; font-size:13px; }}
.tag {{ position:absolute; left:30px; top:66px; font:11px -apple-system, sans-serif;
        color:#666; }}
</style>
<div class="win"><div class="bar"><i style="background:#ff5f57"></i>
<i style="background:#febc2e"></i><i style="background:#28c840"></i></div>
<div class="term"><span class="you">&gt; /release 1.4.3</span>

<span class="dot">⏺</span> {answer}

<span class="note">{notice}</span>

<span class="rule">{rule}</span>
<span class="you">&gt; </span>
<span class="rule">{rule}</span>
  <span class="status">{own}</span>  <span class="badge">{badge}</span>
</div>
</div>
<div class="toast"><b>TreeRing</b>{toast}</div>
<div class="tag">macOS notification, opt-in: treering init --os-notify</div>
"""


def _cli(*args: str, stdin: str = "{}") -> str:
    return subprocess.run(
        [sys.executable, "-m", "treering.cli", *args],
        input=stdin,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def main() -> None:
    sys.path.insert(0, str(Path(__file__).parent))
    from suggest_feed import main as build_demo

    work = Path(tempfile.mkdtemp(prefix="treering-terminal-png-"))
    build_demo(work)
    log = str(work / "rings.jsonl")
    notice = json.loads(_cli("notice", "--log", log))["systemMessage"]
    line = _cli("statusline", "--log", log, "--wrap", OWN_STATUSLINE, "--plain").rstrip("\n")
    own, _, badge = line.partition("  💡")
    page = PAGE.format(
        h=HEIGHT - 110,
        answer="Bumped the version to 1.4.3, added the CHANGELOG entry and the tests pass.",
        notice=html.escape(notice),
        rule="─" * 97,
        own=html.escape(own),
        badge=html.escape("💡" + badge),
        toast=html.escape(notice.removeprefix("💡 TreeRing: ").replace("`", "")),
    )
    page_file = work / "terminal.html"
    page_file.write_text(page, encoding="utf-8")
    out = ROOT / "docs" / "media" / "terminal-notice.png"
    subprocess.run(
        [CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
         "--force-device-scale-factor=2", f"--window-size={WIDTH},{HEIGHT}",
         f"--screenshot={out}", f"file://{page_file}"],
        check=True, capture_output=True,
    )  # fmt: skip
    print(json.dumps({"wrote": str(out), "notice": notice, "statusline": line}))


if __name__ == "__main__":
    main()
