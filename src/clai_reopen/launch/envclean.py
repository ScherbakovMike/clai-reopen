"""Environment for launched terminals.

When clai-reopen itself runs inside a Claude Code session (e.g. `! clai-reopen open`, or from a
terminal opened by Claude), the environment carries that session's markers. A `claude` started with
them treats itself as a child session: it stops saving its transcript and does not register itself,
so the "reopened" session would silently not persist. Strip exactly those per-session markers and
keep everything else (including user settings such as CLAUDE_CODE_USE_BEDROCK).
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading

_EXACT = {"CLAUDECODE", "CLAUDE_PID"}
TK_VARS = ("TCL_LIBRARY", "TK_LIBRARY")
_SESSION_MARKER = re.compile(r"^CLAUDE_CODE_(.*(SESSION|CHILD|MESSAGING|BRIDGE|PARENT).*|ENTRYPOINT|SSE_PORT)$")


def is_session_marker(name: str) -> bool:
    return name in _EXACT or bool(_SESSION_MARKER.match(name))


def clean_env(base: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    for k in [k for k in env if is_session_marker(k.upper())]:
        del env[k]
    # a built clai-reopen points Tk at its own unpacked files, which are deleted when it exits: the
    # shells it opens (Windows Terminal passes the caller's environment to new tabs) must not keep them
    unpacked = getattr(sys, "_MEIPASS", None)
    if unpacked:
        for k in TK_VARS:
            if env.get(k, "").startswith(unpacked):
                del env[k]
    return env


def spawn(argv: list[str], **kwargs) -> subprocess.Popen:
    """Start a launcher process with a clean env and reap it when it exits.

    Terminal launchers (gnome-terminal, kitty --single-instance, ...) often exit right away; the
    long-running agent would otherwise accumulate zombie children.
    """
    kwargs.setdefault("env", clean_env())
    proc = subprocess.Popen(argv, **kwargs)
    threading.Thread(target=proc.wait, name="reap-launcher", daemon=True).start()
    return proc
