"""What to launch: one LaunchItem per session, independent of the terminal used."""

from __future__ import annotations

import re
import shlex
import subprocess
from dataclasses import dataclass

from clai_reopen.i18n import _
from clai_reopen.model import Candidate, Env, is_session_id

#: PowerShell also ends a '...' string at the typographic single quotes; doubling escapes any of them.
_PS_SINGLE_QUOTES = "'‘’‚‛"
_PS_PLAIN = re.compile(r"[A-Za-z0-9_.:/\\=-]+")


def _ps_arg(arg: str) -> str:
    if _PS_PLAIN.fullmatch(arg):
        return arg
    return "'" + "".join(c + c if c in _PS_SINGLE_QUOTES else c for c in arg) + "'"


@dataclass
class LaunchItem:
    env: Env
    session_id: str
    cwd: str  # native path inside env
    title: str
    cmd: str = "claude"  # the CLI's command / absolute path inside env
    tool: str = "claude"  # claude | codex | agy
    fork: bool = False  # start a new session from this one's conversation instead of resuming it
    #: start a new session with this opening prompt instead (session_id then only names the launch)
    prompt: str = ""

    def __post_init__(self):
        if not is_session_id(self.session_id):
            raise ValueError(f"refusing to launch: invalid session id {self.session_id!r}")
        if self.fork:
            from clai_reopen import tools

            tools.get(self.tool).fork_args(self.session_id)  # raises for a CLI that can't fork

    @property
    def shell(self) -> str:
        return self.env.login_shell or "/bin/bash"

    def resume_args(self) -> list[str]:
        """The CLI's arguments: resume the session, or fork it."""
        from clai_reopen import tools

        tool = tools.get(self.tool)
        if self.prompt:
            return tool.new_session_args(self.prompt)
        return tool.fork_args(self.session_id) if self.fork else tool.resume_args(self.session_id)

    def command_line(self) -> str:
        """`<cli> <args>` for a POSIX shell (a session id or flag comes through quoting unchanged)."""
        return " ".join(shlex.quote(a) for a in [self.cmd, *self.resume_args()])

    def windows_command_line(self) -> str:
        """`<cli> <resume args>` as a Windows command line (cmd.exe / CreateProcess quoting: a path with
        spaces in double quotes)."""
        return subprocess.list2cmdline([self.cmd, *self.resume_args()])

    def powershell_command(self) -> str:
        """`& '<cli>' <resume args>` for powershell -Command: the call operator with a single-quoted path
        runs a path with spaces, and needs no double quotes (Windows Terminal strips those)."""
        quoted = "".join(c + c if c in _PS_SINGLE_QUOTES else c for c in self.cmd)
        return " ".join(["&", f"'{quoted}'", *(_ps_arg(a) for a in self.resume_args())])

    def posix_command(self, keep_open: bool) -> str:
        """Shell command run inside a POSIX login shell (bash/zsh/fish compatible).

        Uses `|| true &&` instead of `;` because Windows Terminal splits on `;`.
        """
        cmd = self.command_line()
        if keep_open:
            cmd += f" || true && exec {shlex.quote(self.shell)} -l"
        return cmd

    def posix_argv(self, keep_open: bool) -> list[str]:
        """argv that runs the session in an interactive login shell (so PATH from rc files applies)."""
        return [self.shell, "-l", "-i", "-c", self.posix_command(keep_open)]


def item_from_candidate(c: Candidate, cmd: str = "", fork: bool = False) -> LaunchItem:
    title = c.title or c.session_id[:8]
    if len(title) > 40:
        title = title[:39] + "…"
    if fork:
        # i18n: the terminal tab title of a forked session: a new session started from {title}'s conversation
        title = _("Fork: {title}").format(title=title)
    return LaunchItem(env=c.env, session_id=c.session_id, cwd=c.cwd, title=title, cmd=cmd or c.tool, tool=c.tool,
                      fork=fork)
