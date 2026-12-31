"""The part of `curses` that `treering ui` uses, on a bare Windows console.

Python has no curses on Windows, and the windows-curses package has no build yet for the newest
Python (3.15). This draws with the escape sequences Windows 10 and later understand, and reads
keys and the mouse from the console itself. `tui.run` uses it only where curses is missing.

`Screen` is plain text work and runs anywhere; `_Console` is the Windows half.
"""

from __future__ import annotations

import ctypes
import os
import sys
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from treering.tui import _char_width

COLORS = 256
COLOR_RED, COLOR_GREEN, COLOR_YELLOW, COLOR_MAGENTA, COLOR_CYAN = 1, 2, 3, 5, 6
A_BOLD, A_DIM, A_REVERSE = 1 << 16, 1 << 17, 1 << 18
_PAIR_MASK = 0xFFFF

KEY_DOWN, KEY_UP, KEY_LEFT, KEY_RIGHT = 0o402, 0o403, 0o404, 0o405
KEY_HOME, KEY_NPAGE, KEY_PPAGE, KEY_ENTER = 0o406, 0o522, 0o523, 0o527
KEY_BTAB, KEY_END, KEY_MOUSE = 0o541, 0o550, 0o631
BUTTON1_PRESSED, BUTTON4_PRESSED, BUTTON5_PRESSED = 1 << 1, 1 << 16, 1 << 21
ALL_MOUSE_EVENTS = BUTTON1_PRESSED | BUTTON4_PRESSED | BUTTON5_PRESSED

_ENTER = "\x1b[?1049h\x1b[?25l\x1b[?7l"  # alternate screen, no cursor, no wrapping
_LEAVE = "\x1b[0m\x1b[?7h\x1b[?25h\x1b[?1049l"


class error(Exception):  # noqa: N801 - the name curses gives it
    pass


class Unavailable(ImportError):
    """There is no console to draw on; `treering ui` then shows the plain feed."""


_pairs: dict[int, tuple[int, int]] = {}
_mouse: deque[tuple[int, int, int]] = deque()


def use_default_colors() -> None:
    pass


def has_colors() -> bool:
    return True


def init_pair(number: int, fg: int, bg: int) -> None:
    _pairs[number] = (fg, bg)


def color_pair(number: int) -> int:
    return number


def curs_set(_visibility: int) -> None:
    pass  # hidden for as long as the screen is up


def mousemask(mask: int) -> tuple[int, int]:
    return mask, 0


def getmouse() -> tuple[int, int, int, int, int]:
    if not _mouse:
        raise error("no mouse event")
    x, y, buttons = _mouse.popleft()
    return 0, x, y, 0, buttons


def _style(attr: int) -> str:
    codes = ["0"]
    codes += [code for bit, code in ((A_BOLD, "1"), (A_DIM, "2"), (A_REVERSE, "7")) if attr & bit]
    fg, bg = _pairs.get(attr & _PAIR_MASK, (-1, -1))
    codes += [f"38;5;{fg}"] if fg >= 0 else []
    codes += [f"48;5;{bg}"] if bg >= 0 else []
    return f"\x1b[{';'.join(codes)}m"


Cell = tuple[str, int]  # a character and its look; the right half of a wide one is ("", look)
_BLANK: Cell = (" ", 0)


