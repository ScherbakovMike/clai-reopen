"""Cloud-synced folders on this PC, offered as one-click backup folders: Google Drive, iCloud Drive, OneDrive,
Dropbox. clai-reopen only writes files there; the provider's own app uploads them and brings them to the
other PCs. Nothing here signs in anywhere."""

from __future__ import annotations

import json
import os
import string
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CloudFolder:
    provider: str  # "gdrive" | "icloud" | "onedrive" | "dropbox"
    label: str  # "Google Drive", "OneDrive - Contoso"
    path: Path


def _is_dir(p: Path) -> bool:
    try:
        return p.is_dir()
    except OSError:
        return False


def _dropbox_paths() -> list[Path]:
    out = []
    bases = [Path(os.environ.get("APPDATA", "")), Path(os.environ.get("LOCALAPPDATA", ""))] \
        if sys.platform == "win32" else [Path.home() / ".dropbox"]
    for base in bases:
        try:
            info = json.loads((base / "Dropbox" / "info.json").read_text(encoding="utf-8")) \
                if sys.platform == "win32" else json.loads((base / "info.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(info, dict):
            for v in info.values():
                if isinstance(v, dict) and v.get("path"):
                    out.append(Path(v["path"]))
    return out


def _windows() -> list[CloudFolder]:
    out = []
    home = Path.home()
    # Google Drive for desktop: a drive letter (stream mode) with "My Drive", or a mirrored folder
    for letter in string.ascii_uppercase[3:]:
        p = Path(f"{letter}:\\My Drive")
        if _is_dir(p):
            out.append(CloudFolder("gdrive", "Google Drive", p))
    for p in (home / "My Drive", home / "Google Drive" / "My Drive", home / "Google Drive"):
        if _is_dir(p) and not any(c.provider == "gdrive" for c in out):
            out.append(CloudFolder("gdrive", "Google Drive", p))
    seen = set()
    for var in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        v = os.environ.get(var)
        if v and _is_dir(Path(v)) and v.lower() not in seen:
            seen.add(v.lower())
            name = Path(v).name
            out.append(CloudFolder("onedrive", name.replace("OneDrive - ", "OneDrive · ") if name != "OneDrive"
                                   else "OneDrive", Path(v)))
    p = home / "iCloudDrive"
    if _is_dir(p):
        out.append(CloudFolder("icloud", "iCloud Drive", p))
    for p in _dropbox_paths():
        if _is_dir(p):
            out.append(CloudFolder("dropbox", "Dropbox", p))
    return out


def _macos() -> list[CloudFolder]:
    out = []
    home = Path.home()
    p = home / "Library" / "Mobile Documents" / "com~apple~CloudDocs"
    if _is_dir(p):
        out.append(CloudFolder("icloud", "iCloud Drive", p))
    cs = home / "Library" / "CloudStorage"
    try:
        entries = sorted(cs.iterdir())
    except OSError:
        entries = []
    for d in entries:
        n = d.name
        if n.startswith("GoogleDrive-") and _is_dir(d / "My Drive"):
            out.append(CloudFolder("gdrive", "Google Drive", d / "My Drive"))
        elif n.startswith("OneDrive"):
            out.append(CloudFolder("onedrive", "OneDrive", d))
        elif n.startswith("Dropbox"):
            out.append(CloudFolder("dropbox", "Dropbox", d))
    if not any(c.provider == "dropbox" for c in out) and _is_dir(home / "Dropbox"):
        out.append(CloudFolder("dropbox", "Dropbox", home / "Dropbox"))
    return out


def _linux() -> list[CloudFolder]:
    out = []
    home = Path.home()
    for p in _dropbox_paths() or [home / "Dropbox"]:
        if _is_dir(p):
            out.append(CloudFolder("dropbox", "Dropbox", p))
    for name, provider, label in (("Google Drive", "gdrive", "Google Drive"), ("GoogleDrive", "gdrive", "Google Drive"),
                                  ("OneDrive", "onedrive", "OneDrive")):
        if _is_dir(home / name):
            out.append(CloudFolder(provider, label, home / name))
    return out


def detect() -> list[CloudFolder]:
    try:
        if sys.platform == "win32":
            return _windows()
        if sys.platform == "darwin":
            return _macos()
        return _linux()
    except Exception:  # never let a strange setup break the settings page
        return []


def provider_of(folder: Path) -> CloudFolder | None:
    """The cloud folder a chosen folder is inside, if any."""
    try:
        f = folder.resolve()
    except OSError:
        f = folder
    for c in detect():
        try:
            c_res = c.path.resolve()
        except OSError:
            c_res = c.path
        if f == c_res or c_res in f.parents:
            return c
    return None
