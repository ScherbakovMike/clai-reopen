"""Run `clai-reopen agent --autostart` at sign-in (per user, no admin rights needed)."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path

from clai_reopen import APP_NAME, paths

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
LAUNCH_AGENT_LABEL = "io.github.clai-reopen.agent"


def _lasting_mac_program(exe: Path) -> Path:
    """Homebrew keeps the `clai-reopen` command in a folder named after its version
    (Caskroom/clai-reopen/<version>/), which the next upgrade deletes; the app it moved to Applications
    stays where it is, so start at login runs that."""
    if "Caskroom" not in exe.parts:
        return exe
    for apps in (Path("/Applications"), Path.home() / "Applications"):
        app_exe = apps / "clai-reopen.app" / "Contents" / "MacOS" / "clai-reopen"
        if app_exe.is_file():
            return app_exe
    return exe


def agent_command() -> list[str]:
    """The command line that starts the agent without a console window."""
    if getattr(sys, "frozen", False):  # PyInstaller build
        exe = Path(sys.executable)
        gui = exe.with_name("clai-reopen-gui.exe")
        if sys.platform == "win32" and gui.exists():
            exe = gui  # the windowed build: no console window at login
        if sys.platform == "darwin":
            exe = _lasting_mac_program(exe)
        return [str(exe), "agent", "--autostart"]
    exe = Path(sys.executable)
    if sys.platform == "win32":
        pyw = exe.with_name("pythonw.exe")
        if pyw.exists():
            exe = pyw
    return [str(exe), "-m", "clai_reopen", "agent", "--autostart"]


# -- Windows --------------------------------------------------------------------------------------
def _win_enable(cmd: list[str]) -> str:
    assert sys.platform == "win32"  # only called on Windows (and tells type checkers so)
    import winreg

    value = subprocess.list2cmdline(cmd)
    # Create, not open: a new user profile has no Run key until something registers there
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, value)
    return f"enabled (HKCU\\{RUN_KEY}\\{APP_NAME} = {value})"


def _win_disable() -> str:
    assert sys.platform == "win32"  # only called on Windows (and tells type checkers so)
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, APP_NAME)
        return "disabled"
    except FileNotFoundError:
        return "was not enabled"


def _win_status() -> str | None:
    assert sys.platform == "win32"  # only called on Windows (and tells type checkers so)
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return str(winreg.QueryValueEx(k, APP_NAME)[0])
    except FileNotFoundError:
        return None


# -- Linux (XDG autostart) ------------------------------------------------------------------------
def _desktop_file() -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "autostart" / f"{APP_NAME}.desktop"


def _linux_enable(cmd: list[str]) -> str:
    f = _desktop_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={APP_NAME}\n"
        "Comment=Offer to reopen the Claude Code, Codex and Antigravity sessions that were open before the restart\n"
        f"Exec={' '.join(shlex.quote(c) for c in cmd)}\n"
        # removing the package can't remove this file from every home folder: without the program the
        # desktop then skips the entry instead of failing to start it at every sign-in
        f"TryExec={cmd[0]}\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n"
        "X-GNOME-Autostart-Delay=5\n",
        encoding="utf-8",
    )
    return f"enabled ({f})"


# -- macOS (LaunchAgent) --------------------------------------------------------------------------
def _plist() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LAUNCH_AGENT_LABEL}.plist"


def _mac_enable(cmd: list[str]) -> str:
    import plistlib

    f = _plist()
    f.parent.mkdir(parents=True, exist_ok=True)
    with open(f, "wb") as fh:
        plistlib.dump({"Label": LAUNCH_AGENT_LABEL, "ProgramArguments": cmd, "RunAtLoad": True,
                       "ProcessType": "Interactive"}, fh)
    return f"enabled ({f}); takes effect at your next sign-in"


# -- public ---------------------------------------------------------------------------------------
def enable() -> str:
    cmd = agent_command()
    if sys.platform == "win32":
        return _win_enable(cmd)
    if sys.platform == "darwin":
        return _mac_enable(cmd)
    if paths.is_wsl():
        return ("WSL has no sign-in startup. Turn it on in the Windows app instead "
                "(it also covers this distro).")
    return _linux_enable(cmd)


def disable() -> str:
    if sys.platform == "win32":
        return _win_disable()
    f = _plist() if sys.platform == "darwin" else _desktop_file()
    if f.exists():
        f.unlink()
        return f"disabled (removed {f})"
    return "was not enabled"


def is_enabled() -> bool:
    if sys.platform == "win32":
        return _win_status() is not None
    if sys.platform == "darwin":
        return _plist().exists()
    return _desktop_file().exists()


def status() -> str:
    if sys.platform == "win32":
        v = _win_status()
        return f"enabled: {v}" if v else "disabled"
    f = _plist() if sys.platform == "darwin" else _desktop_file()
    return f"enabled ({f})" if f.exists() else "disabled"


def command_line(cmd: list[str]) -> str:
    """How `enable` writes a command (Windows quoting)."""
    return subprocess.list2cmdline(cmd)


def status_command() -> str | None:
    """The command startup at sign-in runs on Windows; None if it is off (or not on Windows)."""
    return _win_status() if sys.platform == "win32" else None
