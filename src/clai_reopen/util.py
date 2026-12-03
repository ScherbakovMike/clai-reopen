"""Small formatting / parsing helpers."""

from __future__ import annotations

import datetime as dt


def as_int(value: object, default: int = 0) -> int:
    """int() for values read from other programs' files: anything unusable gives `default`."""
    if isinstance(value, bool):
        return default
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default


def fmt_time(ms: int, now_ms: int | None = None) -> str:
    if not ms:
        return "-"
    try:
        t = dt.datetime.fromtimestamp(ms / 1000)
        n = dt.datetime.fromtimestamp(now_ms / 1000) if now_ms is not None else None
    except (OverflowError, OSError, ValueError):  # out of range for the platform (e.g. negative on Windows)
        return "-"
    if n is not None:
        if t.date() == n.date():
            return t.strftime("%H:%M")
        if (n.date() - t.date()).days == 1:
            return "yesterday " + t.strftime("%H:%M")
        if t.year == n.year:
            return t.strftime("%d %b %H:%M")
    return t.strftime("%Y-%m-%d %H:%M")


def fmt_delta(ms: int) -> str:
    s = max(0, ms // 1000)
    if s < 90:
        return f"{s}s"
    m = s // 60
    if m < 60:
        return f"{m} min"
    h = m // 60
    if h < 48:
        return f"{h} h"
    return f"{h // 24} days"
