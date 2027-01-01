"""The app's own persistent state (state.json), shared by the agent, the GUI and the CLI.

Snapshots are the zero-touch safeguard: Claude prunes stale entries from its session registry the
next time any `claude` starts, so we keep our own copy of "which sessions were live" per env.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

from clai_reopen import paths

KEEP_MS = 60 * 24 * 3600 * 1000


@contextlib.contextmanager
def _file_lock(lock_path: Path, timeout: float = 10.0):
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    f = open(lock_path, "a+b")
    deadline = time.monotonic() + timeout
    locked = False
    try:
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.monotonic() > deadline:
                    break  # proceed unlocked rather than hang the UI
                time.sleep(0.05)
        yield
    finally:
        if locked:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        f.close()


class Store:
    def __init__(self, directory: Path | None = None):
        self.dir = directory or paths.state_dir()
        self.path = self.dir / "state.json"
        self.lock_path = self.dir / "state.lock"

    # -- raw IO ---------------------------------------------------------------------------------
    def _read(self) -> dict[str, Any]:
        try:
            raw = self.path.read_bytes()
        except OSError:
            return {"version": 1}
        try:
            data = json.loads(raw.decode("utf-8"))
            if isinstance(data, dict):
                return data
        except (ValueError, RecursionError):
            pass
        self._quarantine()
        return {"version": 1}

    def _quarantine(self) -> None:
        """Keep an unreadable state file (e.g. zeroed by a power cut) instead of overwriting it."""
        bad = self.path.with_name(f"state.corrupt-{int(time.time())}.json")
        try:
            os.replace(self.path, bad)
        except OSError:
            pass

    def _write(self, data: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"state.{os.getpid()}.{threading.get_ident()}.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, indent=1))
            f.flush()
            os.fsync(f.fileno())  # the agent writes every minute; a power cut must not leave it empty
        os.replace(tmp, self.path)
        if sys.platform != "win32":  # make the rename itself durable
            try:
                fd = os.open(self.dir, os.O_RDONLY)
            except OSError:
                return
            try:
                os.fsync(fd)
            except OSError:
                pass
            finally:
                os.close(fd)

    def load(self) -> dict[str, Any]:
        with _file_lock(self.lock_path):
            return self._read()

    def update(self, fn) -> dict[str, Any]:
        """Read-modify-write under the lock. `fn(data)` mutates data in place."""
        with _file_lock(self.lock_path):
            data = self._read()
            fn(data)
            self._write(data)
            return data

    # -- snapshots ------------------------------------------------------------------------------
    def record_snapshot(self, env_id: str, epoch_ms: int, sessions: dict[str, dict], now_ms: int) -> None:
        """Store the live set for env. A snapshot from an older epoch is kept as `previous`.

        An impossible epoch (unknown, or in the future) is ignored: rolling over at it would replace the
        real previous-epoch snapshot. Callers also skip guessed epochs (scan.epoch_trusted)."""
        if epoch_ms <= 0 or epoch_ms > now_ms + 60_000:
            return

        def fn(data):
            snaps = data.setdefault("snapshots", {})
            slot = snaps.setdefault(env_id, {})
            cur = slot.get("current")
            if cur and cur.get("taken_at", 0) < epoch_ms:
                slot["previous"] = cur
            slot["current"] = {"taken_at": now_ms, "epoch": epoch_ms, "sessions": sessions}

        self.update(fn)

    @staticmethod
    def previous_epoch_snapshot(data: dict[str, Any], env_id: str, epoch_ms: int) -> dict | None:
        slot = data.get("snapshots", {}).get(env_id) or {}
        cur = slot.get("current")
        if cur and cur.get("taken_at", 0) < epoch_ms:
            return cur
        prev = slot.get("previous")
        if prev and prev.get("taken_at", 0) < epoch_ms:
            return prev
        return None

    # -- reopened / dismissed -------------------------------------------------------------------
    def mark(self, bucket: str, keys: list[tuple[str, str]], now_ms: int) -> None:
        def fn(data):
            b = data.setdefault(bucket, {})
            for env_id, sid in keys:
                b.setdefault(env_id, {})[sid] = now_ms
            # prune old marks
            for env_id in list(b):
                b[env_id] = {s: t for s, t in b[env_id].items() if now_ms - t < KEEP_MS}

        self.update(fn)

    def mark_reopened(self, keys: list[tuple[str, str]], now_ms: int) -> None:
        self.mark("reopened", keys, now_ms)

    def mark_seen_live(self, keys: list[tuple[str, str]], now_ms: int) -> None:
        """Reopened sessions seen running: once one isn't any more, it was closed (scoring.reopen_holds)."""
        self.mark("seen_live", keys, now_ms)

    def mark_dismissed(self, keys: list[tuple[str, str]], now_ms: int) -> None:
        self.mark("dismissed", keys, now_ms)

    # -- WSL bookkeeping ------------------------------------------------------------------------
    def set_wsl_known(self, distro: str, users: list[str], now_ms: int) -> None:
        def fn(data):
            data.setdefault("wsl_known", {})[distro] = {"users": users, "checked_at": now_ms}

        self.update(fn)
