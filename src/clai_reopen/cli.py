"""Command line interface: `clai-reopen <command>`."""

from __future__ import annotations

import argparse
import io
import json
import logging
import logging.handlers
import os
import sys
from pathlib import Path

from clai_reopen import AUTHOR, AUTHOR_WEBSITE, REPO_URL, __version__, config, paths
from clai_reopen.model import (
    ST_INTERRUPTED,
    ST_RUNNING,
    Candidate,
    EnvScan,
    now_ms,
)
from clai_reopen.sysinfo.winapi import ProcInfo
from clai_reopen.util import fmt_time


class _LogFileHandler(logging.handlers.RotatingFileHandler):
    """1 MB x 3 rotation for the resident agent's log. On Windows the rename fails while another
    clai-reopen process has the file open: then keep appending instead of dropping records."""

    def doRollover(self) -> None:
        try:
            super().doRollover()
        except OSError:
            if self.stream is None:
                self.stream = self._open()


def _setup_logging(verbose: bool) -> None:
    handlers: list[logging.Handler] = []
    try:
        paths.state_dir().mkdir(parents=True, exist_ok=True)
        fh = _LogFileHandler(paths.log_file(), maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        fh.setLevel(logging.INFO)
        handlers.append(fh)
    except OSError:
        pass
    if verbose and sys.stderr is not None:
        sh = logging.StreamHandler()
        sh.setLevel(logging.DEBUG)
        handlers.append(sh)
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def do_scan(args, want_all: bool = True, progress=None) -> tuple[dict, list[EnvScan]]:
    from clai_reopen.detect.scan import scan_all
    from clai_reopen.detect.store import Store
    from clai_reopen.sources import discover

    cfg = config.load()
    store = Store()
    sources = discover(cfg, store, include_wsl=not getattr(args, "no_wsl", False),
                       env_filter=getattr(args, "env", None))
    return cfg, scan_all(cfg, store, sources, want_all=want_all, progress=progress)


def _cand_json(c: Candidate) -> dict:
    return {
        "env_id": c.env.env_id,
        "env": c.env.label,
        "tool": c.tool,
        "session_id": c.session_id,
        "state": c.state,
        "tier": c.tier,
        "title": c.title,
        "cwd": c.cwd,
        "git_branch": c.git_branch,
        "last_active_ms": c.last_active_ms,
        "status_at_end": c.status_at_end,
        "reasons": c.reasons,
        "preselect": c.preselect,
    }


def cmd_list(args) -> int:
    _, scans = do_scan(args, want_all=args.all)
    now = now_ms()
    if args.json:
        out = []
        for s in scans:
            out.append({
                "env_id": s.env.env_id,
                "env": s.env.label,
                "tools": s.tools,
                "epoch_ms": s.epoch_ms,
                "prev_epoch_end_ms": s.prev_epoch_end_ms,
                "was_stopped": s.was_stopped,
                "errors": s.errors,
                "candidates": [_cand_json(c) for c in s.candidates],
                "sessions": [_cand_json(c) for c in s.sessions] if args.all else [],
            })
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return 0
    any_found = False
    for s in scans:
        print(f"\n{s.env.label}  [{s.env.env_id}]")
        print(f"  current epoch since {fmt_time(s.epoch_ms, now)}; previous activity ended {fmt_time(s.prev_epoch_end_ms, now)}"
              + ("  (distro was stopped)" if s.was_stopped else ""))
        for e in s.errors:
            print(f"  ! {e}")
        rows = s.sessions if args.all else [c for c in s.candidates if args.verbose or c.state == ST_INTERRUPTED]
        if not rows:
            print("  (nothing to reopen)" if not args.all else "  (no sessions)")
        for c in rows:
            any_found = any_found or c.state == ST_INTERRUPTED
            tier = c.tier or "-"
            branch = f" [{c.git_branch}]" if c.git_branch else ""
            print(f"  {tier} {c.state:<11} {c.tool:<6} {c.session_id[:8]}  {c.title[:56]:<56}  {c.cwd}{branch}  "
                  f"(last {fmt_time(c.last_active_ms, now)}{', was ' + c.status_at_end if c.status_at_end else ''})")
            if args.verbose:
                for r in c.reasons:
                    print(f"        - {r}")
    if not args.all and not any_found:
        print("\nNo interrupted sessions found.")
    return 0


def _select(scans: list[EnvScan], ids: list[str], tiers: set[str], include_all_states: bool) -> list[Candidate]:
    if not ids:
        return [c for s in scans for c in s.candidates
                if c.tier in tiers and (include_all_states or c.state == ST_INTERRUPTED)]
    pool: dict[tuple[str, str], Candidate] = {}
    for s in scans:
        for c in [*s.candidates, *s.sessions]:
            pool.setdefault(c.key, c)
    chosen = []
    for i in ids:
        env_part, _, sid_part = i.rpartition("/")
        matches = [c for c in pool.values() if c.session_id.startswith(sid_part.lower())
                   and (not env_part or env_part.lower() in c.env.env_id.lower())]
        if len(matches) != 1:
            raise SystemExit(f"'{i}' matches {len(matches)} sessions; use more characters or ENV/ID")
        chosen.append(matches[0])
    return chosen


def cmd_open(args) -> int:
    from clai_reopen.launch import claude_commands, open_sessions

    cfg, scans = do_scan(args, want_all=bool(args.ids))
    tiers: set[str] = {t.strip() for t in (args.tier or "A,B").upper().split(",") if t.strip()}
    chosen = _select(scans, args.ids, tiers, include_all_states=False)
    running = [c for c in chosen if c.state == ST_RUNNING]
    if running and not args.force:
        for c in running:
            print(f"skipping {c.session_id[:8]} ({c.title}): already running (use --force to open a second copy)")
        chosen = [c for c in chosen if c.state != ST_RUNNING]
    if not chosen:
        print("Nothing to open.")
        return 0
    results = open_sessions(chosen, cfg, claude_commands(scans), dry_run=args.dry_run)
    for r in results:
        print(r)
    return 0 if all(not r.startswith("ERROR") for r in results) else 1


def cmd_dismiss(args) -> int:
    from clai_reopen.detect.store import Store

    _, scans = do_scan(args, want_all=True)
    chosen = _select(scans, args.ids, {"A", "B", "C"}, include_all_states=True)
    Store().mark_dismissed([c.key for c in chosen], now_ms())
    print(f"Dismissed {len(chosen)} session(s).")
    return 0


def cmd_snapshot(args) -> int:
    from clai_reopen.detect.scan import snapshot_all
    from clai_reopen.detect.store import Store
    from clai_reopen.sources import discover

    cfg = config.load()
    store = Store()
    n = snapshot_all(discover(cfg, store, boot_stopped=False), store)
    print(f"Snapshot saved: {n} live session(s).")
    return 0


def cmd_gui(args) -> int:
    windowed = windowed_program()
    if windowed:  # typed in a terminal: the windowed program opens it, and the terminal is free at once
        from clai_reopen.update import spawn_detached

        spawn_detached([*windowed, *(getattr(args, "raw_argv", None) or ["gui"])])
        return 0
    from clai_reopen.gui.app import run_gui

    return run_gui(autostart=args.autostart, demo=args.demo, theme=args.theme, view=args.view)


def cmd_agent(args) -> int:
    from clai_reopen.agent import run_agent

    if args.background:  # started again by the Windows installer after an update: back into the tray
        return run_agent(autostart=True, show_window=not args.no_window, offer=False)
    return run_agent(autostart=args.autostart, show_window=not args.no_window)


def cmd_installer(args) -> int:
    from clai_reopen import installer

    return installer.run(args.action)


def cmd_elevated_write(args) -> int:
    from clai_reopen import rights

    return rights.run_job(args.job, args.sha256)


def cmd_update(args) -> int:
    from clai_reopen import instance, update

    try:
        rel = update.check(force=True)
    except update.UpdateError as exc:
        print(f"clai-reopen: {exc}", file=sys.stderr)
        return 1
    if rel is None:
        print(f"clai-reopen {__version__} is up to date.")
        return 0
    print(f"clai-reopen {rel.version} is available (this is {__version__}): {rel.page}")
    plan = update.plan_for(rel)
    if not args.install:
        print("Install it with:  clai-reopen update --install" if plan.automatic else plan.reason)
        return 0
    asset = plan.asset
    if asset is None:
        print(plan.reason, file=sys.stderr)
        return 1
    size = f" ({asset.size / 1e6:.0f} MB)" if asset.size else ""
    if not args.yes:
        if sys.stdin is None or not sys.stdin.isatty():
            print("clai-reopen: add --yes to install without asking", file=sys.stderr)
            return 2
        print(plan.describe())
        if input(f"Download {asset.name}{size} from GitHub and install it? [y/N] ").strip().lower() not in (
                "y", "yes"):
            return 1
    tty = sys.stdout is not None and sys.stdout.isatty()

    def progress(done: int, total: int) -> None:
        if tty and total:
            print(f"\rDownloading {asset.name}: {100 * done // total}%", end="", flush=True)

    try:
        file = update.download(rel, asset, progress)
        if tty:
            print()
        print(f"Downloaded and checked {file}")
        outcome = update.install(plan, file, rel.version, quiet=args.quiet)
    except update.UpdateError as exc:
        if tty:
            print()  # end the progress line
        print(f"clai-reopen: {exc}", file=sys.stderr)
        return 1
    if outcome == "started":
        print("The installer is running: it closes clai-reopen and starts it again when it's done.")
        return 0
    print(f"clai-reopen {rel.version} is installed.")
    if instance.ask_running_window_to_restart():  # the open window or the background watcher: still the old one
        print("The running clai-reopen restarts with the new version.")
    return 0


def cmd_hook(args) -> int:
    from clai_reopen.hook import hook_cli

    return hook_cli(args)


def cmd_retention(args) -> int:
    from clai_reopen.retention import retention_cli

    return retention_cli(args)


def cmd_autostart(args) -> int:
    from clai_reopen import autostart

    if args.action == "enable":
        print(autostart.enable())
    elif args.action == "disable":
        print(autostart.disable())
    else:
        print(autostart.status())
    return 0


def cmd_doctor(args) -> int:
    from clai_reopen.doctor import run_doctor

    return run_doctor(args)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="clai-reopen",
                                description="Find the AI CLI sessions (Claude Code, Codex, Antigravity) that were "
                                            "open before a restart and reopen them.",
                                epilog=f"Made by {AUTHOR} ({AUTHOR_WEBSITE}). Source, releases and issues: {REPO_URL}")
    p.add_argument("--version", action="version", version=f"clai-reopen {__version__}")
    p.add_argument("-v", "--verbose", action="store_true", help="show reasons and debug logging")
    # -v also after the command (`clai-reopen list -v`); SUPPRESS keeps a top-level -v when it's absent here
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS,
                        help="show reasons and debug logging")
    sub = p.add_subparsers(dest="command")

    def add(name: str, **kw) -> argparse.ArgumentParser:
        return sub.add_parser(name, parents=[common], **kw)

    def scan_opts(sp):
        sp.add_argument("--no-wsl", action="store_true", help="skip WSL distros / the Windows host")
        sp.add_argument("--env", help="only environments whose id contains this text (others are not scanned; "
                                      "e.g. win: skips every WSL distro)")

    sp = add("list", help="list interrupted (or all) sessions")
    sp.add_argument("--all", action="store_true", help="all recent sessions, not just interrupted ones")
    sp.add_argument("--json", action="store_true", help="machine-readable output")
    scan_opts(sp)
    sp.set_defaults(func=cmd_list)

    sp = add("open", help="reopen interrupted sessions (default: tiers A,B) or the given ids")
    sp.add_argument("ids", nargs="*", help="session id prefixes, optionally ENV/ID")
    sp.add_argument("--tier", help="comma-separated tiers to open when no ids are given (default A,B)")
    sp.add_argument("--dry-run", action="store_true", help="print the commands instead of running them")
    sp.add_argument("--force", action="store_true", help="also open sessions that are already running")
    scan_opts(sp)
    sp.set_defaults(func=cmd_open)

    sp = add("dismiss", help="stop offering the given sessions")
    sp.add_argument("ids", nargs="+", help="session id prefixes, optionally ENV/ID")
    scan_opts(sp)
    sp.set_defaults(func=cmd_dismiss)

    sp = add("snapshot", help="record which sessions are live right now")
    sp.set_defaults(func=cmd_snapshot)

    sp = add("gui", help="open the window")
    sp.add_argument("--autostart", action="store_true", help="only show the window if there is something to reopen")
    sp.add_argument("--demo", action="store_true", help="show made-up sessions (screenshots, trying the UI)")
    sp.add_argument("--theme", choices=["auto", "light", "dark"], help="override the theme setting")
    sp.add_argument("--view", choices=["before", "all"], default="before", help="which list to open on")
    sp.set_defaults(func=cmd_gui)

    sp = add("agent", help="sign-in agent: offer to reopen, then keep snapshotting in the background")
    sp.add_argument("--autostart", action="store_true",
                    help="started at sign-in: only show the window if there is something to reopen")
    sp.add_argument("--no-window", action="store_true", help="never show the window")
    sp.add_argument("--background", action="store_true",
                    help="start in the tray without offering anything (the window opens from the icon)")
    sp.set_defaults(func=cmd_agent)

    # run by the Windows installer (MSI), not listed in the help
    sp = sub.add_parser("installer", parents=[common])
    sp.add_argument("action", choices=["close", "finish", "remove"])
    sp.set_defaults(func=cmd_installer)

    # run with administrator rights by the window, for settings files this user may not change (rights.py)
    sp = sub.add_parser("elevated-write", parents=[common])
    sp.add_argument("job")
    sp.add_argument("sha256")
    sp.set_defaults(func=cmd_elevated_write)

    sp = add("hook", help="optional Claude Code tracking hook (SessionStart/SessionEnd)")
    sp.add_argument("action", choices=["install", "uninstall", "status"], help="what to do with the hook")
    sp.add_argument("--env", help="only environments whose id contains this text (default: every reachable "
                                      "environment)")
    sp.set_defaults(func=cmd_hook)

    sp = add("retention", help="how long Claude Code keeps sessions before it deletes them")
    sp.add_argument("action", nargs="?", choices=["status", "keep"], default="status",
                    help="show it (default), or keep sessions longer (cleanupPeriodDays in the user's "
                         "settings.json)")
    sp.add_argument("--days", type=int, default=None, help="with keep: how many days (default: 36500, 100 years)")
    sp.add_argument("--env", help="only environments whose id contains this text")
    sp.set_defaults(func=cmd_retention)

    sp = add("autostart", help="start the agent at sign-in (per user, no admin rights)")
    sp.add_argument("action", choices=["enable", "disable", "status"],
                    help="turn startup at sign-in on or off, or show it")
    sp.set_defaults(func=cmd_autostart)

    sp = add("update", help="check GitHub for a new version, and install it")
    sp.add_argument("--install", action="store_true",
                    help="download the new version, check its SHA-256, and install it the way this copy was "
                         "installed")
    sp.add_argument("--yes", action="store_true", help="install without asking")
    sp.add_argument("--quiet", action="store_true", help="Windows: run the installer without its windows")
    sp.set_defaults(func=cmd_update)

    sp = add("doctor", help="diagnose discovery, terminals and hooks")
    scan_opts(sp)
    sp.set_defaults(func=cmd_doctor)
    sub.metavar = "{" + ",".join(c for c in sub.choices if c not in ("installer", "elevated-write")) + "}"
    return p


