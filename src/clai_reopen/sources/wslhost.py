"""The Windows host as seen from inside a WSL distro (reverse direction).

Files via /mnt/c/..., process facts via powershell.exe interop. Only used when the app runs inside
WSL; running it on the Windows host gives the complete picture (all distros + Windows).
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path, PureWindowsPath

from clai_reopen.i18n import _
from clai_reopen.model import Env, RegistryEntry, now_ms
from clai_reopen.sources.base import Source
from clai_reopen.sources.wsl import decode_wsl_output, windows_path_to_wsl
from clai_reopen.sysinfo import winapi

log = logging.getLogger(__name__)

FILETIME_TOLERANCE = 2 * 10_000_000


def _cmd_echo(var: str) -> str:
    """A Windows environment variable via cmd.exe. `/u` makes cmd write UTF-16LE: its default is the
    OEM code page, which would mangle a non-ASCII user name in USERPROFILE."""
    exe = shutil.which("cmd.exe") or "/mnt/c/Windows/System32/cmd.exe"
    try:
        res = subprocess.run([exe, "/u", "/c", f"echo %{var}%"], capture_output=True, timeout=15, cwd="/mnt/c",
                             stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    return decode_wsl_output(res.stdout).strip()


def _to_wsl_path(win_path: str) -> str:
    wslpath = shutil.which("wslpath")
    if wslpath:
        try:
            res = subprocess.run([wslpath, "-u", win_path], capture_output=True, text=True, timeout=10)
            if res.returncode == 0 and res.stdout.strip():
                return res.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return windows_path_to_wsl(win_path)


def _powershell() -> str | None:
    for name in ("pwsh.exe", "powershell.exe"):
        p = shutil.which(name)
        if p:
            return p
    p = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
    return p if Path(p).exists() else None


class WindowsHostSource(Source):
    def __init__(self, env: Env):
        super().__init__(env)
        self._probe: dict | None = None

    def _run_probe(self, pids: list[int]) -> dict:
        ps = _powershell()
        if not ps:
            raise OSError("powershell.exe not reachable through WSL interop")
        lines = [
            "$ErrorActionPreference='SilentlyContinue'",
            "$e=(Get-Process explorer | Sort-Object StartTime | Select-Object -First 1).StartTime",
            "if($e){'epoch ' + $e.ToFileTimeUtc()}",
            "'tick ' + [Environment]::TickCount64 + ' ' + [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()",
        ]
        for pid in pids:
            lines.append(f"$p=Get-Process -Id {int(pid)}; if($p){{'pid {int(pid)} ' + $p.StartTime.ToFileTimeUtc()}}")
        script = "; ".join(lines)
        res = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", script],
                             capture_output=True, timeout=30, cwd="/mnt/c", stdin=subprocess.DEVNULL)
        out = parse_host_probe(res.stdout.decode("utf-8", "replace"))
        if "epoch" not in out and "boot" not in out:  # PowerShell failed: no answer is not "nothing alive"
            raise OSError(f"no answer from powershell.exe (exit {res.returncode})")
        return out

    def epoch_ms(self) -> int:
        if self._probe is None:
            try:
                self._probe = self._run_probe([])
            except (OSError, subprocess.SubprocessError) as exc:
                log.warning("Windows probe failed: %s", exc)
                self._probe = {"pids": {}}
        return int(self._probe.get("epoch") or self._probe.get("boot") or now_ms())

    @staticmethod
    def _match(probe: dict, entries: list[RegistryEntry]) -> dict[int, bool]:
        out = {}
        for e in entries:
            ft = probe["pids"].get(e.pid)
            if ft is None:
                out[e.pid] = False
            elif e.proc_start and e.proc_start.isdigit():
                out[e.pid] = abs(ft - int(e.proc_start)) <= FILETIME_TOLERANCE
            else:
                out[e.pid] = abs(winapi.filetime_to_unix_ms(ft) - e.started_at) <= 120_000
        return out

    def liveness(self, entries: list[RegistryEntry], epoch_ms: int) -> dict[int, bool]:
        if not entries:
            return {}
        try:
            probe = self._run_probe([e.pid for e in entries])
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("Windows probe failed: %s; treating %d registry entries as alive", exc, len(entries))
            return {e.pid: True for e in entries}  # unknown must not offer a second copy of a live session
        return self._match(probe, entries)

    def epoch_and_liveness(self, entries: list[RegistryEntry]) -> tuple[int, dict[int, bool]]:
        """One PowerShell run for both (each start of powershell.exe through interop costs ~1 s)."""
        try:
            self._probe = self._run_probe([e.pid for e in entries])
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("Windows probe failed: %s; treating %d registry entries as alive", exc, len(entries))
            self._probe = {"pids": {}}
            self.epoch_fallback = True
            return now_ms(), {e.pid: True for e in entries}
        self.epoch_fallback = not (self._probe.get("epoch") or self._probe.get("boot"))
        return self.epoch_ms(), self._match(self._probe, entries)

    def claude_command(self) -> str:
        return "claude"

    def locked(self, paths: list) -> dict:
        # Windows file locks can't be tested from inside WSL: "can't tell" (None), never "free".
        return {p: None for p in paths}


def parse_host_probe(text: str) -> dict:
    out: dict = {"pids": {}}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == "epoch" and parts[1].isdigit():
            out["epoch"] = winapi.filetime_to_unix_ms(int(parts[1]))
        elif len(parts) == 3 and parts[0] == "tick" and parts[1].isdigit() and parts[2].isdigit():
            out["boot"] = int(parts[2]) - int(parts[1])
        elif len(parts) == 3 and parts[0] == "pid" and parts[1].isdigit() and parts[2].isdigit():
            out["pids"][int(parts[1])] = int(parts[2])
    return out


def windows_host_source() -> WindowsHostSource | None:
    profile = _cmd_echo("USERPROFILE")
    if not profile or "%" in profile:
        return None
    host = (_cmd_echo("COMPUTERNAME") or "windows").lower()
    home = Path(_to_wsl_path(profile))
    claude_dir = home / ".claude"
    if not any((home / m).exists() for m in (".claude", ".codex", ".gemini/antigravity-cli")):
        return None
    env = Env(
        env_id=f"win:{host}",
        kind="windows",
        label=_("Windows (host)"),  # i18n: the Windows that runs this WSL distro
        claude_dir=claude_dir,
        home=home,
        native_home=profile,
        user=PureWindowsPath(profile).name,
    )
    return WindowsHostSource(env)
