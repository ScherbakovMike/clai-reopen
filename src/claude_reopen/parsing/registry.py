"""Claude Code's live-session registry: <claude_dir>/sessions/<pid>.json.

Undocumented and version-dependent, so every field is optional and parse errors are ignored.
"""

from __future__ import annotations

import json
from pathlib import Path

from claude_reopen.model import RegistryEntry, is_session_id


def _int(v, default=0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def parse_entry(data: dict, path: Path | None = None) -> RegistryEntry | None:
    sid = data.get("sessionId")
    if not is_session_id(sid):
        return None
    pid = _int(data.get("pid"), -1)
    if pid <= 0 and path is not None:
        pid = _int(path.stem.split(".")[0], -1)
    proc_start = data.get("procStart")
    return RegistryEntry(
        pid=pid,
        session_id=sid,
        cwd=str(data.get("cwd") or ""),
        started_at=_int(data.get("startedAt")),
        updated_at=_int(data.get("updatedAt") or data.get("statusUpdatedAt") or data.get("startedAt")),
        proc_start=str(proc_start) if proc_start not in (None, "") else None,
        version=str(data.get("version") or ""),
        kind=str(data.get("kind") or "interactive"),
        entrypoint=str(data.get("entrypoint") or "cli"),
        name=str(data.get("name") or ""),
        name_source=str(data.get("nameSource") or ""),
        status=str(data.get("status") or ""),
        path=path,
    )


def read_registry(claude_dir: Path) -> list[RegistryEntry]:
    d = claude_dir / "sessions"
    out: list[RegistryEntry] = []
    try:
        files = list(d.glob("*.json"))
    except OSError:
        return out
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            e = parse_entry(data, f)
            if e is not None:
                out.append(e)
    return out


def entry_to_snapshot(e: RegistryEntry) -> dict:
    """The subset of a registry entry we persist in our own snapshots."""
    return {
        "pid": e.pid,
        "cwd": e.cwd,
        "startedAt": e.started_at,
        "updatedAt": e.updated_at,
        "procStart": e.proc_start,
        "kind": e.kind,
        "entrypoint": e.entrypoint,
        "name": e.name,
        "status": e.status,
    }
