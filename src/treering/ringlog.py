from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import uuid
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

GENESIS = "0" * 64
TS = "ts"
RUN_ID = "run_id"
KEY_SUFFIX = ".key"
# Ends a line an interrupted write cut short. The log may be append-only, so the cut line stays.
TORN_MARK = "<torn>"
TAIL_BLOCK = 1 << 16


def _canonical(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def _digest(prev_hash: str, payload: dict[str, Any]) -> str:
    return hashlib.sha256((prev_hash + _canonical(payload)).encode()).hexdigest()


def _seal(key: bytes, ring_hash: str) -> str:
    return hmac.new(key, ring_hash.encode(), "sha256").hexdigest()


def _sealed_with(key: bytes, ring: Ring) -> bool:
    return ring.seal is not None and hmac.compare_digest(ring.seal, _seal(key, ring.hash))


def _ratchet(key: bytes) -> bytes:
    return hashlib.sha256(key).digest()


_last_now: datetime | None = None


def now_iso() -> str:
    """The current time, strictly later than any earlier call in this process.

    Windows clocks on Python 3.11 and 3.12 tick every few milliseconds, so rings written
    back to back would share a timestamp and lose their order when calls are grouped
    into turns by time.
    """
    global _last_now
    now = datetime.now(UTC)
    if _last_now is not None and now <= _last_now:
        now = _last_now + timedelta(microseconds=1)
    _last_now = now
    return now.isoformat(timespec="microseconds")


def new_run_id() -> str:
    return uuid.uuid4().hex[:12]


def generate_root_key() -> bytes:
    return secrets.token_bytes(32)


def key_file_for(log_path: str | Path) -> Path:
    return Path(str(log_path) + KEY_SUFFIX)


def _write_key_file(path: Path, seq: int, key: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"seq": seq, "key": key.hex()}, f)
    os.replace(tmp, path)


def _read_key_file(path: Path) -> tuple[int, bytes]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return int(data["seq"]), bytes.fromhex(data["key"])


def init_key_file(log_path: str | Path, root_key: bytes) -> Path:
    key_path = key_file_for(log_path)
    if key_path.exists():
        raise ValueError(f"{key_path} already exists")
    log = Path(log_path)
    if log.exists() and log.stat().st_size > 0:
        raise ValueError(f"{log_path} already has rings; sealing must start at ring 0")
    _write_key_file(key_path, 0, root_key)
    return key_path


@dataclass(frozen=True)
class Ring:
    seq: int
    prev_hash: str
    hash: str
    payload: dict[str, Any]
    seal: str | None = None

    @property
    def ts(self) -> str:
        return str(self.payload.get(TS, ""))

    @property
    def run_id(self) -> str | None:
        v = self.payload.get(RUN_ID)
        return None if v is None else str(v)

    @property
    def module(self) -> str:
        return str(self.payload.get("module", ""))

    @property
    def action(self) -> str:
        return str(self.payload.get("action", ""))


@dataclass(frozen=True)
class RunSummary:
    run_id: str | None
    started: str
    query: str
    rings: int
    blocked: bool


@dataclass(frozen=True)
class Anchor:
    seq: int
    hash: str
    ts: str


def load_anchors(path: str | Path) -> list[Anchor]:
    p = Path(path)
    if not p.exists():
        return []
    lines = p.read_text(encoding="utf-8").splitlines()
    return [Anchor(**json.loads(line)) for line in lines if line.strip()]


def append_anchor(path: str | Path, anchor: Anchor) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(asdict(anchor), sort_keys=True) + "\n")


