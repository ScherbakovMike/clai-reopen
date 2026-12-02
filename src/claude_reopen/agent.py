"""Login agent: offer to reopen interrupted sessions, then keep snapshotting live sessions.

The periodic snapshot is the zero-touch safeguard: Claude prunes stale entries from its own
session registry when the next `claude` starts, so we keep our own record of what was live.
"""

from __future__ import annotations

import logging
import sys
import threading
import time

from claude_reopen import config, paths
from claude_reopen.detect.scan import snapshot_all
from claude_reopen.detect.store import Store

log = logging.getLogger(__name__)

_lock_handle = None


def acquire_single_instance() -> bool:
    """Hold an exclusive lock on <state>/agent.lock for the life of the process."""
    global _lock_handle
    p = paths.state_dir() / "agent.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    f = open(p, "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return False
    _lock_handle = f
    return True


class SnapshotLoop(threading.Thread):
    def __init__(self, interval: float, stop: threading.Event):
        super().__init__(name="claude-reopen-snapshots", daemon=True)
        self.interval = interval
        self.stop = stop
        self._sources = None
        self._running_key = None

    def _sources_now(self, cfg, store):
        from claude_reopen.sources import discover

        running_key = None
        if sys.platform == "win32":
            from claude_reopen.sources.wsl import running_distros

            running_key = tuple(sorted(running_distros()))
        if self._sources is None or running_key != self._running_key:
            self._sources = discover(cfg, store, boot_stopped=False)
            self._running_key = running_key
        return self._sources

    def run(self):
        store = Store()
        while not self.stop.is_set():
            try:
                cfg = config.load()
                n = snapshot_all(self._sources_now(cfg, store), store)
                log.debug("snapshot: %d live", n)
            except Exception:
                log.exception("snapshot loop iteration failed")
            self.stop.wait(self.interval)


def run_agent(autostart: bool = True, show_window: bool = True) -> int:
    if not acquire_single_instance():
        log.info("agent already running")
        if not autostart and show_window:
            from claude_reopen.gui.app import run_gui

            return run_gui(autostart=False)
        return 0
    cfg = config.load()
    stop = threading.Event()
    loop = SnapshotLoop(float(cfg.get("agent_interval_sec", 60)), stop)
    loop.start()
    try:
        if show_window:
            from claude_reopen.gui.app import run_gui

            run_gui(autostart=autostart)
        if cfg.get("agent_resident", True):
            while loop.is_alive():
                time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
    return 0
