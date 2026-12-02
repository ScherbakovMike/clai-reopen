"""`claude-reopen doctor`: what was found where, and what will be used to open terminals."""

from __future__ import annotations

import platform
import shutil
import sys

from claude_reopen import __version__, autostart, config, hook, paths
from claude_reopen.detect.store import Store
from claude_reopen.model import now_ms
from claude_reopen.util import fmt_time


def run_doctor(args) -> int:
    cfg = config.load()
    now = now_ms()
    print(f"claude-reopen {__version__} on {platform.platform()} (python {sys.version.split()[0]})")
    print(f"config: {config.config_path()}")
    print(f"state:  {paths.state_dir()}")
    print(f"autostart: {autostart.status()}")

    running_before: set[str] = set()
    if sys.platform == "win32":
        from claude_reopen.launch.windows import find_wt, windows_shell

        print(f"terminal: Windows Terminal = {find_wt() or 'not found'}; shell = {windows_shell(cfg['terminal'].get('windows_shell', 'auto'))}")
        if cfg.get("wsl", {}).get("enabled", True) and not getattr(args, "no_wsl", False):
            from claude_reopen.sources.wsl import running_distros

            running_before = running_distros()
    elif sys.platform == "darwin":
        from claude_reopen.launch.macos import iterm_installed

        print(f"terminal: {'iTerm2' if iterm_installed() else 'Terminal.app'}")
    else:
        from claude_reopen.launch.linux import detect_terminal, has_display

        print(f"terminal: {detect_terminal(cfg['terminal'].get('linux', 'auto')) or 'none'}"
              f"; display: {'yes' if has_display() else 'no (tmux fallback)'}"
              f"; wt.exe: {shutil.which('wt.exe') or 'no'}")

    from claude_reopen.sources import discover

    store = Store()
    sources = discover(cfg, store, include_wsl=not getattr(args, "no_wsl", False))
    if sys.platform == "win32" and cfg.get("wsl", {}).get("enabled", True) and not getattr(args, "no_wsl", False):
        import fnmatch

        from claude_reopen.sources.wsl import list_distros

        known = store.load().get("wsl_known", {})
        excludes = [str(x).lower() for x in cfg.get("wsl", {}).get("exclude", [])]
        for d in list_distros():
            if any(fnmatch.fnmatch(d.name.lower(), p) for p in excludes):
                what = "excluded by config"
            elif d.name in known:
                users = ", ".join(known[d.name].get("users") or [])
                what = f"Claude users: {users}" if users else "no Claude found (not re-checked for a while)"
            else:
                what = "not scanned"
            print(f"  WSL distro {d.name}: {'running' if d.name in running_before else 'stopped'} before scan; {what}")
    for s in sources:
        env = s.env
        print(f"\n[{env.env_id}] {env.label}")
        print(f"  claude dir: {env.claude_dir}  (exists: {env.claude_dir.is_dir()})")
        try:
            reg = s.registry()
            epoch, alive = s.epoch_and_liveness(reg)
            tfs = s.transcripts()
            print(f"  epoch start: {fmt_time(epoch, now)}{'  (was stopped)' if s.was_stopped else ''}")
            print(f"  registry entries: {len(reg)} ({sum(alive.values())} alive); transcripts: {len(tfs)}")
            print(f"  claude command: {s.claude_command()}")
            print(f"  tracking hook: {'installed' if hook.is_installed(hook.settings_path_for(env)) else 'not installed'}")
            snap = store.load().get("snapshots", {}).get(env.env_id, {})
            cur = snap.get("current")
            if cur:
                print(f"  last snapshot: {fmt_time(cur['taken_at'], now)} ({len(cur.get('sessions', {}))} live)")
        except Exception as exc:
            print(f"  ERROR {exc}")
    return 0