class _Writer:
    """What it takes to add a ring: the ring before it, the key of the moment, the file."""

    def __init__(self, path: Path | None, key: bytes | None = None):
        self._path = path
        self._key = key
        self._key_path: Path | None = None
        self._line_end = ""  # what the file's last line still needs before the next ring

    def _head(self) -> tuple[int, Ring | None]:
        """The next ring's number and the ring it follows."""
        raise NotImplementedError

    def _grew(self, ring: Ring, line: str) -> None:
        raise NotImplementedError

    def _take_key(self) -> None:
        assert self._path is not None
        key_path = key_file_for(self._path)
        if not key_path.exists():
            return
        count, last = self._head()
        seq, stored = _read_key_file(key_path)
        if count == seq + 1 and last is not None and _sealed_with(stored, last):
            # The writer was stopped after it wrote a ring and before it moved the key on. The
            # ring's seal proves it: only the key still in the file could have made it.
            seq, stored = seq + 1, _ratchet(stored)
        if seq != count:
            raise ValueError(
                f"{self._path} has {count} rings but {key_path} expects "
                f"ring {seq}: log and key file are out of step"
            )
        self._key, self._key_path = stored, key_path

    def append(self, **payload: Any) -> Ring:
        payload.setdefault(TS, now_iso())
        seq, last = self._head()
        prev = last.hash if last else GENESIS
        ring_hash = _digest(prev, payload)
        seal = _seal(self._key, ring_hash) if self._key is not None else None
        ring = Ring(seq, prev, ring_hash, payload, seal)
        line = _canonical(asdict(ring))
        self._grew(ring, line)
        if self._path:
            with open(self._path, "a", encoding="utf-8") as f:
                f.write(self._line_end + line + "\n")
            self._line_end = ""
        if self._key is not None:
            self._key = _ratchet(self._key)
            if self._key_path:
                _write_key_file(self._key_path, seq + 1, self._key)
        return ring


class RingLog(_Writer):
    """The whole log in memory: for reading and verifying it."""

    def __init__(self, path: str | Path | None = None, *, key: bytes | None = None):
        super().__init__(Path(path) if path else None, key)
        self._rings: list[Ring] = []
        self.torn = 0  # lines an interrupted write cut short; they never became rings
        if self._path:
            self._load()
            self._take_key()

    def _head(self) -> tuple[int, Ring | None]:
        return len(self._rings), self._rings[-1] if self._rings else None

    def _grew(self, ring: Ring, line: str) -> None:
        self._rings.append(ring)

    def verify(self) -> tuple[bool, int | None]:
        prev = GENESIS
        for ring in self._rings:
            if ring.prev_hash != prev or ring.hash != _digest(prev, ring.payload):
                return False, ring.seq
            prev = ring.hash
        return True, None

    def verify_seals(self, root_key: bytes) -> tuple[bool, int | None]:
        key = root_key
        for ring in self._rings:
            if not _sealed_with(key, ring):
                return False, ring.seq
            key = _ratchet(key)
        return True, None

    def anchor(self) -> Anchor:
        if not self._rings:
            raise ValueError("cannot anchor an empty log")
        last = self._rings[-1]
        return Anchor(last.seq, last.hash, now_iso())

    def check_anchors(self, anchors: list[Anchor]) -> list[tuple[Anchor, str]]:
        out: list[tuple[Anchor, str]] = []
        for a in anchors:
            if a.seq >= len(self._rings):
                out.append((a, "MISSING"))
            elif self._rings[a.seq].hash != a.hash:
                out.append((a, "MISMATCH"))
            else:
                out.append((a, "ok"))
        return out

    def rings(self) -> list[Ring]:
        return list(self._rings)

    def tail(self, n: int | None = None, run_id: str | None = None) -> list[Ring]:
        rings = self._rings
        if run_id is not None:
            rings = [r for r in rings if r.run_id is not None and r.run_id.startswith(run_id)]
        return list(rings[-n:]) if n else list(rings)

    def runs(self) -> list[RunSummary]:
        order: list[str | None] = []
        groups: dict[str | None, list[Ring]] = {}
        for r in self._rings:
            if r.run_id not in groups:
                order.append(r.run_id)
                groups[r.run_id] = []
            groups[r.run_id].append(r)
        out: list[RunSummary] = []
        for rid in order:
            rs = groups[rid]
            query = next((str(r.payload["query"]) for r in rs if "query" in r.payload), "")
            blocked = any(r.payload.get("status") == "blocked" for r in rs)
            out.append(RunSummary(rid, rs[0].ts, query, len(rs), blocked))
        return out

    def __len__(self) -> int:
        return len(self._rings)

    def _load(self) -> None:
        assert self._path is not None
        if not self._path.exists():
            return
        with open(self._path, encoding="utf-8", errors="replace") as f:
            for n, line in enumerate(f, 1):
                if not line.strip():
                    continue
                if line.endswith(TORN_MARK + "\n"):
                    self.torn += 1
                    continue
                whole = line.endswith("\n")
                try:
                    self._rings.append(Ring(**json.loads(line)))
                    self._line_end = "" if whole else "\n"
                except (ValueError, TypeError) as e:
                    if not whole:  # only the last line can lack its newline
                        self.torn += 1
                        self._line_end = TORN_MARK + "\n"
                        continue
                    raise ValueError(f"{self._path}: line {n} is not a valid ring") from e


