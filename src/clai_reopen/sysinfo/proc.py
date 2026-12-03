"""Is the process behind a registry entry still the same, still-running Claude?"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Iterable

from clai_reopen.model import RegistryEntry
from clai_reopen.sysinfo import winapi

# A registry entry is written within a few seconds of process creation.
START_TOLERANCE_MS = 120_000
FILETIME_TOLERANCE = 2 * 10_000_000  # 2 s in 100ns units


def clk_tck() -> int:
    """Clock ticks per second for /proc times (os.sysconf does not exist on Windows)."""
    sysconf = getattr(os, "sysconf", None)
    if sysconf is None:
        return 100
    try:
        return int(sysconf("SC_CLK_TCK")) or 100
    except (ValueError, OSError):
        return 100


def _read_text(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def stat_starttime_ticks(stat_text: str) -> int | None:
    """Field 22 (starttime) of /proc/<pid>/stat. The comm field may contain spaces/parens."""
    try:
        rest = stat_text[stat_text.rindex(")") + 2 :].split()
        return int(rest[19])  # fields 3.. -> index 0 is field 3, so field 22 is index 19
    except (ValueError, IndexError):
        return None


def proc_btime(stat_text: str) -> int | None:
    for line in stat_text.splitlines():
        if line.startswith("btime "):
            try:
                return int(line.split()[1])
            except (ValueError, IndexError):
                return None
    return None


def linux_match(entry: RegistryEntry, start_ticks: int | None, btime: int | None, clk_tck: int,
                cmdline: str) -> bool:
    """Decide liveness from /proc data (used both locally and for WSL probes)."""
    if start_ticks is None:
        return False
    if cmdline and "claude" not in cmdline.lower():
        return False
    if entry.proc_start and entry.proc_start.isdigit():
        # Probably starttime ticks: compare exactly when the magnitude fits.
        ps = int(entry.proc_start)
        if ps < 10**12:
            return abs(ps - start_ticks) <= clk_tck  # within 1 s
    if btime is None or not entry.started_at:
        return True  # can't disprove
    start_ms = btime * 1000 + start_ticks * 1000 // max(clk_tck, 1)
    return abs(start_ms - entry.started_at) <= START_TOLERANCE_MS


def _windows_alive(entry: RegistryEntry, epoch_ms: int) -> bool:
    ft = winapi.process_creation_filetime(entry.pid)
    if ft is None:
        return False
    if ft == -1:
        return entry.started_at >= epoch_ms
    if entry.proc_start and entry.proc_start.isdigit():
        return abs(ft - int(entry.proc_start)) <= FILETIME_TOLERANCE
    created_ms = winapi.filetime_to_unix_ms(ft)
    return abs(created_ms - entry.started_at) <= START_TOLERANCE_MS


def _linux_alive(entry: RegistryEntry) -> bool:
    try:
        stat = _read_text(f"/proc/{entry.pid}/stat")
    except OSError:
        return False
    try:
        with open(f"/proc/{entry.pid}/cmdline", "rb") as f:
            cmdline = f.read().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        cmdline = ""
    try:
        btime = proc_btime(_read_text("/proc/stat"))
    except OSError:
        btime = None
    return linux_match(entry, stat_starttime_ticks(stat), btime, clk_tck(), cmdline)


def parse_etime(etime: str) -> int | None:
    """ps etime "[[dd-]hh:]mm:ss" -> seconds."""
    etime = etime.strip()
    if not etime:
        return None
    days = 0
    if "-" in etime:
        d, etime = etime.split("-", 1)
        if not d.isdigit():
            return None
        days = int(d)
    try:
        parts = [int(p) for p in etime.split(":")]
    except ValueError:
        return None
    while len(parts) < 3:
        parts.insert(0, 0)
    h, m, s = parts[-3:]
    return days * 86400 + h * 3600 + m * 60 + s


def _macos_alive_many(entries: list[RegistryEntry]) -> dict[int, bool]:
    out = {e.pid: False for e in entries}
    pids = [str(e.pid) for e in entries if e.pid > 0]
    if not pids:
        return out
    try:
        res = subprocess.run(["ps", "-o", "pid=,etime=,command=", "-p", ",".join(pids)],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return {}  # can't tell: the scan drops these entries rather than call running sessions dead
    now = time.time()
    rows = {}
    for line in res.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit():
            rows[int(parts[0])] = (parts[1], parts[2] if len(parts) > 2 else "")
    for e in entries:
        row = rows.get(e.pid)
        if not row:
            continue
        secs = parse_etime(row[0])
        if "claude" not in row[1].lower():
            continue
        if secs is None or not e.started_at:
            out[e.pid] = True
            continue
        start_ms = int((now - secs) * 1000)
        out[e.pid] = abs(start_ms - e.started_at) <= START_TOLERANCE_MS
    return out


def local_liveness(entries: Iterable[RegistryEntry], epoch_ms: int) -> dict[int, bool]:
    entries = list(entries)
    if sys.platform == "win32":
        return {e.pid: _windows_alive(e, epoch_ms) for e in entries}
    if sys.platform == "darwin":
        return _macos_alive_many(entries)
    return {e.pid: _linux_alive(e) for e in entries}
