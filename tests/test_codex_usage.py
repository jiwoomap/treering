import json
import stat
import sys

import pytest

from treering import codex_usage
from treering.cli import main
from treering.codex_usage import fetch, reported_usd, set_on, usage_file
from treering.hook import run_hook
from treering.ringlog import RingLog
from treering.summary import summarize

RUN = "01a2ac2e-0000-7000-8000-000000000001"
SERVER = """#!{python}
import json, sys
for line in sys.stdin:
    ask = json.loads(line)
    if ask["method"] == "initialized":
        continue
    print("not json")
    print(json.dumps({{"method": "some/notification"}}))
    result = {{}}
    if ask["method"] == "account/usage/read":
        thread = ask["params"]["threadId"]
        usage = {{"nativeUsageUsdMicros": {micros}, "groups": [{{"totalTokens": 1050}}]}}
        result = {{"threadUsage": usage if thread == "{run}" else None}}
    print(json.dumps({{"id": ask["id"], "result": result}}), flush=True)
"""


@pytest.fixture(autouse=True)
def own_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))


@pytest.fixture
def later(monkeypatch):
    asked = []
    monkeypatch.setenv("TREERING_CODEX_BIN", sys.executable)
    monkeypatch.setattr(codex_usage, "_fetch_later", asked.append)
    return asked


def server(tmp_path, monkeypatch, micros):
    path = tmp_path / "codex"
    path.write_text(SERVER.format(python=sys.executable, micros=micros, run=RUN))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("TREERING_CODEX_BIN", str(path))


def test_nothing_is_asked_when_off_or_without_codex(monkeypatch, later):
    set_on(False)
    assert reported_usd({RUN: 1050}) == {}
    set_on(True)
    monkeypatch.setenv("TREERING_CODEX_BIN", "no-such-codex")
    assert reported_usd({RUN: 1050}) == {}
    assert later == []


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in for Codex is a script")
def test_the_accounts_amount_is_used_once_it_covers_the_same_tokens(tmp_path, monkeypatch, later):
    server(tmp_path, monkeypatch, 451_833)
    assert reported_usd({RUN: 1050}) == {}
    assert later == [[RUN]]
    assert fetch([RUN, "unknown"]) == 1
    assert reported_usd({RUN: 1050}) == {RUN: 0.451833}
    assert len(later) == 1
    assert reported_usd({RUN: 2000}) == {}  # the conversation went on
    set_on(False)
    assert reported_usd({RUN: 1050}) == {}
    assert "threads" not in json.loads(usage_file().read_text())


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in for Codex is a script")
@pytest.mark.parametrize("micros", [None, 0])
def test_a_plan_without_dollar_amounts_stays_estimated(tmp_path, monkeypatch, micros):
    server(tmp_path, monkeypatch, micros)
    assert fetch([RUN]) == 0


def test_a_missing_codex_is_not_an_error(tmp_path, monkeypatch):
    monkeypatch.setenv("TREERING_CODEX_BIN", str(tmp_path / "none"))
    assert fetch([RUN]) == 0


def test_an_unanswered_thread_is_asked_less_and_less_then_left(monkeypatch, later):
    now = [1_000_000.0]
    monkeypatch.setattr(codex_usage.time, "time", lambda: now[0])
    for _ in range(500):
        reported_usd({RUN: 1050})
        now[0] += 30
    assert len(later) == codex_usage.MAX_TRIES
    reported_usd({RUN: 1051})
    assert len(later) == codex_usage.MAX_TRIES + 1


@pytest.mark.parametrize("plan", ["ent26", None])
def test_session_shows_the_accounts_amount(tmp_path, monkeypatch, later, plan):
    monkeypatch.setenv("TREERING_CODEX_DIR", str(tmp_path / "codex-home"))
    folder = tmp_path / "codex-home" / "sessions" / "2099" / "01" / "01"
    folder.mkdir(parents=True)
    usage = {"input_tokens": 1000, "cached_input_tokens": 0, "output_tokens": 50}
    record = {"thread_id": RUN, "model": "gpt-6.2-sol", "usage": usage}
    lines = [
        ("session_meta", {"id": RUN, "session_id": RUN}),
        ("token_usage_record", record),
        ("event_msg", {"type": "token_count", "rate_limits": {"plan_type": plan}}),
    ]
    stamp = "2099-01-01T00:00:00.000Z"
    text = "".join(
        json.dumps({"timestamp": stamp, "type": kind, "payload": body}) + "\n"
        for kind, body in lines
    )
    (folder / f"rollout-2099-01-01T00-00-00-{RUN}.jsonl").write_text(text)
    log = tmp_path / "rings.jsonl"
    event = {"hook_event_name": "UserPromptSubmit", "session_id": RUN, "turn_id": "t"}
    run_hook(event | {"prompt": "hi", "cwd": "/w"}, log, module="codex")

    def shown():
        session = summarize(RingLog(log).rings(), days=0)[0]
        return session["cost_text"], session["requests"][0]["cost_text"], session["cost"]

    assert shown()[2]["exact"] is False
    assert later == ([[RUN]] if plan else [])
    codex_usage.save_state(usage_file(), {"threads": {RUN: {"usd": 0.45, "tokens": 1050}}})
    session, request, cost = shown()
    if not plan:
        assert not cost["exact"]
        return
    assert (session, request) == ("$0.45", "~$0.45")
    assert cost["exact"] and cost["note"] == "as reported by your Codex account"


def test_switch(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TREERING_CODEX_BIN", sys.executable)
    assert main(["codex-usage"]) == 0
    assert "codex-usage on" in capsys.readouterr().out
    assert main(["codex-usage", "--off"]) == 0
    assert not codex_usage.is_on()
    assert main(["codex-usage", "--on"]) == 0
    assert codex_usage.is_on()
