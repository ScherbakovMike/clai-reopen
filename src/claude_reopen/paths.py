"""Where things live: the app's own config/state, and Claude's config dir."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from claude_reopen import APP_NAME

# Hook events are written here (relative to the env user's HOME) by the tracking hook one-liner.
# It is deliberately a fixed, dot-dir path so a shell one-liner can find it without knowing our config.
EVENTS_SUBDIR = Path(".claude-reopen") / "events"


def is_windows() -> bool:
    return sys.platform == "win32"


def is_macos() -> bool:
    return sys.platform == "darwin"


def is_wsl() -> bool:
    if sys.platform != "linux":
        return False
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    try:
        return "microsoft" in Path("/proc/sys/kernel/osrelease").read_text().lower()
    except OSError:
        return False


def config_dir() -> Path:
    override = os.environ.get("CLAUDE_REOPEN_CONFIG_DIR")
    if override:
        return Path(override)
    if is_windows():
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / APP_NAME
    if is_macos():
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / APP_NAME


def state_dir() -> Path:
    override = os.environ.get("CLAUDE_REOPEN_STATE_DIR")
    if override:
        return Path(override)
    if is_windows():
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / APP_NAME
    if is_macos():
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / APP_NAME


def local_claude_dir() -> Path:
    override = os.environ.get("CLAUDE_CONFIG_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".claude"


def log_file() -> Path:
    return state_dir() / "claude-reopen.log"
