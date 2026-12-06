"""Linux terminal emulators (also used inside WSL when wt.exe is not reachable)."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess

from clai_reopen.launch.envclean import spawn
from clai_reopen.launch.spec import LaunchItem

# name -> builder(item, keep_open) -> argv. cwd is also passed to Popen as a fallback.
KNOWN = [
    "ptyxis", "gnome-terminal", "konsole", "xfce4-terminal", "kitty", "wezterm", "alacritty", "foot",
    "tilix", "ghostty", "mate-terminal", "lxterminal", "terminator", "xterm", "x-terminal-emulator",
]


def _argv(exe: str, item: LaunchItem, keep_open: bool) -> list[str]:
    """exe is a terminal name or path ($TERMINAL may be absolute); its basename picks the syntax."""
    cmd = item.posix_argv(keep_open)
    t, cwd = item.title, item.cwd or os.path.expanduser("~")
    term = os.path.basename(exe)
    return [exe, *_args(term, t, cwd, cmd)[1:]]


def _args(term: str, t: str, cwd: str, cmd: list[str]) -> list[str]:
    if term == "gnome-terminal":
        return [term, "--tab", f"--title={t}", f"--working-directory={cwd}", "--", *cmd]
    if term == "ptyxis":
        return [term, "--tab", "-d", cwd, "--", *cmd]
    if term == "konsole":
        return [term, "--new-tab", "--workdir", cwd, "-p", f"tabtitle={t}", "-e", *cmd]
    if term == "xfce4-terminal":  # see _xfce_argv
        return [term, "--disable-server", f"--title={t}", f"--working-directory={cwd}", "-x", *cmd]
    if term == "mate-terminal":
        return [term, "--tab", f"--title={t}", f"--working-directory={cwd}", "-x", *cmd]
    if term == "kitty":
        return [term, "--directory", cwd, "--title", t, *cmd]
    if term == "wezterm":
        return [term, "start", "--cwd", cwd, "--", *cmd]
    if term == "alacritty":
        return [term, "--working-directory", cwd, f"--title={t}", "-e", *cmd]  # a title may start with '-'
    if term == "foot":
        return [term, f"--working-directory={cwd}", f"--title={t}", *cmd]
    if term == "ghostty":
        return [term, f"--working-directory={cwd}", f"--title={t}", "-e", *cmd]
    if term == "tilix":
        return [term, "--working-directory", cwd, "--title", t, "-e", shlex.join(cmd)]
    if term == "lxterminal":
        return [term, f"--working-directory={cwd}", f"--title={t}", "-e", *cmd]
    if term == "terminator":
        return [term, f"--working-directory={cwd}", f"--title={t}", "-x", *cmd]
    # xterm, x-terminal-emulator and unknown $TERMINAL values: -e + Popen(cwd)
    return [term, "-T", t, "-e", *cmd] if term == "xterm" else [term, "-e", *cmd]


def terminal_args(term: str, title: str, cwd: str, cmd: list[str]) -> list[str]:
    """The argv that opens `cmd` in terminal `term` (a name), in folder cwd."""
    return _args(term, title, cwd, cmd)


def has_display() -> bool:
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def detect_terminal(preferred: str = "auto") -> str | None:
    if preferred and preferred != "auto":
        return preferred
    env_term = os.environ.get("TERMINAL")
    if env_term and shutil.which(env_term):
        return env_term  # kept whole: an absolute path need not be on PATH
    desktop = (os.environ.get("XDG_CURRENT_DESKTOP") or "").lower()
    by_desktop = []
    if "gnome" in desktop or "unity" in desktop or "ubuntu" in desktop:
        by_desktop = ["ptyxis", "gnome-terminal"]
    elif "kde" in desktop:
        by_desktop = ["konsole"]
    elif "xfce" in desktop:
        by_desktop = ["xfce4-terminal"]
    elif "mate" in desktop:
        by_desktop = ["mate-terminal"]
    elif "lxde" in desktop or "lxqt" in desktop:
        by_desktop = ["lxterminal", "qterminal"]
    for name in [*by_desktop, *KNOWN]:
        if shutil.which(name):
            return name
    return None


def build_argv(term: str, item: LaunchItem, keep_open: bool) -> list[str]:
    return _argv(term, item, keep_open)


def _xfce_argv(exe: str, items: list[LaunchItem], keep_open: bool) -> list[str]:
    """xfce4-terminal: all sessions as the tabs of one new window, in one call of its own process.
    Opened one by one with --tab, a new window gets an extra empty shell tab and calls made together each
    open a window; --window adds an empty window too; and a call handed to a terminal that is already
    running spreads its tabs over that terminal's windows. The first tab's options come before any --tab."""
    argv = [exe, "--disable-server"]
    for n, item in enumerate(items):
        argv += [*(["--tab"] if n else []), f"--title={item.title}",
                 f"--working-directory={item.cwd or os.path.expanduser('~')}",
                 f"--command={shlex.join(item.posix_argv(keep_open))}"]  # -x would take the rest of the line
    return argv


def launch(items: list[LaunchItem], keep_open: bool, preferred: str = "auto", dry_run: bool = False) -> list[str]:
    from clai_reopen.launch import tmux

    term = detect_terminal(preferred)
    if term is None or os.path.basename(term) == "tmux" or not has_display():
        return tmux.launch(items, keep_open, dry_run=dry_run)
    if os.path.basename(term) == "xfce4-terminal":
        argv = _xfce_argv(term, items, keep_open)
        if dry_run:
            return [subprocess.list2cmdline(argv)]
        try:
            spawn(argv, start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL)
            return [f"opened in {term}: {it.env.label} {it.session_id[:8]} {it.title}" for it in items]
        except OSError as exc:
            return [f"ERROR {it.session_id[:8]}: {term}: {exc}" for it in items]
    out = []
    for item in items:
        argv = build_argv(term, item, keep_open)
        cwd = item.cwd if item.cwd and os.path.isdir(item.cwd) else None
        if dry_run:
            out.append(subprocess.list2cmdline(argv))
            continue
        try:
            spawn(argv, cwd=cwd, start_new_session=True, stdin=subprocess.DEVNULL,
                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            out.append(f"opened in {term}: {item.env.label} {item.session_id[:8]} {item.title}")
        except OSError as exc:
            out.append(f"ERROR {item.session_id[:8]}: {term}: {exc}")
    return out
