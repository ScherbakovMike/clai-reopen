"""Open sessions in a terminal, picking the right launcher for where we run and where the session lives."""

from __future__ import annotations

import logging
import shutil
import sys

from clai_reopen import paths
from clai_reopen.detect.store import Store
from clai_reopen.launch.spec import LaunchItem, item_from_candidate
from clai_reopen.model import Candidate, EnvScan, now_ms

log = logging.getLogger(__name__)


def claude_commands(scans: list[EnvScan]) -> dict:
    """{(env_id, tool): command} for every CLI found in each environment."""
    out: dict = {}
    for s in scans:
        out[(s.env.env_id, "claude")] = s.claude_cmd
        for tool, cmd in (s.tool_cmds or {}).items():
            out[(s.env.env_id, tool)] = cmd
    return out


def _cmd_for(c: Candidate, cmds: dict) -> str:
    return cmds.get((c.env.env_id, c.tool)) or (cmds.get(c.env.env_id) if c.tool == "claude" else None) or c.tool


def build_items(candidates: list[Candidate], claude_cmds: dict,
                notes: list[str] | None = None, fork: bool = False) -> list[LaunchItem]:
    """LaunchItems (forks of the sessions with `fork`); a session whose folder no longer exists opens in
    the env's home folder instead (all three CLIs find a session by its id from any folder)."""
    items = []
    for c in candidates:
        item = item_from_candidate(c, _cmd_for(c, claude_cmds), fork=fork)
        p = c.env.reachable_path(item.cwd)
        try:
            missing = p is not None and not p.is_dir()
        except OSError:
            missing = False
        if missing or not item.cwd:
            if notes is not None:
                notes.append(f"note {c.session_id[:8]}: folder {item.cwd or '(unknown)'} not found, "
                             f"opening in {c.env.native_home or 'home'}")
            item.cwd = c.env.native_home
        items.append(item)
    return items


def launch_items(items: list[LaunchItem], cfg: dict, dry_run: bool = False) -> list[str]:
    from clai_reopen.launch import linux, macos, template, windows

    tcfg = cfg.get("terminal", {})
    keep_open = bool(cfg.get("keep_shell_open", True))
    if tcfg.get("template"):
        return template.launch(tcfg["template"], items, keep_open, dry_run)

    if sys.platform == "win32":
        shell = windows.windows_shell(tcfg.get("windows_shell", "auto"))
        wt = windows.find_wt()
        if tcfg.get("windows", "auto") != "console" and (wt or tcfg.get("windows") == "wt"):
            return windows.launch_wt(items, keep_open, shell, tcfg.get("wt_window", "clai-reopen"), dry_run, wt)
        return windows.launch_console(items, keep_open, shell, dry_run)

    if sys.platform == "darwin":
        return macos.launch(items, keep_open, tcfg.get("macos", "auto"), dry_run)

    # Linux, possibly inside WSL.
    if paths.is_wsl():
        wt = shutil.which("wt.exe")
        if wt and tcfg.get("linux", "auto") == "auto":
            # This distro's sessions open through wsl.exe in Windows Terminal, exactly like from the host.
            shell = "pwsh" if shutil.which("pwsh.exe") else "powershell"
            return windows.launch_wt(items, keep_open, shell, tcfg.get("wt_window", "clai-reopen"), dry_run, wt)
        win_items = [i for i in items if i.env.kind == "windows"]
        if win_items:
            items = [i for i in items if i.env.kind != "windows"]
            out = [f"ERROR {i.session_id[:8]}: Windows sessions need wt.exe (Windows Terminal) reachable from WSL"
                   for i in win_items]
            return out + (linux.launch(items, keep_open, tcfg.get("linux", "auto"), dry_run) if items else [])
    return linux.launch(items, keep_open, tcfg.get("linux", "auto"), dry_run)


def open_sessions(candidates: list[Candidate], cfg: dict, claude_cmds: dict[str, str] | None = None,
                  dry_run: bool = False, store: Store | None = None, fork: bool = False) -> list[str]:
    """Reopens the sessions, or with `fork` starts a new session from each one's conversation (only for
    CLIs that can fork; the originals are left as they were, so they are not recorded as reopened)."""
    if not candidates:
        return []
    notes: list[str] = []
    items = build_items(candidates, claude_cmds or {}, notes, fork=fork)
    results = notes + launch_items(items, cfg, dry_run)
    if not dry_run and not fork:
        failed = failed_ids(results)
        ok = [c.key for c in candidates if failed is not None and c.session_id[:8] not in failed]
        (store or Store()).mark_reopened(ok, now_ms())
    return results


def failed_ids(results: list[str]) -> set[str] | None:
    """Session id prefixes of the `ERROR <id8>: ...` lines; None (= every one failed) when an ERROR
    line names no session, so a launcher-wide failure never marks sessions as reopened."""
    failed: set[str] = set()
    for r in results:
        if not r.startswith("ERROR"):
            continue
        token = r[len("ERROR"):].strip().split(" ", 1)[0].rstrip(":")
        if len(token) != 8 or any(ch not in "0123456789abcdefABCDEF" for ch in token):
            return None
        failed.add(token)
    return failed


__all__ = ["LaunchItem", "build_items", "claude_commands", "failed_ids", "launch_items", "open_sessions"]