class Screen:
    def __init__(self, console: Any) -> None:
        self.console = console
        self.wait_ms = -1
        self.shown: list[list[Cell]] = []
        self.erase()

    def keypad(self, _on: bool) -> None:
        pass

    def timeout(self, ms: int) -> None:
        self.wait_ms = ms

    def getmaxyx(self) -> tuple[int, int]:
        width, height = self.console.size()  # it may have changed since the last erase
        return height, width

    def erase(self) -> None:
        self.width, self.height = self.console.size()
        self.cells = [[_BLANK] * self.width for _ in range(self.height)]

    def addstr(self, y: int, x: int, text: str, attr: int = 0) -> None:
        if not (0 <= y < self.height and 0 <= x < self.width):
            raise error("outside the screen")
        row = self.cells[y]
        for ch in text:
            if ord(ch) < 32 or 127 <= ord(ch) < 160:
                ch = " "  # logged text must not reach the terminal as a control sequence
            wide = _char_width(ch)
            if not wide:
                if x and row[x - 1][0]:
                    row[x - 1] = (row[x - 1][0] + ch, row[x - 1][1])
                continue
            if x + wide > self.width:
                return
            if row[x][0] == "":  # over the right half of a wide character
                row[x - 1] = (" ", row[x - 1][1])
            if x + wide < self.width and row[x + wide][0] == "":  # over the left half of one
                row[x + wide] = (" ", row[x + wide][1])
            row[x] = (ch, attr)
            if wide == 2:
                row[x + 1] = ("", attr)
            x += wide

    def refresh(self) -> None:
        out = []
        if len(self.shown) != self.height or any(len(r) != self.width for r in self.shown):
            self.shown = []
            out.append("\x1b[0m\x1b[2J")
        for y, row in enumerate(self.cells):
            if not self.shown or row != self.shown[y]:
                out.append(self._line(y, row))
        self.shown = self.cells
        if out:
            self.console.write("".join(out))

    @staticmethod
    def _line(y: int, row: list[Cell]) -> str:
        out, look = [f"\x1b[{y + 1};1H"], None
        for x, (ch, attr) in enumerate(row):
            if not ch:
                continue
            if attr != look:
                out.append(_style(attr))
                look = attr
            out.append(ch)
            if not ch.isascii():
                # Consoles disagree on how wide some of these are (Korean ones draw a box line
                # over two cells), so say where the next character goes.
                out.append(f"\x1b[{x + 1 + _char_width(ch[0])}G")
        return "".join(out)

    def getch(self) -> int:
        end = None if self.wait_ms < 0 else time.monotonic() + self.wait_ms / 1000
        while True:
            left = -1 if end is None else max(int((end - time.monotonic()) * 1000), 0)
            event = self.console.read(left)
            if event is None or event == "resize":
                return -1
            if isinstance(event, tuple):
                _mouse.append(event)
                return KEY_MOUSE
            if event:
                return event


# Windows virtual-key codes.
_KEYS = {
    0x21: KEY_PPAGE,
    0x22: KEY_NPAGE,
    0x23: KEY_END,
    0x24: KEY_HOME,
    0x25: KEY_LEFT,
    0x26: KEY_UP,
    0x27: KEY_RIGHT,
    0x28: KEY_DOWN,
}
_SHIFT = 0x10


def key_code(virtual_key: int, char: str, control: int) -> int:
    """What curses would return for a pressed key; 0 for one that means nothing by itself."""
    if virtual_key == 0x09 and control & _SHIFT:
        return KEY_BTAB
    return _KEYS.get(virtual_key) or ord(char or "\0")


def mouse_event(x: int, y: int, buttons: int, flags: int, held: int) -> tuple[int, int, int] | None:
    """A left press or a turn of the wheel; moves, releases and other buttons are left out."""
    if flags == 4:  # the high word is how far the wheel turned, negative towards the person
        away = not buttons & 0x80000000
        return x, y, BUTTON4_PRESSED if away else BUTTON5_PRESSED
    if flags in (0, 2) and buttons & 1 and not held & 1:
        return x, y, BUTTON1_PRESSED
    return None


class _Coord(ctypes.Structure):
    _fields_ = [("x", ctypes.c_short), ("y", ctypes.c_short)]


class _KeyRecord(ctypes.Structure):
    _fields_ = [
        ("down", ctypes.c_int32),
        ("repeat", ctypes.c_uint16),
        ("virtual_key", ctypes.c_uint16),
        ("scan", ctypes.c_uint16),
        ("char", ctypes.c_uint16),
        ("control", ctypes.c_uint32),
    ]


