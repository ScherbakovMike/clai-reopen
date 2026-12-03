"""The last check before launching: is a selected session running or reopened by now?"""

from __future__ import annotations

import logging

from clai_reopen import config
from clai_reopen.model import Candidate, now_ms

log = logging.getLogger(__name__)


def recheck_before_launch(cands: list[Candidate], epochs: dict[str, int]) -> dict[tuple[str, str], str]:
    """{key: "running" | "reopened" | "unchecked"} for sessions that must not be launched after all. The
    scan behind the window can be hours old: since then the user may have resumed a session by hand, or
    another clai-reopen window (or `clai-reopen open`) may have reopened it. "unchecked": its environment
    could not be checked just now, so a second copy can't be ruled out. Runs on a worker thread."""
    from clai_reopen.detect.scan import _collect
    from clai_reopen.detect.store import Store
    from clai_reopen.sources import discover

    out: dict[tuple[str, str], str] = {}
    store = Store()
    reopened = store.load().get("reopened", {})
    for c in cands:
        t = reopened.get(c.env.env_id, {}).get(c.session_id, 0)
        if t and t >= epochs.get(c.env.env_id, 0):
            out[c.key] = "reopened"
    left = [c for c in cands if c.key not in out]
    env_ids = {c.env.env_id for c in left}
    if not env_ids:
        return out
    now = now_ms()
    seen: set[str] = set()
    unchecked: set[str] = set()
    # boot_stopped=False: a distro that is not running has no running sessions; don't start it to check
    for src in discover(config.load(), store, boot_stopped=False):
        if src.env.env_id not in env_ids or src.was_stopped:
            continue
        seen.add(src.env.env_id)
        try:
            _epoch, alive, data, _errors = _collect(src, now, live_only=True)  # registry + lock files only
        except Exception:
            log.warning("liveness re-check of %s failed", src.env.env_id, exc_info=True)
            unchecked.add(src.env.env_id)
            continue
        live = {e.session_id for td in data.values() for e in td.entries
                if (e.alive if e.alive is not None else alive.get(e.pid))}
        for c in left:
            if c.env.env_id == src.env.env_id and c.session_id in live:
                out[c.key] = "running"
    # a WSL environment missing from the list is fine when its distro is stopped (nothing runs there), but a
    # running distro that could not be scanned can't be vouched for
    unseen = {c.env.distro for c in left if c.env.kind == "wsl" and c.env.env_id not in seen and c.env.distro}
    if unseen:
        from clai_reopen.sources.wsl import running_distros

        up = running_distros() & unseen
        unchecked |= {c.env.env_id for c in left
                      if c.env.kind == "wsl" and c.env.distro in up and c.env.env_id not in seen}
    for c in left:
        if c.env.env_id in unchecked and c.key not in out:
            out[c.key] = "unchecked"
    return out