def _safe_output() -> None:
    """Session titles and paths can hold any character. A redirected stdout on Windows uses the ANSI code
    page (e.g. cp1251), which can't encode many of them: write UTF-8 to pipes and files, and replace
    what a console can't show instead of crashing."""
    for stream in (sys.stdout, sys.stderr):
        if not isinstance(stream, io.TextIOWrapper):
            continue  # pythonw / the windowed build has no console streams (None)
        try:
            if stream.isatty():
                stream.reconfigure(errors="replace")
            else:
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


LAUNCHER_ENV_PREFIX = "_PYI_"
LIBRARY_PATH = "LD_LIBRARY_PATH"


def forget_launcher_env() -> None:
    """A built clai-reopen (a PyInstaller one-file program) is started by a small launcher that unpacks it
    and tells it where, in _PYI_* variables. A program started from here would inherit them, and if it is
    clai-reopen again from the same path (the restart after an update, the watcher the installer starts,
    clai-reopen typed in a terminal this window opened), its launcher would take itself for a part of this
    process: it would run this process's unpacked copy, the old version's code, from a folder that is
    deleted when this process ends, and this process's launcher couldn't delete it. Without them, every
    program started from here starts on its own.

    On Linux the launcher also puts its unpacked libraries first in LD_LIBRARY_PATH (keeping the original
    in LD_LIBRARY_PATH_ORIG). This process loaded them at its start; a program started from here (dnf, a
    terminal) must get the system's own, or it breaks: Fedora's dnf failed on the bundled, older OpenSSL.
    (Tk's TCL_LIBRARY and TK_LIBRARY stay: this process's Tk reads them later. The terminals it opens
    don't get them, see launch.envclean.)"""
    for key in [k for k in os.environ if k.startswith(LAUNCHER_ENV_PREFIX)]:
        del os.environ[key]
    if getattr(sys, "frozen", False):
        original = os.environ.pop(LIBRARY_PATH + "_ORIG", None)
        if original is not None:
            os.environ[LIBRARY_PATH] = original
        else:
            os.environ.pop(LIBRARY_PATH, None)


