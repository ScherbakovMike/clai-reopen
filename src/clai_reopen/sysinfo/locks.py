"""Is a lock file currently held by a running process?

Codex (thread-writer-locks/<id>.lock) and Antigravity (presence/<id>.lock) hold an OS lock on a
per-session file for as long as the session runs; the files themselves stay behind afterwards, so
only the *lock state* says whether the session is live. The test takes a non-blocking exclusive lock
and releases it at once (never blocks, never modifies the file).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

LOCK_PROBE_PY = r"""
import fcntl, os, sys
for f in sys.argv[1:]:
    try:
        fd = os.open(f, os.O_RDWR)
    except OSError:
        try:
            fd = os.open(f, os.O_RDONLY)
        except OSError:
            print("missing", f); continue
    held = False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        held = True
    if not held:
        try:
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); fcntl.lockf(fd, fcntl.LOCK_UN)
        except OSError:
            held = True
    os.close(fd)
    print("held" if held else "free", f)
"""

# sh fallback when python3 is missing in a WSL distro (flock(2) locks only)
LOCK_PROBE_SH = r"""
for f in "$@"; do
  if [ ! -e "$f" ]; then echo "missing $f"; continue; fi
  if flock -n "$f" true 2>/dev/null; then echo "free $f"; else echo "held $f"; fi
done
"""


def parse_lock_probe(text: str) -> dict[str, bool]:
    out: dict[str, bool] = {}
    for line in text.splitlines():
        state, _, path = line.partition(" ")
        if state in ("held", "free") and path:
            out[path] = state == "held"
    return out


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _k32.LockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                wintypes.DWORD, ctypes.c_void_p]
    _k32.UnlockFileEx.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.c_void_p]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _INVALID = wintypes.HANDLE(-1).value

    def is_locked(path: Path) -> bool | None:
        """True: held by someone; False: free; None: missing / can't tell."""
        h = _k32.CreateFileW(str(path), 0x80000000, 0x7, None, 3, 0x80, None)  # GENERIC_READ, share all
        if h == _INVALID or not h:
            err = ctypes.get_last_error()
            return True if err == 32 else None  # ERROR_SHARING_VIOLATION: opened exclusively
        try:
            ov = (ctypes.c_byte * 32)()
            if _k32.LockFileEx(h, 0x3, 0, 1, 0, ov):  # EXCLUSIVE | FAIL_IMMEDIATELY
                _k32.UnlockFileEx(h, 0, 1, 0, ov)
                return False
            return True if ctypes.get_last_error() in (33, 158) else None  # LOCK_VIOLATION / NOT_LOCKED
        finally:
            _k32.CloseHandle(h)

else:
    import fcntl

    def is_locked(path: Path) -> bool | None:
        try:
            fd = os.open(path, os.O_RDWR)
        except OSError:
            try:
                fd = os.open(path, os.O_RDONLY)
            except OSError:
                return None
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                return True
            try:
                fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.lockf(fd, fcntl.LOCK_UN)
            except OSError:
                return True
            return False
        finally:
            os.close(fd)


def locked_map(paths: list[Path]) -> dict[Path, bool]:
    out = {}
    for p in paths:
        v = is_locked(p)
        out[p] = bool(v)
    return out
