"""Windows Terminal (one window, one tab per session) and the plain-console fallback.

Learned from testing wt.exe's own argument parser:
- a `;` anywhere in an argument splits the command line -> escape it as `\\;`
- embedded double quotes are stripped -> never pass them
- a trailing backslash inside a quoted argument breaks quoting -> strip it
- spaces, `&`, `&&`, `||` survive intact
"""

from __future__ import annotations

import shutil
import subprocess

from clai_reopen.launch.envclean import clean_env
from clai_reopen.launch.spec import LaunchItem

CREATE_NEW_CONSOLE = 0x00000010


def wt_safe(arg: str) -> str:
    arg = arg.replace('"', "'")
    if arg.endswith("\\") and not arg.endswith(":\\"):
        arg = arg.rstrip("\\")
    if arg.endswith(":\\"):
        arg += "."  # "C:\" -> "C:\." (a trailing backslash would break wt's quoting)
    return arg.replace(";", "\\;")


def windows_shell(cfg_shell: str = "auto") -> str:
    if cfg_shell and cfg_shell != "auto":
        return cfg_shell
    if shutil.which("pwsh"):
        return "pwsh"
    return "powershell"


def windows_inner(item: LaunchItem, keep_open: bool, shell: str) -> list[str]:
    """Command for a Windows-native session (the CLI on the Windows host)."""
    if shell == "cmd":
        # the CLI path is one argument: wt (or list2cmdline) puts it in double quotes if it has spaces
        return ["cmd", "/k" if keep_open else "/c", item.cmd, *item.resume_args()]
    exe = "pwsh" if shell == "pwsh" else "powershell"
    args = [exe, "-NoLogo"]
    if keep_open:
        args.append("-NoExit")
    # -ExecutionPolicy Bypass (this process only): npm installs CLIs as .ps1 shims, which Windows
    # PowerShell's default Restricted policy refuses to run. The command is one argument,
    # `& '<path>' <args>`, so a path with spaces works without double quotes (wt strips those).
    return [*args, "-ExecutionPolicy", "Bypass", "-Command", item.powershell_command()]


def wsl_inner(item: LaunchItem, keep_open: bool) -> list[str]:
    """Command for a session inside a WSL distro, started from the Windows side."""
    args = ["wsl.exe", "-d", item.env.distro or ""]
    if item.env.user:
        args += ["-u", item.env.user]
    if item.cwd:
        args += ["--cd", item.cwd]
    return [*args, "-e", *item.posix_argv(keep_open)]


def inner_command(item: LaunchItem, keep_open: bool, shell: str) -> list[str]:
    if item.env.kind == "wsl" and item.env.distro:
        return wsl_inner(item, keep_open)
    return windows_inner(item, keep_open, shell)


def build_wt_argv(items: list[LaunchItem], keep_open: bool = True, shell: str = "pwsh",
                  window: str = "clai-reopen", wt: str = "wt.exe") -> list[str]:
    argv = [wt, "-w", window]
    for i, item in enumerate(items):
        if i:
            argv.append(";")
        argv += ["nt", "--title", wt_safe(item.title)]
        if item.env.kind != "wsl" and item.cwd:
            argv += ["-d", wt_safe(item.cwd)]
        argv += [wt_safe(a) for a in inner_command(item, keep_open, shell)]
    return argv


def find_wt() -> str | None:
    return shutil.which("wt.exe") or shutil.which("wt")


def launch_wt(items: list[LaunchItem], keep_open: bool, shell: str, window: str, dry_run: bool = False,
              wt: str | None = None) -> list[str]:
    wt = wt or find_wt() or "wt.exe"
    argv = build_wt_argv(items, keep_open, shell, window, wt)
    if dry_run:
        return [subprocess.list2cmdline(argv)]
    try:
        subprocess.Popen(argv, close_fds=True, env=clean_env())  # wt passes the caller's env to new tabs
    except OSError as exc:
        return [f"ERROR {it.session_id[:8]}: Windows Terminal ({wt}): {exc}" for it in items]
    return [f"opened in Windows Terminal: {it.env.label} {it.session_id[:8]} {it.title}" for it in items]


def launch_console(items: list[LaunchItem], keep_open: bool, shell: str, dry_run: bool = False) -> list[str]:
    out = []
    for item in items:
        argv = inner_command(item, keep_open, shell)
        cwd = item.cwd if item.env.kind != "wsl" and item.cwd else None
        if dry_run:
            out.append(subprocess.list2cmdline(argv) + (f"   (cwd={cwd})" if cwd else ""))
            continue
        try:
            subprocess.Popen(argv, cwd=cwd, env=clean_env(), creationflags=CREATE_NEW_CONSOLE, close_fds=True)
            out.append(f"opened in a new console: {item.env.label} {item.session_id[:8]} {item.title}")
        except OSError as exc:
            out.append(f"ERROR {item.session_id[:8]}: {exc}")
    return out
