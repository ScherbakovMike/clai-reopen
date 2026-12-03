"""Discovery of every environment with AI CLI sessions (Claude Code, Codex, Antigravity) reachable
from this process."""

from __future__ import annotations

import logging
import sys

from clai_reopen import paths
from clai_reopen.detect.store import Store
from clai_reopen.sources.base import Source
from clai_reopen.sources.local import LocalSource, local_sources

log = logging.getLogger(__name__)


def matches_env(env_id: str, env_filter: str | None) -> bool:
    """The `--env` rule: the filter text appears in the env id (case-insensitive)."""
    return not env_filter or env_filter.lower() in env_id.lower()


def discover(cfg: dict, store: Store | None = None, include_wsl: bool = True,
             boot_stopped: bool = True, env_filter: str | None = None) -> list[Source]:
    """All sources: the local env(s), plus WSL distros (from Windows) or the Windows host (from WSL).

    boot_stopped=False never touches a stopped WSL distro (used by the background agent).
    env_filter keeps only envs whose id contains it; WSL distros that cannot match are not touched.
    """
    store = store or Store()
    out: list[Source] = list(local_sources(cfg))
    if sys.platform == "win32" and include_wsl and cfg.get("wsl", {}).get("enabled", True):
        from clai_reopen.sources.wsl import wsl_sources

        try:
            out.extend(wsl_sources(cfg, store, boot_stopped=boot_stopped, env_filter=env_filter))
        except Exception as exc:  # never let WSL trouble hide the Windows sessions
            log.warning("WSL discovery failed: %s", exc)
    elif paths.is_wsl() and include_wsl and cfg.get("include_windows_host_from_wsl", True):
        from clai_reopen.sources.wslhost import windows_host_source

        try:
            src = windows_host_source()
            if src is not None:
                out.append(src)
        except Exception as exc:
            log.warning("Windows host discovery failed: %s", exc)
    return [s for s in out if matches_env(s.env.env_id, env_filter)]


__all__ = ["Source", "LocalSource", "discover", "matches_env"]
