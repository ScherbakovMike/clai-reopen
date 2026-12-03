"""Events written by the optional tracking hook: <home>/.clai-reopen/events/<ms>-<pid>.json.

Each file holds the raw JSON Claude Code passed to the SessionStart / SessionEnd hook on stdin.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from clai_reopen.model import HookEvent, is_session_id
from clai_reopen.paths import EVENTS_SUBDIR

MAX_AGE_MS = 30 * 24 * 3600 * 1000


def events_dir(home: Path) -> Path:
    return home / EVENTS_SUBDIR


def _time_from_name(name: str) -> int | None:
    head = name.split("-", 1)[0].split(".", 1)[0]
    if not head.isdigit():
        return None
    v = int(head)
    return v * 1000 if v < 10**11 else v  # seconds or milliseconds


def read_events(home: Path, now_ms: int | None = None, prune: bool = False) -> list[HookEvent]:
    d = events_dir(home)
    out: list[HookEvent] = []
    try:
        entries = list(os.scandir(d))
    except OSError:
        return out
    for de in entries:
        if not de.name.endswith(".json"):
            continue
        at = _time_from_name(de.name)
        if at is None:
            try:
                at = int(de.stat().st_mtime * 1000)
            except OSError:
                continue
        if prune and now_ms is not None and now_ms - at > MAX_AGE_MS:
            try:
                os.remove(de.path)
            except OSError:
                pass
            continue
        try:
            raw = Path(de.path).read_bytes().decode("utf-8-sig", "replace")
            data = json.loads(raw)
        except (OSError, ValueError, RecursionError):  # e.g. a file the hook is still writing
            continue
        if not isinstance(data, dict):
            continue
        sid = data.get("session_id")
        ev = data.get("hook_event_name")
        if not is_session_id(sid) or ev not in ("SessionStart", "SessionEnd"):
            continue
        out.append(
            HookEvent(
                session_id=sid,
                event=ev,
                at_ms=at,
                reason=str(data.get("reason") or ""),
                source=str(data.get("source") or ""),
                cwd=str(data.get("cwd") or ""),
            )
        )
    # Second-resolution timestamps (BSD date) can tie: a start precedes an end of the same session.
    out.sort(key=lambda e: (e.at_ms, 0 if e.event == "SessionStart" else 1))
    return out


def last_event_per_session(events: list[HookEvent]) -> dict[str, HookEvent]:
    last: dict[str, HookEvent] = {}
    for e in events:  # sorted ascending
        last[e.session_id] = e
    return last
