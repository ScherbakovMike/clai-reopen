"""Small formatting / parsing helpers."""

from __future__ import annotations

import datetime as dt

from clai_reopen.i18n import _, day_month, ngettext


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
            return _("yesterday {time}").format(time=t.strftime("%H:%M"))
        if t.year == n.year:
            return f"{day_month(t.day, t.month)} {t:%H:%M}"
    return t.strftime("%Y-%m-%d %H:%M")


def fmt_delta(ms: int) -> str:
    """A duration like "45s", "12 min", "5 h", "3 days" (in the window's language)."""
    s = max(0, ms // 1000)
    if s < 90:
        return _("{n}s").format(n=s)
    m = s // 60
    if m < 60:
        return _("{n} min").format(n=m)
    h = m // 60
    if h < 48:
        return _("{n} h").format(n=h)
    return ngettext("{n} day", "{n} days", h // 24).format(n=h // 24)
