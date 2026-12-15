"""User settings, stored as JSON. Unknown keys are preserved; missing keys fall back to defaults."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

from clai_reopen import paths

DEFAULTS: dict[str, Any] = {
    # Tier C ("recently active") looks this far back from the end of the previous epoch.
    "lookback_hours": 12,
    # "All sessions" view: how far back, and at most how many per environment.
    "all_days": 30,
    "all_max_per_env": 300,
    # Resident agent snapshot interval.
    "agent_interval_sec": 60,
    # Keep watching in the background: after autostart shows (or skips) the window, and while a window
    # started by hand runs (in the tray too).
    "agent_resident": True,
    # An icon in the system tray (menu bar on macOS) while the window or the background agent runs:
    # minimizing (not on macOS) or closing the window hides it there; Quit in its menu ends the app.
    "tray": True,
    # Ask GitHub for a newer release at start and every 6 hours, and offer it (the window, the tray menu, a
    # notification).
    "update_check": True,
    # Ask, when the window opens, to keep Claude Code's sessions longer if it deletes them after fewer than
    # 100 years (its cleanupPeriodDays setting). Settings > Claude Code has the switch and the same change.
    "retention_ask": True,
    # Keep a shell open in the tab after claude exits.
    "keep_shell_open": True,
    # Window theme: "auto" (follow the OS) | "light" | "dark"
    "theme": "auto",
    # The window's language: "auto" (the system's display language, English if clai-reopen doesn't have it)
    # or one of en, de, es, fr, id, pt_BR, ru, ja, ko, zh_CN. The command line is always in English.
    "language": "auto",
    "terminal": {
        # windows: "auto" (Windows Terminal if present) | "wt" | "console"
        "windows": "auto",
        # Shell used for Windows-native tabs: "auto" (pwsh, then powershell) | "pwsh" | "powershell" | "cmd"
        "windows_shell": "auto",
        # linux: "auto" | "gnome-terminal" | "ptyxis" | "konsole" | "xfce4-terminal" | "kitty" | "wezterm"
        #        | "alacritty" | "foot" | "tilix" | "ghostty" | "x-terminal-emulator" | "tmux"
        "linux": "auto",
        # macos: "auto" (iTerm2 if installed, else Terminal) | "terminal" | "iterm"
        "macos": "auto",
        # Optional argv template, e.g. ["kitty", "--directory", "{cwd}", "sh", "-c", "{cmd}"].
        # Placeholders: {cwd} {cmd} {title} {shell} {session_id}
        "template": None,
        # Windows Terminal window name used to group reopened tabs.
        "wt_window": "clai-reopen",
    },
    "wsl": {
        "enabled": True,
        # fnmatch patterns of distros never to scan.
        "exclude": ["docker-desktop*", "rancher-desktop*", "podman-machine*"],
        # Distros found without any supported CLI are not booted again for this many days.
        "recheck_empty_days": 7,
    },
    # Session backups (Settings > Backup): every session's files in a zip, in a folder you choose (a Google Drive,
    # iCloud Drive, OneDrive or Dropbox folder syncs them to your other PCs).
    "backup": {
        "folder": "",  # where; empty: no backups
        "auto": False,  # back up by itself (needs "Keep watching in the background")
        "every_hours": 24,  # 1, 6, 24 or 168
        "tools": ["claude", "codex", "agy"],
        "wsl": True,  # also sessions inside running WSL distros
        "keep_older": 3,  # older archives kept per session, besides the newest
        "encrypt": False,  # protect with a password (AES-256-GCM)
        "remember": True,  # keep the password's key on this PC (needed for automatic encrypted backups)
        "scripted": False,  # also sessions started by scripts and tools (claude -p, codex exec)
    },
    # Extra Claude config dirs on the local machine (e.g. a second CLAUDE_CONFIG_DIR).
    "extra_claude_dirs": [],
    # Also show the Windows host's sessions when running inside WSL.
    "include_windows_host_from_wsl": True,
}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def config_path() -> Path:
    return paths.config_dir() / "config.json"


def load() -> dict[str, Any]:
    p = config_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    return _merge(DEFAULTS, data)


def save(cfg: dict[str, Any]) -> None:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"config.{os.getpid()}.tmp")  # GUI and CLI may save at the same time
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(cfg, indent=2))
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(p)
