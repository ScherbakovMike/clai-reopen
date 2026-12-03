"""The environment this process runs in (Windows, Linux, macOS, or the WSL distro we are inside)."""

from __future__ import annotations

import getpass
import os
import shutil
import socket
import sys
from pathlib import Path

from clai_reopen import paths
from clai_reopen.model import Env, RegistryEntry
from clai_reopen.sources.base import Source
from clai_reopen.sysinfo import boot, proc


def _machine_id() -> str:
    for p in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            v = Path(p).read_text().strip()
            if v:
                return v[:12]
        except OSError:
            continue
    return socket.gethostname().lower()


def _login_shell() -> str:
    if sys.platform == "win32":
        return ""
    try:
        import pwd

        return pwd.getpwuid(os.getuid()).pw_shell or "/bin/bash"
    except (ImportError, KeyError):
        return os.environ.get("SHELL") or "/bin/bash"


def local_env(claude_dir: Path | None = None, suffix: str = "") -> Env:
    claude_dir = claude_dir or paths.local_claude_dir()
    home = Path.home()
    host = socket.gethostname().lower()
    user = getpass.getuser()
    if sys.platform == "win32":
        kind, env_id, label = "windows", f"win:{host}", "Windows"
    elif sys.platform == "darwin":
        kind, env_id, label = "macos", f"mac:{host}", "macOS"
    elif paths.is_wsl():
        distro = os.environ.get("WSL_DISTRO_NAME") or host
        kind, env_id, label = "wsl", f"wsl:{distro}:{user}", f"WSL · {distro}"
    else:
        kind, env_id, label = "linux", f"linux:{_machine_id()}", f"Linux · {host}"
    if suffix:
        env_id, label = f"{env_id}:{suffix}", f"{label} ({suffix})"
    return Env(
        env_id=env_id,
        kind=kind,
        label=label,
        claude_dir=claude_dir,
        home=home,
        native_home=str(home),
        distro=os.environ.get("WSL_DISTRO_NAME") if kind == "wsl" else None,
        user=user,
        login_shell=_login_shell() or None,
    )


class LocalSource(Source):
    def epoch_ms(self) -> int:
        # Test hook: pretend the machine restarted at this moment (end-to-end tests can't reboot the host).
        fake = os.environ.get("CLAI_REOPEN_FAKE_EPOCH_MS")
        if fake and fake.isdigit():
            return int(fake)
        return boot.local_epoch_ms()

    def liveness(self, entries: list[RegistryEntry], epoch_ms: int) -> dict[int, bool]:
        return proc.local_liveness(entries, epoch_ms)

    def claude_command(self) -> str:
        if sys.platform == "win32":
            found = shutil.which("claude")
            if found:
                return "claude"
            candidate = Path.home() / ".local" / "bin" / "claude.exe"
            if candidate.exists():
                from clai_reopen.sysinfo.winapi import short_path

                return short_path(str(candidate))
            return "claude"
        return "claude"  # resolved by the login shell the tab runs in


def local_sources(cfg: dict) -> list[LocalSource]:
    out = [LocalSource(local_env())]
    seen = {str(out[0].env.claude_dir).lower()}
    for extra in cfg.get("extra_claude_dirs") or []:
        p = Path(os.path.expanduser(str(extra)))
        if str(p).lower() in seen or not p.is_dir():
            continue
        seen.add(str(p).lower())
        src = LocalSource(local_env(p, suffix=p.name))
        src.tools = ("claude",)  # same home as the main env: its Codex/Antigravity data is already scanned there
        out.append(src)
    return out
