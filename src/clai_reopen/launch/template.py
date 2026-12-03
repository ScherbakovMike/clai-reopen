"""User-defined launch template: an argv list with {cwd} {cmd} {title} {shell} {session_id} placeholders.

{cmd} is a POSIX shell command for Linux/macOS/WSL sessions (run it with `sh -c`), and a Windows
command line (cmd.exe / CreateProcess quoting) for Windows sessions. Values are substituted as-is, so
put {cwd} and {title} in their own argv items rather than inside a shell string."""

from __future__ import annotations

import re
import subprocess

from clai_reopen.launch.envclean import spawn
from clai_reopen.launch.spec import LaunchItem


def render(template: list[str], item: LaunchItem, keep_open: bool) -> list[str]:
    values = {
        "cwd": item.cwd or "",
        "cmd": item.posix_command(keep_open) if item.env.kind != "windows" else item.windows_command_line(),
        "title": item.title,
        "shell": item.shell,
        "session_id": item.session_id,
    }
    pattern = re.compile("{(" + "|".join(values) + ")}")
    # one pass: a value that itself contains "{title}" etc. is not substituted again
    return [pattern.sub(lambda m: values[m.group(1)], str(part)) for part in template]


def launch(template: list[str], items: list[LaunchItem], keep_open: bool, dry_run: bool = False) -> list[str]:
    out = []
    for item in items:
        argv = render(template, item, keep_open)
        if dry_run:
            out.append(subprocess.list2cmdline(argv))
            continue
        try:
            spawn(argv, close_fds=True)
            out.append(f"opened via template: {item.session_id[:8]} {item.title}")
        except OSError as exc:
            out.append(f"ERROR {item.session_id[:8]}: {exc}")
    return out
