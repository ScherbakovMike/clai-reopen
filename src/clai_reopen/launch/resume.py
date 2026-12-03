"""The resume command a user can paste into a terminal themselves ("Copy resume command")."""

from __future__ import annotations

import re
import shlex

from clai_reopen.launch.spec import LaunchItem
from clai_reopen.model import Candidate


def ps_quote(s: str) -> str:
    """A PowerShell string literal: single quotes, nothing expanded, embedded ' doubled."""
    return "'" + s.replace("'", "''") + "'"


def copy_command(c: Candidate, cmd: str = "") -> str:
    """A command the user can paste into a terminal to resume the session themselves: PowerShell for
    Windows and WSL sessions (what Windows Terminal opens), a POSIX shell otherwise."""
    item = LaunchItem(c.env, c.session_id, c.cwd, c.title, cmd=cmd or c.tool, tool=c.tool)
    if c.env.kind == "wsl" and c.env.distro:
        user = f" -u {c.env.user}" if c.env.user else ""
        cd = f" --cd {ps_quote(c.cwd)}" if c.cwd else ""
        return (f"wsl.exe -d {c.env.distro}{user}{cd} -e {c.env.login_shell or 'bash'} -lic "
                f"{ps_quote(item.command_line())}")
    if c.env.kind == "windows":
        # `& <path>`: a quoted path on its own is just a string to PowerShell, not a command
        exe = item.cmd if re.fullmatch(r"[\w.:\\/~-]+", item.cmd) else ps_quote(item.cmd)
        line = " ".join([f"& {exe}", *item.resume_args()])
        return f"cd {ps_quote(c.cwd)}; {line}" if c.cwd else line
    line = item.command_line()
    return f"cd {shlex.quote(c.cwd)} && {line}" if c.cwd else line
