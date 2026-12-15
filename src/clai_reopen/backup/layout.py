"""The backup folder:

    <chosen folder>/clai-reopen-backups/
      README.txt
      machines/<machine>/              only the PC with that machine id writes here
        machine.json                   name, OS, user, app version, last backup, the password's check value
        index.json | index.json.enc    one entry per session (title, folder, versions); encrypted with a password
        sessions/<env>/<tool>/<session id>/<UTC time>.zip | .zip.enc

Each PC writes only to its own folder, so two PCs syncing the same cloud folder never write the same file.
A sync client's conflict copies ("index (1).json", "index-DESKTOP-1.json") and half-written files
(*.partial) are ignored when reading.
"""

from __future__ import annotations

import json
import os
import re
import socket
import sys
import time
import uuid
from pathlib import Path

from clai_reopen import __version__

ROOT_NAME = "clai-reopen-backups"
MACHINES = "machines"
SESSIONS = "sessions"
MACHINE_FILE = "machine.json"
INDEX_FILE = "index.json"
ENC_SUFFIX = ".enc"
PARTIAL_SUFFIX = ".partial"
FORMAT = 1

README = """\
These are clai-reopen backups of AI CLI sessions (Claude Code, Codex, Antigravity).

Each computer writes to its own folder under machines/. Every session is a zip file with its files exactly
as the CLI wrote them (no passwords or sign-in files). With a password set in clai-reopen, the files end in
.enc and can only be opened with that password.

To restore them on another computer: install clai-reopen (https://github.com/ScherbakovMike/clai-reopen),
choose this folder in Settings > Backup, and open the Backups view. Or from a terminal:
    clai-reopen backups --folder "<this folder's parent>"
    clai-reopen restore <session id> --folder "<this folder's parent>"
"""

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def slug(text: str, limit: int = 60) -> str:
    """A file-name-safe form of an env id or host name ('wsl:Ubuntu:alice' -> 'wsl-Ubuntu-alice')."""
    s = _SAFE.sub("-", text).strip("-.") or "x"
    return s[:limit]


def root(folder: Path) -> Path:
    return folder / ROOT_NAME


def machines_dir(folder: Path) -> Path:
    return root(folder) / MACHINES


def machine_dir(folder: Path, machine_id: str) -> Path:
    return machines_dir(folder) / machine_id


def session_dir(env_id: str, tool: str, session_id: str) -> str:
    """Relative to the machine folder, with '/' separators (stored in the index as is)."""
    return f"{SESSIONS}/{slug(env_id)}/{tool}/{session_id}"


def stamp(now: float | None = None) -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(time.time() if now is None else now))


def is_conflict_copy(name: str) -> bool:
    """Sync clients' copies of a file two places changed: 'index (1).json', 'index-DESKTOP-1.json',
    'index (conflicted copy 2026-01-02).json', 'index.json.partial'."""
    if name.endswith(PARTIAL_SUFFIX) or name.startswith((".~", "~$")):
        return True
    return bool(re.search(r" \(\d+\)|\(conflicted copy|conflict", name, re.IGNORECASE))


def new_machine_id() -> str:
    return f"{slug(socket.gethostname().lower(), 40)}-{uuid.uuid4().hex[:8]}"


def machine_info(machine_id: str) -> dict:
    import getpass

    try:
        user = getpass.getuser()
    except Exception:  # no user name (some containers)
        user = ""
    system = "windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "linux"
    return {"format": FORMAT, "id": machine_id, "name": socket.gethostname(), "os": system, "user": user,
            "app": f"clai-reopen {__version__}"}


def write_atomic(path: Path, data: bytes) -> None:
    """Write next to the target, then rename over it: a reader (or a sync client) sees the old file or the
    new one, never half of one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}{PARTIAL_SUFFIX}")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def ensure_root(folder: Path) -> Path:
    r = root(folder)
    r.mkdir(parents=True, exist_ok=True)
    readme = r / "README.txt"
    if not readme.exists():
        try:
            readme.write_text(README, encoding="utf-8")
        except OSError:
            pass
    return r


def list_machine_dirs(folder: Path) -> list[Path]:
    try:
        return sorted(p for p in machines_dir(folder).iterdir()
                      if p.is_dir() and not is_conflict_copy(p.name) and not p.name.startswith("."))
    except OSError:
        return []
