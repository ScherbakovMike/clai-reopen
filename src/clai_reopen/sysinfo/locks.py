"""Is a lock file currently held by a running process?

Codex (thread-writer-locks/<id>.lock) and Antigravity (presence/<id>.lock) hold an OS lock on a
per-session file for as long as the session runs; the files themselves stay behind afterwards, so
only the *lock state* says whether the session is live. The test takes a non-blocking lock and
releases it at once (never blocks, never creates or modifies the file).

Every probe answers per file: True = held by someone, False = free, None = can't tell (missing file,
no permission, a filesystem without locks, a failed probe). Callers must not read None as "free":
for Codex a free lock file means "left behind by a session that was cut off".
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Runs inside a WSL distro (python3 - <paths...>); prints "held|free|unknown|missing <path>" per path.
LOCK_PROBE_PY = r"""
import errno, fcntl, os, sys
HELD = {errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK}
for f in sys.argv[1:]:
    mode = fcntl.LOCK_EX
    try:
        fd = os.open(f, os.O_RDWR)
    except OSError:
        mode = fcntl.LOCK_SH  # read-only: a shared lock still collides with an exclusive holder
        try:
            fd = os.open(f, os.O_RDONLY)
        except OSError:
            print("missing" if not os.path.lexists(f) else "unknown", f); continue
    state = "free"
    for lock in (fcntl.flock, fcntl.lockf):
        try:
            lock(fd, mode | fcntl.LOCK_NB)
        except OSError as exc:
            state = "held" if exc.errno in HELD else "unknown"
            break
        try:
            lock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
    os.close(fd)
    print(state, f)
"""

# sh fallback when python3 is missing in a WSL distro (flock(2) locks only). `flock <file>` would
# create a missing file (O_CREAT), so the file is opened by the shell (no create) and passed as fd 9.
LOCK_PROBE_SH = r"""
for f in "$@"; do
  if [ ! -e "$f" ]; then echo "missing $f"; continue; fi
  if [ ! -r "$f" ]; then echo "unknown $f"; continue; fi
  flock -n 9 9<"$f" 2>/dev/null
  case $? in 0) echo "free $f";; 1) echo "held $f";; *) echo "unknown $f";; esac
done
"""


def parse_lock_probe(text: str) -> dict[str, bool | None]:
    """Output of LOCK_PROBE_PY / LOCK_PROBE_SH -> {native path: True held / False free / None unknown}."""
    out: dict[str, bool | None] = {}
    for line in text.splitlines():
        state, _, path = line.partition(" ")
        if not path:
            continue
        if state in ("held", "free"):
            out[path] = state == "held"
        elif state in ("unknown", "missing"):
            out[path] = None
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
    _ERROR_SHARING_VIOLATION = 32
    _ERROR_LOCK_VIOLATION = 33

    def is_locked(path: Path) -> bool | None:
        """True: held by someone; False: free; None: missing / can't tell."""
        h = _k32.CreateFileW(str(path), 0x80000000, 0x7, None, 3, 0x80, None)  # GENERIC_READ, share all
        if h == _INVALID or not h:
            # opened without sharing by its owner = in use; anything else (gone, denied...) = unknown
            return True if ctypes.get_last_error() == _ERROR_SHARING_VIOLATION else None
        try:
            ov = (ctypes.c_byte * 32)()  # OVERLAPPED
            if _k32.LockFileEx(h, 0x3, 0, 1, 0, ov):  # EXCLUSIVE | FAIL_IMMEDIATELY
                _k32.UnlockFileEx(h, 0, 1, 0, ov)
                return False
            return True if ctypes.get_last_error() == _ERROR_LOCK_VIOLATION else None
        finally:
            _k32.CloseHandle(h)

else:
    import errno
    import fcntl

    _HELD_ERRNOS = {errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK}

    def is_locked(path: Path) -> bool | None:
        """True: held by someone (flock or POSIX lock); False: free; None: missing / can't tell."""
        mode = fcntl.LOCK_EX
        try:
            fd = os.open(path, os.O_RDWR)
        except OSError:
            mode = fcntl.LOCK_SH  # read-only fd: a shared lock still collides with an exclusive holder
            try:
                fd = os.open(path, os.O_RDONLY)
            except OSError:
                return None
        try:
            for lock in (fcntl.flock, fcntl.lockf):
                try:
                    lock(fd, mode | fcntl.LOCK_NB)
                except OSError as exc:
                    # EAGAIN/EACCES: someone holds it. ENOLCK (no lock support), EBADF, EINVAL...: can't tell
                    return True if exc.errno in _HELD_ERRNOS else None
                try:
                    lock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            return False
        finally:
            os.close(fd)


def locked_map(paths: list[Path]) -> dict[Path, bool | None]:
    """{path: True held / False free / None can't tell} -- the Source.locked() contract."""
    return {p: is_locked(p) for p in paths}