class _MouseRecord(ctypes.Structure):
    _fields_ = [
        ("at", _Coord),
        ("buttons", ctypes.c_uint32),
        ("control", ctypes.c_uint32),
        ("flags", ctypes.c_uint32),
    ]


class _Event(ctypes.Union):
    _fields_ = [("key", _KeyRecord), ("mouse", _MouseRecord)]


class _InputRecord(ctypes.Structure):
    _fields_ = [("kind", ctypes.c_uint16), ("event", _Event)]


_KEY_EVENT, _MOUSE_EVENT, _RESIZE_EVENT = 1, 2, 4
_INPUT_MODE = 0x0001 | 0x0008 | 0x0010 | 0x0080  # Ctrl-C, resizes, mouse, and no quick edit
_OUTPUT_MODE = 0x0001 | 0x0004  # escape sequences


class _Console:
    """The console this process runs in, set up for a full screen until `close`."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise Unavailable("not a Windows console")
        from ctypes import wintypes

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.GetStdHandle.argtypes, api.GetStdHandle.restype = [wintypes.DWORD], wintypes.HANDLE
        api.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        api.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        api.WaitForSingleObject.restype = wintypes.DWORD
        api.ReadConsoleInputW.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_InputRecord),
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        self.api = api
        self.dword = wintypes.DWORD
        self.input = api.GetStdHandle(-10 & 0xFFFFFFFF)
        self.output = api.GetStdHandle(-11 & 0xFFFFFFFF)
        self.held = 0
        self.before = [(h, self._mode(h)) for h in (self.input, self.output)]
        wanted = (_INPUT_MODE, self.before[1][1] | _OUTPUT_MODE)
        for (handle, _), mode in zip(self.before, wanted, strict=True):
            if not api.SetConsoleMode(handle, mode):
                self._restore()
                raise Unavailable("this console does not understand escape sequences")
        self.write(_ENTER)

    def _mode(self, handle: Any) -> int:
        mode = self.dword()
        if not self.api.GetConsoleMode(handle, ctypes.byref(mode)):
            raise Unavailable("input or output is not a console")
        return mode.value

    def _restore(self) -> None:
        for handle, mode in self.before:
            self.api.SetConsoleMode(handle, mode)

    def close(self) -> None:
        self.write(_LEAVE)
        self._restore()

    def size(self) -> tuple[int, int]:
        return tuple(os.get_terminal_size(sys.stdout.fileno()))  # type: ignore[return-value]

    def write(self, text: str) -> None:
        sys.stdout.write(text)
        sys.stdout.flush()

    def read(self, wait_ms: int) -> int | str | tuple[int, int, int] | None:
        """The next key, mouse event or "resize"; None when nothing came in time, 0 for an
        event that means nothing here."""
        if self.api.WaitForSingleObject(self.input, wait_ms & 0xFFFFFFFF) != 0:
            return None
        record, count = _InputRecord(), self.dword()
        if not self.api.ReadConsoleInputW(self.input, ctypes.byref(record), 1, ctypes.byref(count)):
            raise OSError(ctypes.get_last_error(), "could not read the console")
        if record.kind == _RESIZE_EVENT:
            return "resize"
        if record.kind == _KEY_EVENT and record.event.key.down:
            key = record.event.key
            return key_code(key.virtual_key, chr(key.char), key.control)
        if record.kind == _MOUSE_EVENT:
            mouse = record.event.mouse
            found = mouse_event(mouse.at.x, mouse.at.y, mouse.buttons, mouse.flags, self.held)
            if mouse.flags != 4:
                self.held = mouse.buttons
            return found or 0
        return 0


def wrapper(func: Callable[[Any], Any]) -> Any:
    console = _Console()
    try:
        return func(Screen(console))
    finally:
        console.close()
