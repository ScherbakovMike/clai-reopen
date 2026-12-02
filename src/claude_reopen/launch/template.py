"""User-defined launch template: an argv list with {cwd} {cmd} {title} {shell} {session_id} placeholders."""

from __future__ import annotations

import subprocess

from claude_reopen.launch.envclean import clean_env
from claude_reopen.launch.spec import LaunchItem


def render(template: list[str], item: LaunchItem, keep_open: bool) -> list[str]:
    values = {
        "cwd": item.cwd,
        "cmd": item.posix_command(keep_open) if item.env.kind != "windows" else f"{item.claude} --resume {item.session_id}",
        "title": item.title,
        "shell": item.shell,
        "session_id": item.session_id,
    }
    out = []
    for part in template:
        s = str(part)
        for k, v in values.items():
            s = s.replace("{" + k + "}", v)
        out.append(s)
    return out


def launch(template: list[str], items: list[LaunchItem], keep_open: bool, dry_run: bool = False) -> list[str]:
    out = []
    for item in items:
        argv = render(template, item, keep_open)
        if dry_run:
            out.append(subprocess.list2cmdline(argv))
            continue
        try:
            subprocess.Popen(argv, close_fds=True, env=clean_env())
            out.append(f"opened via template: {item.session_id[:8]} {item.title}")
        except OSError as exc:
            out.append(f"ERROR {item.session_id[:8]}: {exc}")
    return out
