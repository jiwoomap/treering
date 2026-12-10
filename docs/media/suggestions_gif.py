"""Render docs/media/suggestions-sidebar.gif: a suggestion shows up, Diff, Apply, skill fixed.

Run from the repo root after `uv sync`:  uv run python docs/media/suggestions_gif.py
Needs node, ffmpeg and Chrome (set CHROME to its binary if it is not in the default macOS path).

The sidebar is the real Suggestions view (integrations/vscode/suggestions.js) on the demo log
from suggest_feed.py, and the last frame is the file `treering suggest --apply` really wrote.
The editor around them (tabs, the diff view, the notification and the dialog) is drawn here
to look like VS Code; the texts in it are the ones the extension shows.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CHROME = os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
WIDTH, HEIGHT = 1100, 600
PALETTE = "[a]palettegen=stats_mode=full[p];[b][p]paletteuse=dither=none"
SIDEBAR = 360
RENDER = """
const S = require(process.argv[2]);
const data = JSON.parse(require("fs").readFileSync(process.argv[3], "utf8"));
const fresh = new Set(data.suggestions.map((s) => s.id));
process.stdout.write(S.suggestionsHtml(data, "", process.argv[4] === "fresh" ? fresh : new Set()));
"""
POINTER = (
    "url(\"data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='18' height='24'>"
    "<path d='M1 1 L1 19 L6 14 L9.5 22 L12.5 20.7 L9 13 L16 13 Z' fill='white' stroke='black' "
    "stroke-width='1.3'/></svg>\")"
)

PAGE = """<!doctype html><meta charset="utf-8"><style>
body {{ margin:0; width:{w}px; height:{h}px; background:#1f1f1f; color:#ccc; overflow:hidden;
        font:13px -apple-system, sans-serif; display:flex; }}
