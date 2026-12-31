"""The sidebar's one-click setup, run in node with a fake `uv` and a stand-in for vscode."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

EXT = Path(__file__).resolve().parents[1] / "integrations" / "vscode"

pytestmark = [
    pytest.mark.skipif(shutil.which("node") is None, reason="needs node"),
    pytest.mark.skipif(os.name == "nt", reason="the fakes are shell scripts; CI runs the real one"),
]

HARNESS = r"""
const Module = require("module");
const calls = { info: [], error: [], commands: [] };
const views = {}, commands = {}, log = [];
let done;
const finished = new Promise((resolve) => { done = resolve; });
const vscode = {
  EventEmitter: class { constructor() { this.event = () => {}; } fire() {} },
  TreeItem: class {}, ThemeIcon: class {}, ThemeColor: class {},
  ProgressLocation: { Notification: 15 },
  workspace: {
    getConfiguration: () => ({ get: () => "", inspect: () => ({}) }),
    registerTextDocumentContentProvider: () => ({}),
  },
  window: {
    registerWebviewViewProvider: (id, provider) => { views[id] = provider; return {}; },
    createTreeView: () => ({}),
    createOutputChannel: () => ({ appendLine: (line) => log.push(line), show: () => {} }),
    withProgress: async (_options, task) => task({ report: () => {} }),
    showInformationMessage: async (text, ...buttons) => {
      calls.info.push(text);
      if (buttons[0] !== "Set Up") { done(); return undefined; }
      if (process.env.ANSWER !== "Set Up") setTimeout(done, 50);
      return process.env.ANSWER || undefined;
    },
    showErrorMessage: async (text) => { calls.error.push(text); done(); },
  },
  commands: {
    executeCommand: async (...a) => { calls.commands.push(a); },
    registerCommand: (id, run) => { commands[id] = run; return {}; },
  },
};
const load = Module._load;
Module._load = function (request, ...rest) {
  return request === "vscode" ? vscode : load.call(this, request, ...rest);
};
const ext = require(process.env.EXT + "/extension.js");
const state = new Map(JSON.parse(process.env.STATE || "[]"));
const globalState = { get: (k, d) => state.get(k) ?? d, update: (k, v) => state.set(k, v) };
ext.activate({ globalState, subscriptions: [] });
const before = ext.graphHtml([]);
setTimeout(done, 1500);
finished.then(() => {
  console.log(JSON.stringify({
    ...calls, log, before, after: ext.graphHtml([]), state: [...state],
    commandIds: Object.keys(commands),
  }));
  process.exit(0);
});
"""

FAKE_TREERING = """#!/bin/sh
echo "treering $*" >> "$HOME/ran"
if [ "$1" = init ]; then
  command -v treering > /dev/null || { echo "treering is not on PATH" >&2; exit 1; }
  echo '{"command": "treering hook"}' > "$HOME/.cursor/hooks.json"
  echo "grok-build hook installed"
fi
"""

FAKE_UV = """#!/bin/sh
echo "uv $*" >> "$HOME/ran"
case "$*" in
  "tool install treering>=0.6.0")
    [ -z "$UV_FAILS" ] || { echo "error: no network" >&2; exit 2; }
    mkdir -p "$HOME/.local/bin"
    cp "$HOME/fake-treering" "$HOME/.local/bin/treering" ;;
  "tool dir --bin") echo "$HOME/.local/bin" ;;
esac
"""


def _script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


@pytest.fixture
def home(tmp_path):
    home = tmp_path / "home"
    (home / ".cursor").mkdir(parents=True)
    _script(home / "fake-treering", FAKE_TREERING)
    return home


def _run(home, answer="", harness=HARNESS, **extra):
    script = home / "harness.js"
    script.write_text(harness)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "EXT": str(EXT), "ANSWER": answer, **extra}
    done = subprocess.run(
        [shutil.which("node"), str(script)], capture_output=True, text=True, env=env, timeout=60
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _ran(home):
    """What the setup ran; the views' own reads (`treering graph ...`) are left out."""
    ran = home / "ran"
    lines = ran.read_text().splitlines() if ran.exists() else []
    return [line for line in lines if line.startswith(("uv ", "treering init"))]


def test_set_up_installs_the_program_and_attaches_it(home):
    _script(home / ".local" / "bin" / "uv", FAKE_UV)
    out = _run(home, "Set Up")
    assert _ran(home) == [
        "uv tool install treering>=0.6.0",
        "uv tool dir --bin",
        "uv tool update-shell",
        "treering init --no-sidebar",
    ]
    assert not out["error"] and "TreeRing is set up" in out["info"][1]
    assert "command:treering.setup" in out["before"]
    assert "command:treering.setup" not in out["after"] and "No sessions yet" in out["after"]
    assert "treering.setup" in out["commandIds"]


def test_nothing_is_installed_unless_the_person_agrees(home):
    _script(home / ".local" / "bin" / "uv", FAKE_UV)
    out = _run(home)
    assert len(out["info"]) == 1 and _ran(home) == []


def test_dont_ask_again_is_kept_and_the_button_stays(home):
    out = _run(home, "Don't Ask Again")
    assert out["state"] == [["treering.setup.declined", True]]
    again = _run(home, STATE=json.dumps(out["state"]))
    assert again["info"] == [] and "command:treering.setup" in again["after"]


def test_an_installed_program_is_only_attached(home):
    _script(home / ".local" / "bin" / "treering", FAKE_TREERING)
    out = _run(home, "Set Up")
    assert "not attached" in out["info"][0]
    assert _ran(home) == ["treering init --no-sidebar"]


def test_a_failed_install_says_why_and_attaches_nothing(home):
    _script(home / ".local" / "bin" / "uv", FAKE_UV)
    out = _run(home, "Set Up", UV_FAILS="1")
    assert out["error"] == ["TreeRing setup stopped: could not install treering: error: no network"]
    assert _ran(home) == ["uv tool install treering>=0.6.0"]


def test_a_working_setup_is_left_alone(home):
    _script(home / ".local" / "bin" / "treering", FAKE_TREERING)
    (home / ".cursor" / "hooks.json").write_text('{"command": "treering hook"}')
    out = _run(home)
    assert out["info"] == [] and "command:treering.setup" not in out["after"]


BUSY = r"""
const fs = require("fs");
const Module = require("module");
const load = Module._load;
Module._load = function (request, ...rest) {
  return request === "vscode" ? { EventEmitter: class {} } : load.call(this, request, ...rest);
};
const ext = require(process.env.EXT + "/extension.js");
const program = process.env.HOME + "/.local/bin/treering";
const open = fs.openSync(program, "r+");  // as while uv is still writing it
ext.loadGraph("log").then((sessions) => {
  fs.closeSync(open);
  console.log(JSON.stringify({ sessions }));
});
"""


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux refuses to start an open file")
def test_a_view_that_reads_during_the_install_waits_for_the_next_refresh(home):
    _script(home / ".local" / "bin" / "treering", FAKE_TREERING)
    assert _run(home, harness=BUSY) == {"sessions": None}
