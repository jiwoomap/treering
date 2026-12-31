from treering.hook import run_hook
from treering.policy import DEFAULT_RULES
from treering.ringlog import RingLog
from treering.tui import UiState, _disp_width, build_screen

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


def _rich_rings(tmp_path):
    log_path = tmp_path / "rings.jsonl"
    run_hook(
        {
            "hook_event_name": "beforeSubmitPrompt",
            "conversation_id": "conv-1",
            "prompt": "커서 UI처럼 터미널 대시보드를 깔끔하게 바꿔줘",
            "model": "gemini-4-neon",
            "cwd": CWD,
        },
        log_path,
    )
    run_hook(
        {
            "hook_event_name": "subagentStart",
            "conversation_id": "child-1",
            "parent_conversation_id": "conv-1",
            "subagent_id": "sub-1",
            "subagent_type": "explore",
            "task": "find tui layout",
            "subagent_model": "gemini-4-argon",
            "cwd": CWD,
        },
        log_path,
    )
    run_hook(
        {
            "hook_event_name": "preToolUse",
            "conversation_id": "child-1",
            "parent_conversation_id": "conv-1",
            "tool_name": "Read",
            "tool_input": {"file_path": ".env"},
            "tool_use_id": "t1",
            "model": "gemini-4-argon",
            "cwd": CWD,
        },
        log_path,
        rules=DEFAULT_RULES,
        observe=True,
        home=HOME,
    )
    run_hook(
        {
            "hook_event_name": "subagentStop",
            "parent_conversation_id": "conv-1",
            "child_conversation_id": "child-1",
            "subagent_type": "explore",
            "cwd": CWD,
        },
        log_path,
    )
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
        assert len(rows) == height
        assert all(x + _disp_width(text) <= width for row in rows for x, text, _ in row)

    lines = _text(build_screen(rings, 120, 20, flagged_only=True))
    assert "1 blocked" in lines[0]
    assert any("FLAGGED CALLS" in line for line in lines)
    assert not any("pytest -q" in line for line in lines)
    assert _text(build_screen([], 100, 12))[0].endswith(
        "0 sessions · 0 calls · 0 flagged · 0 blocked"
    )


def test_graph_files_live_inspector_and_folding(tmp_path):
    rings = _rich_rings(tmp_path)
    state = UiState(tab="graph", cursor=2)
    rows = build_screen(rings, width=120, height=24, state=state)
    assert all(x + _disp_width(text) <= 120 for row in rows for x, text, _ in row)
    rendered = "\n".join(_text(rows))
    assert "1 Graph" in rendered and "2 Files" in rendered and "3 Flagged(1)" in rendered
    assert "├─╮" in rendered and "├─╯" in rendered
    assert "INSPECTOR" in rendered and "커서 UI처럼" in rendered

    state.open_sessions["conv-1"] = False
    folded = "\n".join(_text(build_screen(rings, width=120, height=24, state=state)))
    assert "▸" in folded and "├─╮" not in folded

    state.open_sessions["conv-1"] = True
    state.switch_tab("files")
    files_text = "\n".join(_text(build_screen(rings, width=120, height=24, state=state)))
    assert "FILES READ AND EDITED" in files_text and "1 file · 1 req" in files_text
    assert ".env" in files_text and "read 1×" in files_text

    state.switch_tab("live")
    live_text = "\n".join(_text(build_screen(rings, width=120, height=24, state=state)))
    assert "LIVE STREAM" in live_text and "⚠ dotenv" in live_text

    state.show_inspector = False
    no_insp = "\n".join(_text(build_screen(rings, width=120, height=24, state=state)))
    assert "INSPECTOR" not in no_insp


def test_ui_without_curses_falls_back_to_the_live_feed(tmp_path, monkeypatch, capsys):
    import sys

    from treering import cli, watch

    followed = []
    monkeypatch.setitem(sys.modules, "treering.tui", None)
    monkeypatch.setattr(watch, "follow", lambda *args, **kwargs: followed.append(args))
    log = tmp_path / "rings.jsonl"
    assert cli.main(["ui", str(log)]) == 0
    assert followed == [(log, False, 10)]
    assert "could not open a full screen" in capsys.readouterr().err
