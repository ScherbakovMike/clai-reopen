"""Headless fallback: one tmux session `clai-reopen`, one window per session."""

from __future__ import annotations

import shlex
import shutil
import subprocess

from clai_reopen.launch.envclean import clean_env
from clai_reopen.launch.spec import LaunchItem

SESSION = "clai-reopen"
TIMEOUT = 15


def literal(value: str) -> str:
    """tmux expands formats in -n and -c (`#{...}`, and `#(...)` runs a shell command): `##` is a
    literal `#`, so a session title or folder can never run anything."""
    return value.replace("#", "##")


def build_commands(items: list[LaunchItem], keep_open: bool, session_exists: bool) -> list[list[str]]:
    cmds = []
    for i, item in enumerate(items):
        shell_cmd = _sh_join(item.posix_argv(keep_open))
        name = literal(item.title[:30] or item.session_id[:8])
        if i == 0 and not session_exists:
            base = ["tmux", "new-session", "-d", "-s", SESSION, "-n", name]
        else:
            base = ["tmux", "new-window", "-t", f"{SESSION}:", "-n", name]
        if item.cwd:
            base += ["-c", literal(item.cwd)]
        cmds.append([*base, shell_cmd])
    return cmds


def _sh_join(argv: list[str]) -> str:
    return " ".join(shlex.quote(a) for a in argv)


def _session_exists() -> bool:
    try:
        return subprocess.run(["tmux", "has-session", "-t", SESSION], capture_output=True,
                              timeout=TIMEOUT).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def manual_lines(items: list[LaunchItem], reason: str) -> list[str]:
    """One `ERROR <id8>: ...` line per session (so none is marked as reopened), with the command to run."""
    out = []
    for i in items:
        cd = f"cd {shlex.quote(i.cwd)} && " if i.cwd else ""
        out.append(f"ERROR {i.session_id[:8]}: {reason}; run it yourself: {cd}{i.command_line()}")
    return out


def launch(items: list[LaunchItem], keep_open: bool, dry_run: bool = False) -> list[str]:
    if not shutil.which("tmux"):
        return manual_lines(items, "no terminal emulator or display found, and tmux is not installed")
    exists = False if dry_run else _session_exists()
    cmds = build_commands(items, keep_open, exists)
    if dry_run:
        return [_sh_join(c) for c in cmds]
    out = []
    for c, item in zip(cmds, items, strict=True):
        try:
            res = subprocess.run(c, capture_output=True, text=True, env=clean_env(), timeout=TIMEOUT)
        except (OSError, subprocess.SubprocessError) as exc:
            out.append(f"ERROR {item.session_id[:8]}: tmux: {exc}")
            continue
        out.append(f"opened in tmux window '{SESSION}': {item.session_id[:8]} {item.title}" if res.returncode == 0
                   else f"ERROR {item.session_id[:8]}: tmux: {res.stderr.strip()}")
    out.append(f"attach with: tmux attach -t {SESSION}")
    return out