.act {{ width:44px; background:#181818; border-right:1px solid #2b2b2b; position:relative; }}
.ring {{ position:absolute; left:11px; top:14px; width:20px; height:20px; border-radius:50%;
         border:2px solid #d7d7d7; box-sizing:border-box; }}
.ring::after {{ content:""; position:absolute; inset:4px; border-radius:50%;
                border:2px solid #d7d7d7; }}
.badge {{ position:absolute; left:24px; top:28px; min-width:16px; height:16px; border-radius:8px;
          background:#0078d4; color:#fff; font-size:10px; text-align:center; line-height:16px; }}
.side {{ width:{side}px; background:#181818; border-right:1px solid #2b2b2b; display:flex;
         flex-direction:column; }}
.side h1 {{ margin:0; font-size:11px; font-weight:600; letter-spacing:.04em; color:#bbb;
           padding:10px 14px 6px; }}
.side h2 {{ display:flex; justify-content:space-between; align-items:center;
           margin:0; font-size:11px; font-weight:700; color:#ddd; padding:4px 8px;
           border-top:1px solid #2b2b2b; }}
iframe {{ border:0; width:100%; flex:1; background:#181818; }}
.main {{ flex:1; display:flex; flex-direction:column; min-width:0; position:relative; }}
.tabs {{ height:34px; background:#181818; display:flex; border-bottom:1px solid #2b2b2b; }}
.tab {{ padding:9px 14px; color:#999; font-size:12.5px; border-right:1px solid #2b2b2b; }}
.tab.on {{ background:#1f1f1f; color:#fff; border-top:1px solid #0078d4; }}
.code {{ font:12px/1.6 Menlo, monospace; flex:1; overflow:hidden; }}
.r {{ display:flex; white-space:pre-wrap; }}
.n {{ width:34px; text-align:right; color:#6e7681; padding-right:12px; flex:none; }}
.t {{ flex:1; padding-right:10px; overflow-wrap:anywhere; }}
.add {{ background:rgba(46,160,67,.22); }} .add .n {{ color:#89d185; }}
.pad {{ background:repeating-linear-gradient(-45deg,#262626 0 4px,#1f1f1f 4px 8px); }}
.split {{ display:grid; grid-template-columns:1fr 1fr; flex:1; }}
.split > div {{ border-right:1px solid #333; overflow:hidden; }}
.hd {{ color:#8a8a8a; padding:3px 12px; font-size:11px; background:#1b1b1b; }}
.toast {{ position:absolute; right:14px; bottom:14px; width:400px; background:#252526;
          border:1px solid #3c3c3c; border-radius:6px; box-shadow:0 4px 16px #000a;
          padding:12px 14px; font-size:12.5px; color:#ddd; }}
.toast .i {{ color:#3794ff; margin-right:6px; }}
.toast .b {{ text-align:right; margin-top:10px; }}
.toast .b span {{ display:inline-block; margin-left:6px; padding:3px 10px; border-radius:3px;
                  background:#0e639c; color:#fff; }}
.toast .b span.s {{ background:#3a3d41; color:#ccc; }}
.shade {{ position:absolute; inset:0; background:#0007; display:flex; align-items:flex-start;
          justify-content:center; }}
.modal {{ margin-top:120px; width:420px; background:#252526; border:1px solid #454545;
          border-radius:8px; padding:18px; box-shadow:0 8px 30px #000c; color:#ddd; }}
.modal .w {{ color:#cca700; font-size:20px; float:left; margin-right:12px; }}
.modal p {{ margin:0 0 4px; line-height:1.45; }}
.modal .b {{ clear:both; text-align:right; margin-top:16px; }}
.modal .b span {{ display:inline-block; margin-left:8px; padding:5px 16px; border-radius:4px;
                  background:#3a3d41; }}
.modal .b span.p {{ background:#0e639c; color:#fff; outline:2px solid #fff; position:relative; }}
.modal .b span.p::after {{ content:""; position:absolute; left:60%; top:55%; width:18px;
                           height:24px; background:{pointer}; }}
</style>
<div class="act"><div class="ring"></div>{badge}</div>
<div class="side"><h1>TREERING</h1><h2><span>⌄ SUGGESTIONS</span><span>{bell} {refresh}</span></h2>
<iframe srcdoc="{view}"></iframe></div>
<div class="main"><div class="tabs">{tabs}</div>{editor}{overlay}</div>
"""

BELL = (
    '<svg width="15" height="15" viewBox="0 0 16 16"><path fill="#ccc" d="M8 1.5a4 4 0 0 0-4 '
    '4v3l-1.3 2.2h10.6L12 8.5v-3a4 4 0 0 0-4-4zM6.5 12.2a1.5 1.5 0 0 0 3 0z"/></svg>'
)
REFRESH = (
    '<svg width="15" height="15" viewBox="0 0 16 16"><path fill="none" stroke="#ccc" '
    'stroke-width="1.3" d="M12.5 5.5A5 5 0 1 0 13 9"/><path fill="#ccc" d="M13.5 2.5v4h-4z"/>'
    "</svg>"
)
CLICK = (
    "button[data-act='{act}'][data-id='{id}'] {{ outline:2px solid #fff; position:relative; "
    "filter:brightness(1.25); }} button[data-act='{act}'][data-id='{id}']::after {{ "
    "content:''; position:absolute; left:55%; top:50%; width:18px; height:24px; "
    "background:{pointer}; }}"
)


def _rows(lines: list[str], added: set[int], pad: int = 0) -> str:
    out = []
    for i, line in enumerate(lines, 1):
        cls = " add" if i in added else ""
        text = html.escape(line) or "&nbsp;"
        num = f'<span class="n">{i}</span>'
        out.append(f'<div class="r{cls}">{num}<span class="t">{text}</span></div>')
    out += ['<div class="r pad"><span class="n"></span><span class="t">&nbsp;</span></div>'] * pad
    return "".join(out)


def _view(module: Path, data: dict, work: Path, fresh: bool, click: tuple[str, str] | None) -> str:
    (work / "view.json").write_text(json.dumps(data))
    page = subprocess.run(
        ["node", str(work / "render.js"), str(module), str(work / "view.json"),
         "fresh" if fresh else ""],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip
    page = re.sub(r"<meta http-equiv=\"Content-Security-Policy\"[^>]*>", "", page)
    if click:
        rule = CLICK.format(act=click[0], id=click[1], pointer=POINTER)
        page = page.replace("</style>", rule + "</style>", 1)
    return html.escape(page, quote=True)


def main() -> None:
    sys.path.insert(0, str(Path(__file__).parent))
    from suggest_feed import main as build_demo

    work = Path(tempfile.mkdtemp(prefix="treering-suggestions-gif-"))
    build_demo(work)
    app, log = work / "app", str(work / "rings.jsonl")
    skill = app / ".claude" / "skills" / "release" / "SKILL.md"
    cli = [sys.executable, "-m", "treering.cli", "suggest", log]
    data = json.loads(subprocess.run([*cli, "--json"], check=True, capture_output=True, text=True,
                                     cwd=app).stdout)  # fmt: skip
    fix = next(s for s in data["suggestions"] if s["kind"] == "fix")
    before = skill.read_text().splitlines()
    proposed = fix["draft"].splitlines()
    subprocess.run([*cli, "--apply", fix["id"]], check=True, capture_output=True, cwd=app)
    after = skill.read_text().splitlines()
    assert after == proposed, "the applied file differs from the diff shown"
    added = set(range(len(before) + 1, len(after) + 1))
    rest = {**data, "suggestions": [s for s in data["suggestions"] if s["id"] != fix["id"]]}
    empty = {**data, "suggestions": []}

    (work / "render.js").write_text(RENDER)
    module = ROOT / "integrations" / "vscode" / "suggestions.js"
    n = len(data["suggestions"])
    skill_tab = '<div class="tab on">SKILL.md</div>'
    diff_tab = f'<div class="tab on">SKILL.md: TreeRing suggestion {fix["id"]} ↔</div>'
    plain = f'<div class="code">{_rows(before, set())}</div>'
    diff = (
        '<div class="split code">'
        f'<div><div class="hd">now</div>{_rows(before, set(), len(after) - len(before))}</div>'
        f'<div><div class="hd">suggested</div>{_rows(proposed, added)}</div></div>'
    )
    fixed = f'<div class="code">{_rows(after, added)}</div>'
    note = html.escape(f"TreeRing suggests: {fix['title']}")
    toast = (
        f'<div class="toast"><span class="i">ⓘ</span>{note}'
        '<div class="b"><span class="s">Dismiss</span><span>Show</span></div></div>'
    )
    done = html.escape("TreeRing: updated .claude/skills/release/SKILL.md")
    done_toast = f'<div class="toast"><span class="i">ⓘ</span>{done}</div>'
    ask = html.escape(f"TreeRing: {fix['title']}")
    confirm = html.escape(
        f'Add {len(fix["findings"])} lines to the "Avoid repeats" section of '
        ".claude/skills/release/SKILL.md? Nothing else in the file changes."
    )
    modal = (
        f'<div class="shade"><div class="modal"><span class="w">⚠</span><p><b>{ask}</b></p>'
        f'<p>{confirm}</p><div class="b"><span>Cancel</span><span class="p">Apply</span></div>'
        "</div></div>"
    )
    badge = f'<div class="badge">{n}</div>'
    frames = [
        (1.6, empty, False, None, "", skill_tab, plain, ""),
        (2.6, data, True, None, badge, skill_tab, plain, toast),
        (0.9, data, True, ("diff", fix["id"]), badge, skill_tab, plain, ""),
        (3.4, data, True, None, badge, diff_tab, diff, ""),
        (0.9, data, True, ("apply", fix["id"]), badge, diff_tab, diff, ""),
        (2.4, data, True, None, badge, diff_tab, diff, modal),
        (3.6, rest, False, None, "", skill_tab, fixed, done_toast),
    ]
    shots = []
    for i, (secs, view, fresh, click, bdg, tabs, editor, overlay) in enumerate(frames):
        page = PAGE.format(
            w=WIDTH, h=HEIGHT, side=SIDEBAR, pointer=POINTER, badge=bdg, tabs=tabs,
            bell=BELL, refresh=REFRESH,
            editor=editor, overlay=overlay, view=_view(module, view, work, fresh, click),
        )  # fmt: skip
        page_file = work / f"frame{i}.html"
        page_file.write_text(page, encoding="utf-8")
        png = work / f"frame{i}.png"
        subprocess.run(
            [CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
             "--force-device-scale-factor=2", f"--window-size={WIDTH},{HEIGHT}",
             f"--screenshot={png}", f"file://{page_file}"],
            check=True, capture_output=True,
        )  # fmt: skip
        shots.append((png, secs))
    concat = work / "frames.txt"
    lines = [f"file '{png}'\nduration {secs}" for png, secs in shots]
    concat.write_text("\n".join(lines) + f"\nfile '{shots[-1][0]}'\n")
    out = ROOT / "docs" / "media" / "suggestions-sidebar.gif"
    scale = "scale=1000:-1:flags=lanczos"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(concat),
         "-vf", f"{scale},split[a][b];{PALETTE}",
         "-loop", "0", str(out)],
        check=True,
    )  # fmt: skip
    shutil.copy(shots[3][0], work / "diff.png")
    print(json.dumps({"wrote": str(out), "frames": str(work)}))


if __name__ == "__main__":
    main()
