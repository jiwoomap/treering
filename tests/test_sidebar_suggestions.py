"""The sidebar's Suggestions view, run in node with a stand-in for the vscode module."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from treering import cli

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "integrations" / "vscode"
sys.path.insert(0, str(ROOT / "docs" / "media"))
from suggest_feed import main as build_demo  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")

HARNESS = r"""
const Module = require("module");
const calls = { modal: [], info: [], error: [], diff: [], opened: [] };
const answer = process.env.ANSWER || undefined;
const vscode = {
  EventEmitter: class { constructor() { this.event = () => {}; } fire() {} },
  TreeItem: class {}, ThemeIcon: class {}, ThemeColor: class {},
  ViewColumn: { Beside: 2 },
  Uri: { file: (p) => ({ scheme: "file", path: p }), from: (o) => o },
  workspace: {
    getConfiguration: () => ({ get: () => process.env.LOG }),
    openTextDocument: async (x) => { calls.opened.push(x); return x; },
  },
  window: {
    showWarningMessage: async (text, opts, ...buttons) => {
      calls.modal.push({ text, opts, buttons });
      return answer;
    },
    showInformationMessage: async (text) => { calls.info.push(text); },
    showErrorMessage: async (text) => { calls.error.push(text); },
    showTextDocument: async () => {},
  },
  commands: { executeCommand: async (...a) => { calls.diff.push(a); } },
};
const load = Module._load;
Module._load = function (request, ...rest) {
  return request === "vscode" ? vscode : load.call(this, request, ...rest);
};
const ext = require(process.env.EXT + "/extension.js");
const S = require(process.env.EXT + "/suggestions.js");
(async () => {
  const state = new Map();
  const globalState = { get: (k, d) => state.get(k) ?? d, update: (k, v) => state.set(k, v) };
  const context = { globalState };
  const view = new ext.SuggestionsViewProvider(context);
  const webview = { options: {}, html: "", onDidReceiveMessage: () => {} };
  view.resolveWebviewView({ webview, visible: false, onDidChangeVisibility: () => {} });
  const data = await ext.loadSuggestions(process.env.LOG);
  const ids = S.newIds(data, new Set());
  view.update(data, ids);
  const fix = data.suggestions.find((s) => s.kind === "fix");
  await view.handle({ type: process.env.ACT, id: fix.id });
  console.log(JSON.stringify({
    kinds: data.suggestions.map((s) => s.kind), ids, badge: view.view.badge,
    html: webview.html, note: S.notificationText(data, ids), calls,
  }));
})();
"""


def _run(tmp_path, act, answer=""):
    env = {
        **os.environ,
        "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}",
        "EXT": str(EXT),
        "LOG": str(tmp_path / "rings.jsonl"),
        "ACT": act,
        "ANSWER": answer,
        "HOME": str(tmp_path / "home"),
    }
    script = tmp_path / "harness.js"
    script.write_text(HARNESS)
    done = subprocess.run(
        ["node", str(script)], capture_output=True, text=True, env=env, timeout=60
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.fixture
def demo(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    build_demo(tmp_path)
    return tmp_path / "app" / ".claude" / "skills" / "release" / "SKILL.md"


def test_view_shows_new_suggestions_with_a_badge_and_buttons(tmp_path, demo):
    out = _run(tmp_path, "diff")
    assert out["kinds"] == ["fix", "hook"]
    assert out["badge"]["value"] == 2
    html = out["html"]
    assert html.count('data-act="diff"') == 2 and html.count('data-act="dismiss"') == 2
    assert ">Apply<" in html and ">Add hook<" in html and 'class="new"' in html
    assert "CHANGELOG.md" in html and "failed, run again" in html
    assert out["note"].startswith("TreeRing has 2 new suggestions: Fix skill 'release'")
    left, right = out["calls"]["diff"][0][1:3]
    assert left["path"] == str(demo) and right["scheme"] == "treering-suggestion"


def test_apply_writes_only_after_the_person_confirms(tmp_path, demo):
    before = demo.read_text()
    out = _run(tmp_path, "apply", answer="")  # the person closes the dialog
    assert out["calls"]["modal"][0]["opts"] == {"modal": True}
    assert demo.read_text() == before

    out = _run(tmp_path, "apply", answer="Apply")
    text = demo.read_text()
    assert text.startswith(before) and "<!-- treering fixes -->" in text
    assert out["calls"]["info"][0].startswith("TreeRing: updated ")


def test_dismiss_hides_it_for_the_cli_and_the_view(tmp_path, demo, capsys):
    _run(tmp_path, "dismiss")
    log = str(tmp_path / "rings.jsonl")
    assert cli.main(["suggest", log, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [s["kind"] for s in data["suggestions"]] == ["hook"] and data["dismissed"] == 1


def test_apply_refuses_a_skill_that_changed_since(tmp_path, demo, capsys):
    log = str(tmp_path / "rings.jsonl")
    assert cli.main(["suggest", log, "--json"]) == 0
    fix = json.loads(capsys.readouterr().out)["suggestions"][0]
    demo.write_text(demo.read_text() + "4. Tag it.\n")
    from treering.suggest import Stale, apply_fix

    with pytest.raises(Stale):
        apply_fix(fix)
    # Made again from the file as it is now, it applies and keeps the person's new line.
    assert cli.main(["suggest", log, "--apply", "fix"]) == 0
    text = demo.read_text()
    assert "4. Tag it." in text and "<!-- treering fixes -->" in text


def test_rule_card_says_what_was_written_and_offers_the_claude_md_line(tmp_path, monkeypatch):
    from treering.hook import run_hook
    from treering.ringlog import RingLog
    from treering.suggest import suggest

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    log = tmp_path / "rings.jsonl"
    for s, task in zip(
        "abc", ["Fix the login page", "Add dark mode", "Speed up search"], strict=True
    ):
        event = {"session_id": s, "hook_event_name": "UserPromptSubmit", "cwd": str(tmp_path)}
        run_hook({**event, "prompt": f"한국어로 답해줘. {task}"}, log)
    data = suggest(RingLog(log).rings())
    script = tmp_path / "rule.js"
    script.write_text(
        "const S = require(process.env.EXT + '/suggestions.js');"
        "const data = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
        "const s = data.suggestions[0];"
        "console.log(JSON.stringify({html: S.suggestionsHtml(data, 'n', new Set([s.id])),"
        " apply: S.applyState(s), confirm: S.confirmText(s), snippets: S.snippetsText(s),"
        " args: S.applyArgs(s, 'LOG')}));"
    )
    done = subprocess.run(
        ["node", str(script)],
        input=json.dumps(data),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "EXT": str(EXT)},
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    rule = data["suggestions"][0]
    assert rule["kind"] == "rule"
    assert '<span class="kind rule">rule</span>' in out["html"]
    assert "한국어로 답해줘" in out["html"] and "3 sessions" in out["html"]
    assert out["apply"] == {"ok": True, "label": "Add rule"}
    assert out["args"] == ["suggest", "LOG", "--accept", rule["id"]]
    assert "CLAUDE.md is not changed" in out["confirm"]
    assert "+- 한국어로 답해줘" in out["snippets"]
