"""What the Windows installer (MSI) asks of the program, as `clai-reopen-gui.exe installer <action>`.

close   before an update or a repair replaces the files: stop every clai-reopen that runs from this
        program's folder. The window is asked to quit (as Quit in the tray menu does); what is still
        running after that (an agent without a window) is ended. If the sign-in agent was among them,
        <state>/installer-restart.json remembers to start it again.
finish  after the files are in place: start the agent again if `close` stopped it (in the tray, without
        offering anything), and if startup at sign-in is on but points at another copy (for example an
        unzipped download), point it at this one.
remove  before an uninstall: stop clai-reopen like `close`, turn startup at sign-in off if it points
        at this copy, and delete downloaded updates. Settings and history stay, as with the zip.
Scoop's manifest runs `remove` before `scoop uninstall` too. There startup at sign-in names the program
through Scoop's `current` link while this runs from the version folder, so links are followed.

Only processes whose executable is in this program's folder are touched: a copy run from elsewhere is
left alone. The installer ignores the exit code; the log says what happened.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from collections.abc import Callable
from pathlib import Path

from clai_reopen import autostart, instance, paths, update

log = logging.getLogger(__name__)

RESTART_FILE = "installer-restart.json"
RESTART_MAX_AGE_S = 3600  # a restart note older than this belongs to an install that never finished
QUIT_WAIT_S = 15.0


def program_dir() -> Path:
    return Path(sys.executable).resolve().parent


def _same_dir(exe: str | None, folder: Path) -> bool:
    if not exe:
        return False
    try:
        return os.path.normcase(str(Path(exe).resolve().parent)) == os.path.normcase(str(folder.resolve()))
    except OSError:
        return False


def _program_of(command: str) -> str:
    """The program a Windows command line starts (the first, possibly quoted, word)."""
    command = command.strip()
    if command.startswith('"'):
        end = command.find('"', 1)
        return command[1:end] if end > 0 else command[1:]
    return command.split(" ", 1)[0]


def _starts_from(command: str, folder: Path) -> bool:
    """Whether a command line runs a program in this folder, directly or through a link (Scoop's
    `current`)."""
    return os.path.normcase(str(folder)) in os.path.normcase(command) or _same_dir(_program_of(command), folder)


def _windows_processes() -> list[tuple[int, str | None]]:
    from clai_reopen.sysinfo import winapi

    return [(p.pid, winapi.process_image_path(p.pid)) for p in winapi.list_processes() if p.pid]


def _terminate(pid: int) -> bool:
    from clai_reopen.sysinfo import winapi

    return winapi.terminate_process(pid)


class Installer:
    """The steps, with the system calls injectable for tests."""

    def __init__(self, folder: Path | None = None,
                 processes: Callable[[], list[tuple[int, str | None]]] = _windows_processes,
                 terminate: Callable[[int], bool] = _terminate,
                 spawn: Callable[[list[str]], None] | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        self.folder = folder or program_dir()
        self.processes = processes
        self.terminate = terminate
        self.spawn = spawn or update.spawn_detached
        self.sleep = sleep
        self.clock = clock
        # this process and the onefile launcher that started it run from the same folder
        self.own = {os.getpid(), os.getppid()}

    def running_here(self) -> list[int]:
        return [pid for pid, exe in self.processes() if pid not in self.own and _same_dir(exe, self.folder)]

    def close(self, remember_agent: bool = True) -> list[int]:
        """Stop clai-reopen running from this folder; returns the pids that had to be ended."""
        pids = self.running_here()
        if not pids:
            log.info("installer: nothing runs from %s", self.folder)
            return []
        agent = False
        info = instance.running_window()
        left = pids
        if info is not None and info["pid"] in pids:
            agent = info["agent"]
            if instance.ask_running_window_to_quit(info):
                log.info("installer: asked the window (pid %d, agent=%s) to quit", info["pid"], agent)
                deadline = self.clock() + QUIT_WAIT_S
                left = self.running_here()
                while left and self.clock() < deadline:
                    self.sleep(0.25)
                    left = self.running_here()
        ended = []
        if left:
            agent = True  # only the agent runs on without a window
            for pid in left:
                if self.terminate(pid):
                    ended.append(pid)
            log.info("installer: ended %s", ended)
        if agent and remember_agent:
            _write_restart()
        return ended

    def finish(self) -> None:
        if _take_restart():
            gui = self.folder / "clai-reopen-gui.exe"
            log.info("installer: starting the agent again")
            self.spawn([str(gui), "agent", "--background"])
        current = autostart.status_command()
        if current is not None:
            wanted = autostart.command_line(autostart.agent_command())
            if current != wanted:
                log.info("installer: startup at sign-in now starts this copy")
                autostart.enable()

    def remove(self) -> None:
        self.close(remember_agent=False)
        _take_restart()
        current = autostart.status_command()
        if current is not None and _starts_from(current, self.folder):
            log.info("installer: %s", autostart.disable())
        update.remove_downloads()


def _restart_file() -> Path:
    return paths.state_dir() / RESTART_FILE


def _write_restart() -> None:
    p = _restart_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"at": time.time()}), encoding="utf-8")


def _take_restart() -> bool:
    """True if a recent `close` stopped the agent; the note is used up either way."""
    p = _restart_file()
    try:
        at = float(json.loads(p.read_text(encoding="utf-8")).get("at", 0))
    except (OSError, ValueError, AttributeError, TypeError):
        return False
    try:
        p.unlink()
    except OSError:
        pass
    return 0 <= time.time() - at <= RESTART_MAX_AGE_S


def run(action: str) -> int:
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        print("clai-reopen installer: only the Windows installer runs this, from the installed program",
              file=sys.stderr)
        return 2
    inst = Installer()
    try:
        if action == "close":
            inst.close()
        elif action == "finish":
            inst.finish()
        elif action == "remove":
            inst.remove()
    except Exception:
        log.exception("installer %s failed", action)
        return 1
    return 0
