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


def release_single_instance() -> None:
    global _lock_handle
    f, _lock_handle = _lock_handle, None
    if f is not None:
        f.close()  # closing the file releases its lock


def run_agent(autostart: bool = True, show_window: bool = True, offer: bool = True, outlive_window: bool = True,
              theme: str | None = None, view: str = "before") -> int:
    """offer=False (`agent --background`, how the Windows installer starts the agent again after an update):
    like a sign-in start, but the window never opens by itself; it waits in the tray.

    outlive_window=False (the app started by hand, `run_gui`): the process ends with its window, when Quit is
    chosen in the tray or the window closes without a tray icon; the sign-in agent keeps snapshotting then.
    Returns 2 if no window could be opened here."""
    from clai_reopen import instance

    if not acquire_single_instance():
        log.info("agent already running")
        if not autostart and show_window and offer:
            if instance.ask_running_window_to_show():
                return 0
            from clai_reopen.gui.app import run_window

            # the agent has no window (`agent --no-window`, or it closed where there is no tray): a plain one
            return 0 if run_window(theme=theme, view=view) is not None else 2
        return 0
    cfg = config.load()
    resident = bool(cfg.get("agent_resident", True))
    if show_window and not autostart and instance.ask_running_window_to_show():
        show_window = False  # a window is already open: it was brought forward instead
    stop = threading.Event()
    loop = SnapshotLoop(float(cfg.get("agent_interval_sec", 60)), stop)
    if resident or outlive_window:  # started by hand with "Keep watching in the background" off: no snapshots
        loop.start()
    try:
        if show_window:
            from clai_reopen.gui.app import run_window

            # resident: Quit in the tray ends the agent too
            app = run_window(autostart=autostart, resident=resident, offer=offer, theme=theme, view=view)
            if app is not None and app.stop_agent:
                log.info("quit from the tray")
                return 0
            if app is None and not outlive_window:
                return 2
        if resident and outlive_window:
            while loop.is_alive():
                time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        release_single_instance()
    return 0
