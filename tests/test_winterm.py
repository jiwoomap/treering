"""The Windows console stand-in for curses, drawn on a pretend console."""

import re
from collections import deque

import pytest

from treering import tui, winterm
from treering.hook import run_hook


class Console:
    def __init__(self, width=100, height=20, events=()):
        self.shape, self.events, self.out = (width, height), deque(events), []
        self.closed = False

    def size(self):
        return self.shape

    def write(self, text):
        self.out.append(text)

    def read(self, _wait_ms):
        return self.events.popleft() if self.events else None

    def close(self):
        self.closed = True


def _rows(screen):
    return ["".join(ch for ch, _ in row).rstrip() for row in screen.shown]


def test_only_changed_lines_are_drawn_again():
    console = Console(20, 3)
    screen = winterm.Screen(console)
    screen.addstr(0, 0, "one")
    screen.addstr(1, 0, "two")
    screen.refresh()
    screen.erase()
    screen.addstr(0, 0, "one")
    screen.addstr(1, 0, "2")
    screen.refresh()
    assert _rows(screen) == ["one", "2", ""]
    assert "\x1b[2;1H" in console.out[1] and "\x1b[1;1H" not in console.out[1]
    screen.erase()
    screen.addstr(0, 0, "one")
    screen.addstr(1, 0, "2")
    screen.refresh()
    assert len(console.out) == 2


def test_wide_characters_keep_the_columns_in_place():
    screen = winterm.Screen(Console(8, 1))
    screen.addstr(0, 0, "가나다")
    screen.addstr(0, 1, "x")
    screen.addstr(0, 4, "y")
    screen.addstr(0, 7, "라")  # no room for its right half
    screen.refresh()
    assert _rows(screen) == [" x나y"]
    assert "나\x1b[5G" in screen.console.out[0]


def test_logged_text_cannot_send_control_sequences():
    screen = winterm.Screen(Console(20, 1))
    screen.addstr(0, 0, "a\x1b]0;x\x07\x9b2Jb")
    screen.refresh()
    assert _rows(screen) == ["a ]0;x  2Jb"]


def test_outside_the_screen_is_an_error_like_in_curses():
    screen = winterm.Screen(Console(5, 2))
    for y, x in ((2, 0), (0, 5), (-1, 0)):
        with pytest.raises(winterm.error):
            screen.addstr(y, x, "a")


def test_keys_and_mouse():
    assert winterm.key_code(0x28, "\0", 0) == winterm.KEY_DOWN
    assert winterm.key_code(0x09, "\t", 0x10) == winterm.KEY_BTAB
    assert winterm.key_code(0x51, "q", 0) == ord("q")
    assert winterm.key_code(0x10, "\0", 0x10) == 0  # Shift alone
    up, down = 0x00780000, 0xFF880000
    assert winterm.mouse_event(1, 2, up, 4, 0) == (1, 2, winterm.BUTTON4_PRESSED)
    assert winterm.mouse_event(1, 2, down, 4, 0) == (1, 2, winterm.BUTTON5_PRESSED)
    assert winterm.mouse_event(1, 2, 1, 0, 0) == (1, 2, winterm.BUTTON1_PRESSED)
    assert winterm.mouse_event(1, 2, 0, 0, 1) is None  # released
    assert winterm.mouse_event(1, 2, 1, 1, 1) is None  # dragged


def test_the_dashboard_runs_on_it(tmp_path, monkeypatch):
    log = tmp_path / "rings.jsonl"
    call = {"session_id": "s1", "tool_name": "Read", "tool_input": {"file_path": "/a/메모.txt"}}
    run_hook({"hook_event_name": "PreToolUse", **call}, log)
    console = Console(events=["resize", 0, ord("4"), winterm.KEY_DOWN, (1, 5, 1 << 1), ord("q")])
    monkeypatch.setattr(tui, "_curses", lambda: winterm)
    monkeypatch.setattr(winterm, "_Console", lambda: console)
    tui.run(log, poll=0)
    drawn = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", "".join(console.out))
    assert "Graph" in drawn and "LIVE STREAM" in drawn
    assert console.closed and not console.events
