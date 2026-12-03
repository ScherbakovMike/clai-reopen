"""`clai-reopen doctor`: what was found where, and what will be used to open terminals."""

from __future__ import annotations

import platform
import shutil
import sys

from clai_reopen import __version__, autostart, config, hook, paths
from clai_reopen import tools as tools_mod
from clai_reopen.detect.store import Store
from clai_reopen.model import now_ms
from clai_reopen.util import fmt_time


def run_doctor(args) -> int:
    cfg = config.load()
    now = now_ms()
    print(f"clai-reopen {__version__} on {platform.platform()} (python {sys.version.split()[0]})")
    print(f"config: {config.config_path()}")
    print(f"state:  {paths.state_dir()}")
    print(f"autostart: {autostart.status()}")

    running_before: set[str] = set()
    if sys.platform == "win32":
        from clai_reopen.launch.windows import find_wt, windows_shell

        print(f"terminal: Windows Terminal = {find_wt() or 'not found'}; shell = {windows_shell(cfg['terminal'].get('windows_shell', 'auto'))}")
        if cfg.get("wsl", {}).get("enabled", True) and not getattr(args, "no_wsl", False):
            from clai_reopen.sources.wsl import running_distros

            running_before = running_distros()
    elif sys.platform == "darwin":
        from clai_reopen.launch.macos import iterm_installed

        print(f"terminal: {'iTerm2' if iterm_installed() else 'Terminal.app'}")
    else:
        from clai_reopen.launch.linux import detect_terminal, has_display

        print(f"terminal: {detect_terminal(cfg['terminal'].get('linux', 'auto')) or 'none'}"
              f"; display: {'yes' if has_display() else 'no (tmux fallback)'}"
              f"; wt.exe: {shutil.which('wt.exe') or 'no'}")

    from clai_reopen.sources import discover

    store = Store()
    env_filter = getattr(args, "env", None)
    sources = discover(cfg, store, include_wsl=not getattr(args, "no_wsl", False), env_filter=env_filter)
    if sys.platform == "win32" and cfg.get("wsl", {}).get("enabled", True) and not getattr(args, "no_wsl", False):
        import fnmatch

        from clai_reopen.sources.wsl import distro_may_match, list_distros

        known = store.load().get("wsl_known", {})
        excludes = [str(x).lower() for x in cfg.get("wsl", {}).get("exclude", [])]
        for d in list_distros():
            if any(fnmatch.fnmatch(d.name.lower(), p) for p in excludes):
                what = "excluded by config"
            elif not distro_may_match(env_filter, d.name):
                what = "skipped (--env)"
            elif d.name in known:
                users = ", ".join(known[d.name].get("users") or [])
                what = f"users with CLI data: {users}" if users else "no CLI data found (not re-checked for a while)"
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
            for tool in tools_mod.TOOLS:
                if tool.name == "claude" or (s.tools is not None and tool.name not in s.tools):
                    continue
                if tool.present(env):
                    print(f"  {tool.label}: {tool.data_dir(env)}; command: {s.tool_command(tool.name)}")
            print(f"  tracking hook: {'installed' if hook.is_installed(hook.settings_path_for(env)) else 'not installed'}")
            snaps = store.load().get("snapshots", {})
            live, taken = [], 0
            for tool in tools_mod.TOOLS:  # snapshots are kept per "<env_id>|<tool>"
                cur = (snaps.get(tool.snapshot_key(env.env_id)) or {}).get("current")
                if cur:
                    taken = max(taken, int(cur.get("taken_at", 0)))
                    live.append(f"{tool.name} {len(cur.get('sessions', {}))}")
            if live:
                print(f"  last snapshot: {fmt_time(taken, now)} (live: {', '.join(live)})")
        except Exception as exc:
            print(f"  ERROR {exc}")
    return 0
