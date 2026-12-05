"""`treering protect`: make the ring log append-only so it cannot be deleted or rewritten."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

SUDO_HINT = 'sudo "$(which treering)" protect'
LEVELS = {
    "user": "protected (user level): the log can grow but not be deleted, renamed or rewritten",
    "system": "protected (system level): only an administrator can lift this",
    "off": "not protected: the log can be deleted",
    "unsupported": "not protected: this system has no append-only file attribute",
}


class ProtectError(Exception):
    pass


def invoking_user_home() -> Path:
    user = os.environ.get("SUDO_USER")
    if _is_root() and user:
        import pwd

        return Path(pwd.getpwnam(user).pw_dir)
    return Path.home()


def _is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def state(path: Path) -> str:
    if not path.exists():
        return "off"
    if hasattr(os, "chflags"):
        flags = os.stat(path).st_flags
        if flags & stat.SF_APPEND:
            return "system"
        return "user" if flags & stat.UF_APPEND else "off"
    if shutil.which("lsattr"):
        done = subprocess.run(["lsattr", str(path)], capture_output=True, text=True)
        attributes = done.stdout.split()[0] if done.stdout.split() else ""
        return "system" if "a" in attributes else "off"
    return "unsupported"


def _ensure_exists(path: Path) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    owner = os.environ.get("SUDO_UID")
    if _is_root() and owner:
        group = int(os.environ.get("SUDO_GID", owner))
        os.chown(path, int(owner), group)
        os.chown(path.parent, int(owner), group)


def protect(path: Path) -> list[str]:
    _ensure_exists(path)
    if hasattr(os, "chflags"):
        flag = stat.SF_APPEND if _is_root() else stat.UF_APPEND
        os.chflags(path, os.stat(path).st_flags | flag)
    elif shutil.which("chattr"):
        if not _is_root():
            raise ProtectError(f"on Linux this needs an administrator; run:  {SUDO_HINT}")
        subprocess.run(["chattr", "+a", str(path)], check=True)
    else:
        raise ProtectError(LEVELS["unsupported"])
    level = state(path)
    lines = [f"protect   {path}", f"          {LEVELS[level]}"]
    if level == "user":
        lines.append(
            "          the agent runs as you and could lift a user-level flag (the hook denies"
        )
        lines.append(f"          the attempt); for one it cannot lift, run:  {SUDO_HINT}")
    return lines


def unprotect(path: Path) -> list[str]:
    level = state(path)
    if level in ("off", "unsupported"):
        return [f"protect   {path}", f"          {LEVELS[level]}"]
    try:
        if hasattr(os, "chflags"):
            flags = os.stat(path).st_flags & ~(stat.UF_APPEND | stat.SF_APPEND)
            os.chflags(path, flags)
        else:
            subprocess.run(["chattr", "-a", str(path)], check=True)
    except (PermissionError, subprocess.CalledProcessError) as e:
        raise ProtectError(f"this is a system-level flag; run:  {SUDO_HINT} --off") from e
    return [f"protect   {path}", f"          {LEVELS['off']}"]
