"""macOS: Terminal.app or iTerm2.

Terminal.app: each session gets a small `.command` script, opened with `open -a Terminal`. That goes
through LaunchServices, not Apple events, so macOS asks for no Automation permission. Terminal runs it
in a new window (or tab, per the system's tab preference) inside the user's login shell, so PATH from
the shell's rc files applies. The script deletes itself first.

iTerm2: tabs in the current window via osascript (values arrive as argv, so no AppleScript escaping).
That needs Automation permission once; if macOS refuses (or the prompt goes unanswered), this and the
remaining sessions open in Terminal.app instead.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
import time

from clai_reopen.launch.envclean import clean_env
from clai_reopen.launch.spec import LaunchItem

ITERM_SCRIPT = """
on run argv
  set theCwd to item 1 of argv
  set theCmd to item 2 of argv
  tell application "iTerm"
    activate
    if (count of windows) = 0 then
      set w to (create window with default profile)
    else
      set w to current window
      tell w to create tab with default profile
    end if
    tell current session of w to write text ("cd " & quoted form of theCwd & " && " & theCmd)
  end tell
end run
"""

# osascript waits for an unanswered permission prompt; Apple events give up after 2 minutes anyway
OSASCRIPT_TIMEOUT = 150
# `open -a Terminal` tries per session, and how long to wait for a script whose open event timed out
OPEN_ATTEMPTS = 3
RAN_WAIT_S = 5.0


def iterm_installed() -> bool:
    return os.path.isdir("/Applications/iTerm.app") or os.path.isdir(os.path.expanduser("~/Applications/iTerm.app"))


def _cwd(item: LaunchItem) -> str:
    return item.cwd or os.path.expanduser("~")


def command_script(item: LaunchItem, keep_open: bool) -> str:
    """The `.command` file's text: title, cd, the CLI, then (keep_open) an interactive login shell.

    The CLI runs inside the user's interactive login shell, not this sh script: `claude` may be an alias
    or a shell function from ~/.zshrc (the old local install, nvm wrappers), which sh would not know."""
    title = "".join(ch for ch in item.title if ch.isprintable())
    lines = [
        "#!/bin/sh",
        "# written by clai-reopen to reopen one session; it deletes itself",
        'rm -f -- "$0"',
        f"printf '\\033]0;%s\\007' {shlex.quote(title)}",
        f"cd -- {shlex.quote(_cwd(item))} || exit 1",
        f'"${{SHELL:-/bin/zsh}}" -l -i -c {shlex.quote(item.command_line())}',
    ]
    if keep_open:
        lines.append('exec "${SHELL:-/bin/zsh}" -l')
    return "\n".join(lines) + "\n"


def write_command_file(item: LaunchItem, keep_open: bool) -> str:
    fd, path = tempfile.mkstemp(prefix=f"clai-reopen-{item.session_id[:8]}-", suffix=".command")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(command_script(item, keep_open))
    os.chmod(path, 0o700)
    return path


def open_argv(path: str) -> list[str]:
    return ["open", "-a", "Terminal", path]


def iterm_argv(item: LaunchItem) -> list[str]:
    return ["osascript", "-e", ITERM_SCRIPT, _cwd(item), item.command_line()]


def _ran(path: str, wait_s: float) -> bool:
    """Whether Terminal ran the script (it deletes itself first thing), waiting up to wait_s."""
    deadline = time.monotonic() + wait_s
    while os.path.exists(path):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)
    return True


def _open_in_terminal(item: LaunchItem, keep_open: bool) -> str:
    path = write_command_file(item, keep_open)
    ok = f"opened in Terminal: {item.session_id[:8]}"
    err = ""
    for _ in range(OPEN_ATTEMPTS):
        try:
            res = subprocess.run(open_argv(path), capture_output=True, text=True, env=clean_env(), timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            err = str(exc)
            break
        if res.returncode == 0:
            return ok
        err = res.stderr.strip() or f"open exited with {res.returncode}"
        # -1712: the Apple event timed out, typically while Terminal is still busy opening the windows
        # before this one. It may yet handle the late event: only open again if the script did not run,
        # so a session is never opened twice
        if "-1712" not in err:
            break
        if _ran(path, RAN_WAIT_S):
            return ok
    try:
        os.unlink(path)
    except OSError:
        pass
    return f"ERROR {item.session_id[:8]}: Terminal could not be opened ({err})"


def _open_in_iterm(item: LaunchItem) -> tuple[str, bool]:
    """(result line, permission refused)."""
    try:
        res = subprocess.run(iterm_argv(item), capture_output=True, text=True, env=clean_env(),
                             timeout=OSASCRIPT_TIMEOUT)
    except subprocess.TimeoutExpired:
        return "", True  # an unanswered permission prompt
    except OSError as exc:
        return f"ERROR {item.session_id[:8]}: osascript: {exc}", False
    if res.returncode == 0:
        return f"opened in iTerm: {item.session_id[:8]}", False
    if is_permission_error(res.stderr):
        return "", True
    return f"ERROR {item.session_id[:8]}: {explain_osascript_error(res.stderr, 'iterm')}", False


def launch(items: list[LaunchItem], keep_open: bool, preferred: str = "auto", dry_run: bool = False) -> list[str]:
    app = preferred if preferred in ("terminal", "iterm") else ("iterm" if iterm_installed() else "terminal")
    out = []
    refused = False
    for item in items:
        if dry_run:
            if app == "iterm":
                out.append(f"osascript <iTerm script> {shlex.quote(_cwd(item))} {shlex.quote(item.command_line())}")
            else:
                body = command_script(item, keep_open).splitlines()[4:]  # from the cd on
                out.append("open -a Terminal <script: " + " ; ".join(body) + ">")
            continue
        if app == "iterm" and not refused:
            line, refused = _open_in_iterm(item)
            if not refused:
                out.append(line)
                continue
            out.append("note: macOS did not allow controlling iTerm (System Settings → Privacy & Security → "
                       "Automation); using Terminal instead")
        out.append(_open_in_terminal(item, keep_open))
    return out


def is_permission_error(stderr: str) -> bool:
    return "-1743" in stderr or "-1712" in stderr or "Not authorized" in stderr or "not allowed" in stderr.lower()


def explain_osascript_error(stderr: str, app: str) -> str:
    target = "iTerm" if app == "iterm" else "Terminal"
    if is_permission_error(stderr):
        return (f"macOS blocked controlling {target}. Allow it in System Settings → Privacy & Security → "
                f"Automation (enable {target} under the app running clai-reopen), then try again.")
    if "-1728" in stderr or "-600" in stderr or "isn't running" in stderr or "Can't get application" in stderr:
        return f"{target} could not be started or found ({stderr.strip()})"
    return f"osascript: {stderr.strip()}"
