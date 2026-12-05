"""`treering seal`: a person turns sealing on with a passphrase; nothing secret is printed."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from treering.hook import _locked
from treering.ringlog import init_key_file, key_file_for

SEAL_SUFFIX = ".seal"
MIN_LENGTH = 10
SCRYPT = {"n": 2**14, "r": 8, "p": 1}
HUMAN_ONLY = """treering seal has to be run by a person, in a terminal window you opened yourself.
It asks for a passphrase the agent must never see, so it refuses to run from an agent or a script.

  1. open a terminal yourself (not the agent's chat or its shell)
  2. run:  treering seal
  3. type a passphrase when asked, and keep it where the agent cannot read it"""
Ask = Callable[[str], str]


class SealError(Exception):
    pass


def seal_file_for(log_path: str | Path) -> Path:
    return Path(str(log_path) + SEAL_SUFFIX)


def derive_root(passphrase: str, params: dict[str, Any]) -> bytes:
    return hashlib.scrypt(
        passphrase.encode("utf-8"),
        salt=bytes.fromhex(params["salt"]),
        n=params["n"],
        r=params["r"],
        p=params["p"],
        dklen=32,
    )


def root_from_passphrase(log_path: Path, ask: Ask) -> bytes | None:
    seal_file = seal_file_for(log_path)
    if not seal_file.exists():
        return None
    params = json.loads(seal_file.read_text(encoding="utf-8"))
    return derive_root(ask("Passphrase (hidden): "), params)


def seal(log_path: Path, ask: Ask) -> list[str]:
    if key_file_for(log_path).exists():
        raise SealError(f"{log_path} is already sealed; nothing was changed")
    passphrase = ask(f"Passphrase (hidden, at least {MIN_LENGTH} characters): ")
    if len(passphrase) < MIN_LENGTH:
        raise SealError(f"use at least {MIN_LENGTH} characters; nothing was changed")
    if ask("Again: ") != passphrase:
        raise SealError("the two entries differ; nothing was changed")

    params = {"kdf": "scrypt", "salt": secrets.token_hex(16), **SCRYPT}
    root = derive_root(passphrase, params)
    lines = []
    with _locked(log_path):
        if log_path.exists() and log_path.stat().st_size > 0:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            archive = log_path.with_name(f"{log_path.name}.unsealed-{stamp}")
            try:
                os.replace(log_path, archive)
            except PermissionError as e:
                raise SealError(
                    "the log is protected; run `treering protect --off` first; nothing was changed"
                ) from e
            lines.append(f"earlier unsealed rings kept in {archive}")
        init_key_file(log_path, root)
        seal_file_for(log_path).write_text(json.dumps(params) + "\n", encoding="utf-8")
    lines += [
        f"sealed    {log_path}: every new ring is sealed from now on",
        "          nothing secret was printed: the passphrase is the key, keep it from the agent",
        "          to check the record later run `treering verify` yourself; it asks for it",
    ]
    return lines
