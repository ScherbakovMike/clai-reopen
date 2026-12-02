"""<claude_dir>/history.jsonl: one line per prompt ({display, timestamp, project, sessionId}).

Used only as a fallback for the cwd / title of sessions whose transcript lacks them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from claude_reopen.model import is_session_id

TAIL_BYTES = 4 * 1024 * 1024


@dataclass
class HistoryInfo:
    project: str
    last_prompt: str
    last_at_ms: int


def read_history(claude_dir: Path, tail_bytes: int = TAIL_BYTES) -> dict[str, HistoryInfo]:
    p = claude_dir / "history.jsonl"
    out: dict[str, HistoryInfo] = {}
    try:
        size = p.stat().st_size
        with open(p, "rb") as f:
            start = max(0, size - tail_bytes)
            f.seek(start)
            data = f.read()
    except OSError:
        return out
    lines = data.split(b"\n")
    if start > 0 and lines:
        lines = lines[1:]  # first line is probably partial
    for line in lines:
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        sid = rec.get("sessionId")
        if not is_session_id(sid):
            continue
        ts = rec.get("timestamp") or 0
        prev = out.get(sid)
        if prev is None or ts >= prev.last_at_ms:
            out[sid] = HistoryInfo(str(rec.get("project") or ""), str(rec.get("display") or ""), int(ts))
    return out