CONSOLE_PROGRAM = "clai-reopen.exe"
WINDOWED_PROGRAM = "clai-reopen-gui.exe"
_windowed = False  # True in the windowed program (gui_main): it never hands the window on
NO_COMMAND_HINT = "To open the window: clai-reopen gui"


def windowed_program() -> list[str] | None:
    """Windows has two programs: clai-reopen.exe for a terminal, clai-reopen-gui.exe for the window. Asked
    for the window, the console program starts the windowed one instead of opening it itself: a window
    opened by a console program keeps the terminal busy until it closes, or a black console window next to
    it when there was no terminal. The command to start it, or None where there's nothing to hand over to
    (in the windowed program, on Linux and macOS, `python -m clai_reopen`). pipx and uv make the same two
    programs, small launchers that run Python with their own path as sys.argv[0]."""
    if sys.platform != "win32" or _windowed:
        return None
    me = Path(sys.executable if getattr(sys, "frozen", False) else sys.argv[0])
    if me.name.lower() != CONSOLE_PROGRAM:
        return None
    gui = me.with_name(WINDOWED_PROGRAM)
    return [str(gui)] if gui.is_file() else None


def _is_launcher(name: str) -> bool:
    """A program whose only job is to start the real one and wait for it: a built clai-reopen's one-file
    launcher, a venv's python.exe (which starts the base Python), pipx's and uv's clai-reopen.exe."""
    name = name.lower()
    return name.endswith(".exe") and name.startswith(("clai-reopen", "python")) or name == "py.exe"


