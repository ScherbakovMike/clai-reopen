"""macOS: Terminal.app or iTerm2 via osascript. Values arrive as argv, so no AppleScript escaping."""

from __future__ import annotations

import os
import shlex
import subprocess

from clai_reopen.launch.envclean import clean_env
from clai_reopen.launch.spec import LaunchItem

TERMINAL_SCRIPT = """
on run argv
  set theCwd to item 1 of argv
  set theCmd to item 2 of argv
  tell application "Terminal"
    activate
    do script "cd " & quoted form of theCwd & " && " & theCmd
  end tell
end run
"""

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


def iterm_installed() -> bool:
    return os.path.isdir("/Applications/iTerm.app") or os.path.isdir(os.path.expanduser("~/Applications/iTerm.app"))


def build_argv(item: LaunchItem, keep_open: bool, app: str) -> list[str]:
    # Terminal/iTerm already run an interactive login shell: just run claude in it.
    cmd = item.command_line()
    script = ITERM_SCRIPT if app == "iterm" else TERMINAL_SCRIPT
    return ["osascript", "-e", script, item.cwd or os.path.expanduser("~"), cmd]


def launch(items: list[LaunchItem], keep_open: bool, preferred: str = "auto", dry_run: bool = False) -> list[str]:
    app = preferred if preferred in ("terminal", "iterm") else ("iterm" if iterm_installed() else "terminal")
    out = []
    for item in items:
        argv = build_argv(item, keep_open, app)
        if dry_run:
            out.append(f"osascript <{app} script> {shlex.quote(argv[3])} {shlex.quote(argv[4])}")
            continue
        try:
            # an unanswered macOS permission prompt holds osascript; Apple events time out after 2 min anyway
            res = subprocess.run(argv, capture_output=True, text=True, env=clean_env(), timeout=150)
        except subprocess.TimeoutExpired:
            out.append(f"ERROR {item.session_id[:8]}: {explain_osascript_error('timed out (-1712)', app)}")
            continue
        if res.returncode == 0:
            out.append(f"opened in {app}: {item.session_id[:8]} {item.title}")
        else:
            out.append(f"ERROR {item.session_id[:8]}: {explain_osascript_error(res.stderr, app)}")
    return out


def explain_osascript_error(stderr: str, app: str) -> str:
    target = "iTerm" if app == "iterm" else "Terminal"
    if "-1743" in stderr or "-1712" in stderr or "Not authorized" in stderr or "not allowed" in stderr.lower():
        return (f"macOS blocked controlling {target}. Allow it in System Settings → Privacy & Security → "
                f"Automation (enable {target} under the app running clai-reopen), then try again.")
    if "-1728" in stderr or "-600" in stderr or "isn't running" in stderr or "Can't get application" in stderr:
        return f"{target} could not be started or found ({stderr.strip()})"
    return f"osascript: {stderr.strip()}"
