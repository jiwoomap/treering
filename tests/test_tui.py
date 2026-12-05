from treering.hook import run_hook
from treering.policy import DEFAULT_RULES
from treering.ringlog import RingLog
from treering.tui import build_screen

HOME = "/home/u"
CWD = "/home/u/app"
CALLS = [
    ("s1", "Bash", {"command": "pytest -q"}),
    ("s1", "Read", {"file_path": ".env"}),
    ("s2", "Bash", {"command": "git push -f origin main"}),
    ("s2", "Read", {"file_path": "~/.ssh/id_rsa"}),
]


def _rings(tmp_path, observe=True):
    log_path = tmp_path / "rings.jsonl"
    for session, tool, tool_input in CALLS:
        event = {
            "session_id": session,
            "hook_event_name": "PreToolUse",
            "tool_name": tool,
            "tool_input": tool_input,
            "cwd": CWD,
        }
        run_hook(event, log_path, rules=DEFAULT_RULES, observe=observe, home=HOME)
    return RingLog(log_path).rings()


def _text(rows):
    return ["  ".join(text for _, text, _ in sorted(row)) for row in rows]


def test_screen_shows_totals_live_calls_and_flagged_pane(tmp_path):
    rows = build_screen(_rings(tmp_path), width=120, height=20, title="rings.jsonl")
    lines = _text(rows)
    assert len(rows) == 20
    assert "2 sessions · 4 calls · 3 flagged · 0 blocked" in lines[0]
    live = "\n".join(lines)
    assert "pytest -q" in live and "⚠ dotenv" in live and "⚠ ssh-key" in live
    assert "dotenv 1 · force-push 1 · ssh-key 1" in live
    assert "ssh-key (would deny)" in live
    styles = {
        style for row in rows for _, text, style in row if "ssh-key" in text and "·" not in text
    }
    assert styles == {"deny"}


def test_screen_fits_small_terminals_and_filters(tmp_path):
    rings = _rings(tmp_path, observe=False)
    for width, height in [(80, 10), (40, 6), (20, 3)]:
        rows = build_screen(rings, width, height)
        assert all(x + len(text) <= width for row in rows for x, text, _ in row)

    lines = _text(build_screen(rings, 120, 20, flagged_only=True))
    assert "1 blocked" in lines[0]
    assert any("FLAGGED CALLS" in line for line in lines)
    assert not any("pytest -q" in line for line in lines)
    assert _text(build_screen([], 100, 12))[0].endswith(
        "0 sessions · 0 calls · 0 flagged · 0 blocked"
    )
