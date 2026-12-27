import dataclasses

from treering import ringlog
from treering.ringlog import GENESIS, LogTail, RingLog


def test_chain_links_and_verifies():
    log = RingLog()
    a = log.append(module="planner", action="plan")
    b = log.append(module="reader", action="tool:read_drive")
    assert a.prev_hash == GENESIS
    assert b.prev_hash == a.hash
    assert log.verify() == (True, None)


def test_editing_a_past_ring_breaks_the_chain():
    log = RingLog()
    log.append(module="planner", action="plan")
    log.append(module="sender", action="tool:send_email", to="bob@corp.com")
    log.append(module="sender", action="done")
    tampered = dataclasses.replace(log._rings[1], payload={**log._rings[1].payload, "to": "x"})
    log._rings[1] = tampered
    ok, bad = log.verify()
    assert not ok and bad == 1


def test_deleting_a_ring_breaks_the_chain():
    log = RingLog()
    for i in range(3):
        log.append(action=f"s{i}")
    del log._rings[1]
    ok, bad = log.verify()
    assert not ok and bad == 2


def test_persists_and_reloads(tmp_path):
    path = tmp_path / "rings.jsonl"
    log = RingLog(path)
    log.append(action="a")
    log.append(action="b")
    reloaded = RingLog(path)
    assert len(reloaded) == 2
    assert reloaded.verify() == (True, None)
    assert reloaded.rings()[1].prev_hash == log.rings()[0].hash


def test_timestamps_stay_in_order_on_a_coarse_clock(monkeypatch):
    """Windows clocks on Python 3.11/3.12 tick every few ms; rings must still be ordered."""
    from datetime import UTC, datetime

    frozen = datetime(2026, 12, 7, tzinfo=UTC)

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen

    monkeypatch.setattr(ringlog, "datetime", Frozen)
    monkeypatch.setattr(ringlog, "_last_now", None)
    stamps = [ringlog.now_iso() for _ in range(3)]
    assert stamps == sorted(set(stamps)) and len(set(stamps)) == 3


def _fill(path, n, **extra):
    log = RingLog(path)
    for i in range(n):
        log.append(action=f"a{i}", **extra)
    return log


def test_the_tail_adds_the_ring_the_whole_log_would(tmp_path, monkeypatch):
    monkeypatch.setattr(ringlog, "TAIL_BLOCK", 7)  # every line spans many blocks
    path = tmp_path / "rings.jsonl"
    whole = _fill(path, 5, note="한글")
    tail = LogTail(path)
    assert [r.action for r in tail.recent(3)] == ["a4", "a3", "a2"]
    tail.append(action="next")
    assert [r.action for r in tail.recent(99)] == ["next", "a4", "a3", "a2", "a1", "a0"]
    log = RingLog(path)
    assert log.verify() == (True, None)
    assert log.rings()[:5] == whole.rings() and log.rings()[5].seq == 5


def test_the_tail_reads_an_empty_or_missing_log(tmp_path):
    path = tmp_path / "rings.jsonl"
    assert list(LogTail(path).recent(5)) == []
    path.write_text("")
    assert LogTail(path).append(action="a").prev_hash == GENESIS


def test_the_tail_reads_windows_line_ends(tmp_path):
    path = tmp_path / "rings.jsonl"
    _fill(path, 2)
    cut = b'{"hash": "ab' + ringlog.TORN_MARK.encode()
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n") + cut + b"\r\n\r\n")
    LogTail(path).append(action="next")
    log = RingLog(path)
    assert len(log) == 3 and log.torn == 1 and log.verify() == (True, None)


def test_adding_a_ring_does_not_read_the_whole_log(tmp_path, monkeypatch):
    path = tmp_path / "rings.jsonl"
    _fill(path, 300)
    parsed = []
    parse = ringlog._parse
    monkeypatch.setattr(ringlog, "TAIL_BLOCK", 256)
    monkeypatch.setattr(ringlog, "_parse", lambda line: parsed.append(line) or parse(line))
    tail = LogTail(path)
    tail.append(action="next")
    assert len(parsed) == 1
    assert next(tail._older).startswith(b"{")  # the rest of the file is still unread


def test_recent_can_pass_over_rings_without_a_text(tmp_path):
    path = tmp_path / "rings.jsonl"
    log = _fill(path, 3)
    log.append(action="marked", child_run="c")
    log.append(action="last")
    tail = LogTail(path)
    assert [r.action for r in tail.recent(5, '"child_run"')] == ["marked"]
    assert list(tail.recent(1, '"child_run"')) == []  # n counts the rings passed over too


def test_rings_since_a_time_reads_no_further_back(tmp_path, monkeypatch):
    path = tmp_path / "rings.jsonl"
    log = RingLog(path)
    for day in range(1, 29):
        log.append(action=f"d{day}", ts=f"2026-12-{day:02}T00:00:00+00:00")
    with open(path, "a") as f:
        f.write('{"cut')
    parsed = []
    parse = ringlog._parse
    monkeypatch.setattr(ringlog, "_parse", lambda line: parsed.append(line) or parse(line))
    found = ringlog.rings_since(path, "2026-12-26")
    assert [r.action for r in found] == ["d26", "d27", "d28"]
    assert len(parsed) == 5  # the cut line, the three rings and the one before them
    assert [r.action for r in ringlog.rings_since(path, "2026-12-26", most=2)] == ["d27", "d28"]
