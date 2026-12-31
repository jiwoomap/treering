"""Run `treering ui` in a real Windows pseudo console and look at what it draws.

Usage: windows_ui.py <python.exe that has treering>
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time

import pyte
from winpty import PtyProcess

WIDTH, HEIGHT = 120, 32
python = sys.argv[1]
log = os.path.join(tempfile.mkdtemp(), "rings.jsonl")


def record(event):
    line = json.dumps({"session_id": "s1", "cwd": "C:/", **event}, ensure_ascii=False)
    command = [python, "-m", "treering.cli", "hook", "--log", log, "--policy", "default"]
    subprocess.run([*command, "--observe"], input=line.encode(), check=True, capture_output=True)


record({"hook_event_name": "UserPromptSubmit", "prompt": "메모 파일을 읽어줘"})
for path in ("C:/프로젝트/메모.txt", "C:/app/.env"):
    call = {"tool_name": "Read", "tool_input": {"file_path": path}}
    record({"hook_event_name": "PreToolUse", **call})
    record({"hook_event_name": "PostToolUse", **call, "tool_response": {}})

screen = pyte.Screen(WIDTH, HEIGHT)
stream = pyte.Stream(screen)
ui = PtyProcess.spawn([python, "-m", "treering.cli", "ui", log], dimensions=(HEIGHT, WIDTH))


def pump():
    while True:
        try:
            stream.feed(ui.read(65536))
        except EOFError:
            return


threading.Thread(target=pump, daemon=True).start()


def wait_for(what, *texts):
    until = time.monotonic() + 20
    while time.monotonic() < until:
        shown = "\n".join(screen.display)
        if all(text in shown for text in texts):
            print(f"--- {what}\n{shown.rstrip()}\n", flush=True)
            return
        time.sleep(0.2)
    print("\n".join(screen.display))
    sys.exit(f"{what}: did not see {texts}")


sys.stdout.reconfigure(encoding="utf-8")
wait_for("the first screen", "Graph", "INSPECTOR")
colours = {cell.fg for row in screen.buffer.values() for cell in row.values()}
if len(colours) < 4:
    sys.exit(f"almost no colours on the screen: {colours}")
ui.write("4")
wait_for("the Live tab, by key", "LIVE STREAM")
ui.write("\x1b[D")
wait_for("the tab to its left, by arrow key", "Flagged")
if "LIVE STREAM" in "\n".join(screen.display):
    sys.exit("the arrow key did not change the tab")
ui.write("q")
until = time.monotonic() + 10
while ui.isalive() and time.monotonic() < until:
    time.sleep(0.2)
if ui.isalive():
    sys.exit("q did not close it")
print("closed by q")
