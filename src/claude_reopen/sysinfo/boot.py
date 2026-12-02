"""Start of the current "epoch" (boot / logon / distro start), in ms since the Unix epoch.

Anything a session did before this moment belongs to the previous epoch, i.e. it was cut off by
the restart.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time

from claude_reopen.sysinfo import proc, winapi


def windows_epoch_ms() -> int:
    """Logon time of the current Windows session (winlogon.exe creation), boot time as fallback.

    GetTickCount64 alone is unreliable with Fast Startup, which hibernates the kernel on shutdown.
    """
    try:
        my_session = winapi.process_session_id(os.getpid())
        procs = winapi.list_processes()
        for name in ("winlogon.exe", "explorer.exe"):
            times = []
            for p in procs:
                if p.exe.lower() != name or winapi.process_session_id(p.pid) != my_session:
                    continue
                ft = winapi.process_creation_filetime(p.pid)
                if ft and ft > 0:
                    times.append(winapi.filetime_to_unix_ms(ft))
            if times:
                return min(times)
    except OSError:
        pass
    return int(time.time() * 1000) - winapi.tick_count_ms()


def linux_epoch_ms(proc_root: str = "/proc") -> int:
    """Boot time plus the start of PID 1, so a WSL distro restart (wsl -t) counts as a new epoch."""
    try:
        with open(f"{proc_root}/stat", encoding="utf-8") as f:
            btime = proc.proc_btime(f.read())
        with open(f"{proc_root}/1/stat", encoding="utf-8", errors="replace") as f:
            ticks = proc.stat_starttime_ticks(f.read()) or 0
        clk = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
        if btime:
            return btime * 1000 + ticks * 1000 // clk
    except OSError:
        pass
    try:
        with open(f"{proc_root}/uptime", encoding="utf-8") as f:
            up = float(f.read().split()[0])
        return int((time.time() - up) * 1000)
    except (OSError, ValueError, IndexError):
        return 0


def macos_epoch_ms() -> int:
    try:
        out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True, timeout=5).stdout
        m = re.search(r"sec\s*=\s*(\d+)", out)
        if m:
            return int(m.group(1)) * 1000
    except (OSError, subprocess.SubprocessError):
        pass
    return 0


def local_epoch_ms() -> int:
    if sys.platform == "win32":
        return windows_epoch_ms()
    if sys.platform == "darwin":
        return macos_epoch_ms()
    return linux_epoch_ms()
