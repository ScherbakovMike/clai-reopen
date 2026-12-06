"""Login agent: offer to reopen interrupted sessions, then keep snapshotting live sessions.

The periodic snapshot is the zero-touch safeguard: Claude prunes stale entries from its own
session registry when the next `claude` starts, so we keep our own record of what was live.
"""

from __future__ import annotations

import logging
import sys
import threading
import time

from clai_reopen import config, paths
from clai_reopen.detect.scan import snapshot_all
from clai_reopen.detect.store import Store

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
        super().__init__(name="clai-reopen-snapshots", daemon=True)
        self.interval = interval
        self.stop = stop
        self._sources = None
        self._running_key = None

    def _sources_now(self, cfg, store):
        from clai_reopen.sources import discover

        running_key = None
        if sys.platform == "win32":
            from clai_reopen.sources.wsl import running_distros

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


def run_agent(autostart: bool = True, show_window: bool = True, offer: bool = True) -> int:
    """offer=False (`agent --background`, how the Windows installer starts the agent again after an update):
    like a sign-in start, but the window never opens by itself; it waits in the tray."""
    if not acquire_single_instance():
        log.info("agent already running")
        if not autostart and show_window and offer:
            from clai_reopen.gui.app import run_gui

            return run_gui(autostart=False)  # shows the running agent's window if it has one
        return 0
    cfg = config.load()
    resident = bool(cfg.get("agent_resident", True))
    if show_window and not autostart:
        from clai_reopen import instance

        if instance.ask_running_window_to_show():
            show_window = False  # a window is already open: it was brought forward instead
    stop = threading.Event()
    loop = SnapshotLoop(float(cfg.get("agent_interval_sec", 60)), stop)
    loop.start()
    try:
        if show_window:
            from clai_reopen.gui.app import run_window

            # resident: closing the window hides it in the tray; Quit there ends the agent too
            app = run_window(autostart=autostart, resident=resident, offer=offer)
            if app is not None and app.stop_agent:
                log.info("quit from the tray")
                return 0
        if resident:
            while loop.is_alive():
                time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
    return 0