def only_us_on_console(console: set[int], me: int, procs: list[ProcInfo]) -> bool:
    """Whether the programs on a console are this one and the launchers that started it, and nothing else
    (no shell). Only ancestors that are on the console count as launchers, which also keeps a reused
    parent pid out."""
    by_pid = {p.pid: p for p in procs}
    ours, pid = {me}, me
    for _ in range(4):
        parent = by_pid.get(by_pid[pid].ppid) if pid in by_pid else None
        if parent is None or parent.pid in ours or parent.pid not in console or not _is_launcher(parent.exe):
            break
        ours.add(parent.pid)
        pid = parent.pid
    return not console - ours


def console_made_for_us() -> bool:
    """Windows: whether this program's console was made just for it, as for a double click in Explorer,
    Win+R or a shortcut, rather than a terminal it was typed in. Then nobody would read printed help: the
    console closes as soon as the program ends. A terminal's shell is on the same console; when
    double-clicked, only this program and its launchers are."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    from clai_reopen.sysinfo import winapi

    pids = (wintypes.DWORD * 16)()
    count = ctypes.windll.kernel32.GetConsoleProcessList(pids, len(pids))
    if not 0 < count <= len(pids):
        return False  # no console at all, or too many programs on it for a console of our own
    return only_us_on_console(set(pids[:count]), os.getpid(), winapi.list_processes())


def main(argv: list[str] | None = None) -> int:
    forget_launcher_env()
    _safe_output()
    parser = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        if not console_made_for_us():
            print(NO_COMMAND_HINT + "\n")
            parser.print_help()
            return 0
        args = parser.parse_args([*argv, "gui"])  # double-clicked: what was meant is the window
    args.raw_argv = argv or ["gui"]  # what to hand to the windowed program (cmd_gui)
    _setup_logging(args.verbose)
    if args.command not in ("installer", "elevated-write"):
        from clai_reopen import update

        update.wait_for_previous()  # started again after an update: let the old copy exit first
        try:
            update.cleanup_after_update()
        except OSError:
            logging.getLogger(__name__).debug("cleanup after an update failed", exc_info=True)
    return int(args.func(args) or 0)


def gui_main() -> int:
    """Entry point of the windowed executable (no console): the window, or a command run without one."""
    global _windowed
    _windowed = True
    argv = sys.argv[1:]
    if not argv:
        argv = ["gui"]
    try:
        return main(argv)
    except SystemExit as e:
        return int(e.code or 0) if isinstance(e.code, int) else 1