def _lines_from_end(path: Path) -> Iterator[bytes]:
    """The file's lines, last one first, without their newlines. The first one is whatever
    follows the last newline: empty when the file ends as it should."""
    with open(path, "rb") as f:
        pos = f.seek(0, os.SEEK_END)
        rest = b""
        while pos:
            step = min(TAIL_BLOCK, pos)
            pos -= step
            f.seek(pos)
            rest, *lines = (f.read(step) + rest).split(b"\n")
            yield from reversed(lines)
        yield rest


def _parse(line: bytes) -> Ring:
    return Ring(**json.loads(line.decode("utf-8", errors="replace")))


def rings_since(path: str | Path, ts: str, most: int = 0) -> list[Ring]:
    """The rings from the time `ts` on, or the last `most` of them, oldest first. It reads from
    the end of the log and passes over lines that are no ring: this is for looking at recent
    work, not for verifying."""
    out: list[Ring] = []
    for line in _lines_from_end(Path(path)):
        try:
            ring = _parse(line)
        except (ValueError, TypeError):
            continue
        if ring.ts < ts:
            break
        out.append(ring)
        if len(out) == most:
            break
    return out[::-1]


class LogTail(_Writer):
    """The end of a log file: enough to add a ring, at a cost that does not grow with the log.

    It reads backwards from the end and only as far as it is asked to look, so it does not
    notice damage further up. That is `RingLog.verify`'s job.
    """

    def __init__(self, path: str | Path):
        self._file = Path(path)
        super().__init__(self._file)
        self._older = _lines_from_end(self._file) if self._file.exists() else iter(())
        self._seen: list[bytes] = []  # ring lines read so far, newest first
        self._last = self._find_last()
        self._take_key()

    def _head(self) -> tuple[int, Ring | None]:
        return (self._last.seq + 1, self._last) if self._last else (0, None)

    def _grew(self, ring: Ring, line: str) -> None:
        self._last = ring
        self._seen.insert(0, line.encode())

    def _find_last(self) -> Ring | None:
        cut = next(self._older, b"")  # not empty: the last line lacks its newline
        if cut.strip():
            try:
                ring = _parse(cut)
            except (ValueError, TypeError):
                self._line_end = TORN_MARK + "\n"
            else:
                self._line_end = "\n"
                self._seen.append(cut)
                return ring
        line = self._next_line()
        if line is None:
            return None
        try:
            return _parse(line)
        except (ValueError, TypeError) as e:
            raise ValueError(f"{self._file}: the last line is not a valid ring") from e

    def _next_line(self) -> bytes | None:
        for raw in self._older:
            line = raw.strip()
            if line and not line.endswith(TORN_MARK.encode()):
                self._seen.append(line)
                return line
        return None

    def recent(self, n: int, *having: str) -> Iterator[Ring]:
        """The last `n` rings, newest first. With `having`, only those whose line holds one of
        these texts; the others are passed over without being parsed."""
        wanted = [text.encode() for text in having]
        for i in range(n):
            line = self._seen[i] if i < len(self._seen) else self._next_line()
            if line is None:
                return
            if wanted and not any(text in line for text in wanted):
                continue
            try:
                yield _parse(line)
            except (ValueError, TypeError):
                continue
