"""The last check before launching: is a selected session running or reopened by now?"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Collection
from typing import TYPE_CHECKING

from clai_reopen import config
from clai_reopen.model import Candidate, now_ms

if TYPE_CHECKING:
    from clai_reopen.detect.store import Store
    from clai_reopen.sources import Source

log = logging.getLogger(__name__)

Key = tuple[str, str]


def _live_sids(alive: dict, data: dict) -> set[str]:
    entries = [e for td in data.values() for e in td.entries]
    return {e.session_id for e in entries if (e.alive if e.alive is not None else alive.get(e.pid))}


def recheck_before_launch(cands: list[Candidate], epochs: dict[str, int],
                          again: Collection[Key] = ()) -> dict[Key, str]:
    """{key: "running" | "reopened" | "unchecked"} for sessions that must not be launched after all. The
    scan behind the window can be hours old: since then the user may have resumed a session by hand, or
    another clai-reopen window (or `clai-reopen open`) may have reopened it. "reopened": reopened a moment
    ago and its CLI still starting (scoring.reopen_holds); one reopened earlier and closed since can be
    reopened again. again: keys the user asked to open once more although just reopened (never "reopened";
    "running" still stops them). "unchecked": its environment could not be checked just now, so a second
    copy can't be ruled out. Runs on a worker thread."""
    from clai_reopen.detect.scan import _collect
    from clai_reopen.detect.scoring import reopen_holds
    from clai_reopen.detect.store import Store
    from clai_reopen.sources import discover

    out: dict[Key, str] = {}
    store = Store()
    data_ = store.load()
    reopened, seen_live = data_.get("reopened", {}), data_.get("seen_live", {})
    marks = {c.key: int(reopened.get(c.env.env_id, {}).get(c.session_id, 0) or 0) for c in cands}
    seen_at = {c.key: int(seen_live.get(c.env.env_id, {}).get(c.session_id, 0) or 0) for c in cands}
    running_again: list[Key] = []
    env_ids = {c.env.env_id for c in cands}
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
        entries = [e for td in data.values() for e in td.entries]
        live = _live_sids(alive, data)
        ended: dict[str, int] = {}  # a run that ended: when it started (a dead registry entry or lock)
        for e in entries:
            if e.session_id not in live:
                ended[e.session_id] = max(ended.get(e.session_id, 0), e.started_at)
        epoch = epochs.get(src.env.env_id, 0)
        for c in cands:
            if c.env.env_id != src.env.env_id:
                continue
            if c.session_id in live:
                out[c.key] = "running"
                if marks[c.key]:
                    running_again.append(c.key)
            elif c.key not in again and reopen_holds(marks[c.key], epoch, now, ended.get(c.session_id, 0),
                                                     seen_at[c.key]):
                out[c.key] = "reopened"
    left = [c for c in cands if c.key not in out]
    # a WSL environment missing from the list is fine when its distro is stopped (nothing runs there), but a
    # running distro that could not be scanned can't be vouched for
    unseen = {c.env.distro for c in left if c.env.kind == "wsl" and c.env.env_id not in seen and c.env.distro}
    if unseen:
        from clai_reopen.sources.wsl import running_distros

        up = running_distros() & unseen
        unchecked |= {c.env.env_id for c in left
                      if c.env.kind == "wsl" and c.env.distro in up and c.env.env_id not in seen}
    for c in left:
        if c.env.env_id in seen and c.env.env_id not in unchecked:
            continue
        if c.key not in again and reopen_holds(marks[c.key], epochs.get(c.env.env_id, 0), now, 0, seen_at[c.key]):
            out[c.key] = "reopened"  # no liveness to go by: the minute
        elif c.env.env_id in unchecked:
            out[c.key] = "unchecked"
    if running_again:
        try:
            store.mark_seen_live(running_again, now)
        except OSError as exc:
            log.warning("seen-running marks not saved: %s", exc)
    return out


def watch_reopened(cands: list[Candidate], until_ms: int, on_seen: Callable[[set[Key]], None] | None = None,
                   stop: Callable[[], bool] = lambda: False, every_s: float = 2.0, store: Store | None = None,
                   find: Callable[[], list[Source]] | None = None) -> set[Key]:
    """Sessions just reopened, checked every few seconds until until_ms (or stop()): each one seen running
    is recorded (Store.mark_seen_live) and passed to on_seen. Claude Code leaves nothing behind when its
    terminal is closed, so without this a session closed within a minute of being reopened would stay
    "Reopened" until that minute is up. Returns the keys seen. Runs on a worker thread; store and find (the
    environments) are best made by the caller, so a thread that outlives it keeps to the same ones."""
    from clai_reopen.detect.scan import _collect
    from clai_reopen.detect.store import Store
    from clai_reopen.sources import discover

    store = store or Store()
    cfg = config.load() if find is None else None
    envs: Callable[[], list[Source]] = find or (lambda: discover(cfg or {}, store, boot_stopped=False))
    left = {c.key for c in cands}
    seen: set[Key] = set()
    srcs: dict[str, Source] = {}
    while left and not stop() and now_ms() < until_ms:
        end = time.monotonic() + every_s
        while time.monotonic() < end and not stop():
            time.sleep(0.2)
        if stop():
            break
        wanted = {k[0] for k in left}
        if wanted - set(srcs):  # a distro the launch is still starting shows up once it runs
            try:
                srcs = {s.env.env_id: s for s in envs() if s.env.env_id in wanted and not s.was_stopped}
            except Exception:
                log.warning("watching reopened sessions: no environments", exc_info=True)
                continue
        now = now_ms()
        for env_id, src in srcs.items():
            mine = {k for k in left if k[0] == env_id}
            if not mine:
                continue
            try:
                _epoch, alive, data, _errors = _collect(src, now, live_only=True)
            except Exception:
                log.warning("watching reopened sessions in %s failed", env_id, exc_info=True)
                continue
            live = _live_sids(alive, data)
            hit = {k for k in mine if k[1] in live}
            if not hit:
                continue
            try:
                store.mark_seen_live(sorted(hit), now)
            except OSError as exc:
                log.warning("seen-running marks not saved: %s", exc)
            seen |= hit
            left -= hit
            if on_seen:
                on_seen(hit)
    return seen
