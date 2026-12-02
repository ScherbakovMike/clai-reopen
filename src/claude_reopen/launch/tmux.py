"""Headless fallback: one tmux session `claude-reopen`, one window per Claude session."""

from __future__ import annotations

import shutil
import subprocess

from claude_reopen.launch.envclean import clean_env
from claude_reopen.launch.spec import LaunchItem

SESSION = "claude-reopen"


def build_commands(items: list[LaunchItem], keep_open: bool, session_exists: bool) -> list[list[str]]:
    cmds = []
    for i, item in enumerate(items):
        shell_cmd = _sh_join(item.posix_argv(keep_open))
        name = item.title[:30] or item.session_id[:8]
        if i == 0 and not session_exists:
            base = ["tmux", "new-session", "-d", "-s", SESSION, "-n", name]
        else:
            base = ["tmux", "new-window", "-t", f"{SESSION}:", "-n", name]
        if item.cwd:
            base += ["-c", item.cwd]
        cmds.append([*base, shell_cmd])
    return cmds


def _sh_join(argv: list[str]) -> str:
    import shlex

    return " ".join(shlex.quote(a) for a in argv)


def _session_exists() -> bool:
    try:
        return subprocess.run(["tmux", "has-session", "-t", SESSION], capture_output=True).returncode == 0
    except OSError:
        return False


def launch(items: list[LaunchItem], keep_open: bool, dry_run: bool = False) -> list[str]:
    if not shutil.which("tmux"):
        return ["ERROR no terminal emulator or display found, and tmux is not installed. "
                "Run these yourself:"] + [f"  cd {i.cwd} && {i.claude} --resume {i.session_id}" for i in items]
    exists = False if dry_run else _session_exists()
    cmds = build_commands(items, keep_open, exists)
    if dry_run:
        return [_sh_join(c) for c in cmds]
    out = []
    for c, item in zip(cmds, items, strict=True):
        res = subprocess.run(c, capture_output=True, text=True, env=clean_env())
        out.append(f"opened in tmux window '{SESSION}': {item.session_id[:8]} {item.title}" if res.returncode == 0
                   else f"ERROR {item.session_id[:8]}: tmux: {res.stderr.strip()}")
    out.append(f"attach with: tmux attach -t {SESSION}")
    return out
