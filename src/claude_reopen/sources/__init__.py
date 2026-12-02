"""Discovery of every Claude Code environment reachable from this process."""

from __future__ import annotations

import logging
import sys

from claude_reopen import paths
from claude_reopen.detect.store import Store
from claude_reopen.sources.base import Source
from claude_reopen.sources.local import LocalSource, local_sources

log = logging.getLogger(__name__)


def discover(cfg: dict, store: Store | None = None, include_wsl: bool = True,
             boot_stopped: bool = True) -> list[Source]:
    """All sources: the local env(s), plus WSL distros (from Windows) or the Windows host (from WSL).

    boot_stopped=False never touches a stopped WSL distro (used by the background agent).
    """
    store = store or Store()
    out: list[Source] = list(local_sources(cfg))
    if sys.platform == "win32" and include_wsl and cfg.get("wsl", {}).get("enabled", True):
        from claude_reopen.sources.wsl import wsl_sources

        try:
            out.extend(wsl_sources(cfg, store, boot_stopped=boot_stopped))
        except Exception as exc:  # never let WSL trouble hide the Windows sessions
            log.warning("WSL discovery failed: %s", exc)
    elif paths.is_wsl() and include_wsl and cfg.get("include_windows_host_from_wsl", True):
        from claude_reopen.sources.wslhost import windows_host_source

        try:
            src = windows_host_source()
            if src is not None:
                out.append(src)
        except Exception as exc:
            log.warning("Windows host discovery failed: %s", exc)
    return out


__all__ = ["Source", "LocalSource", "discover"]
