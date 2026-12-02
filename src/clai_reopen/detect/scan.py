"""Scan every environment: registry + transcripts + hook events + our snapshots -> EnvScan."""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from clai_reopen.detect.scoring import ScoreInput, score
from clai_reopen.detect.store import Store
from clai_reopen.model import (
    ST_CLOSED,
    ST_REOPENED,
    ST_RUNNING,
    TIER_C,
    Candidate,
    EnvScan,
    RegistryEntry,
    TranscriptFile,
    now_ms,
)
from clai_reopen.parsing import transcript as tmod
from clai_reopen.parsing.registry import entry_to_snapshot
from clai_reopen.sources.base import Source

log = logging.getLogger(__name__)

ALL_VIEW_TAIL_LIMIT = 1024 * 1024


def _index_transcripts(tfs: list[TranscriptFile]) -> dict[str, TranscriptFile]:
    out: dict[str, TranscriptFile] = {}
    for tf in tfs:
        cur = out.get(tf.session_id)
        if cur is None or tf.mtime_ms > cur.mtime_ms:
            out[tf.session_id] = tf
    return out


def _read_metas(tfs: list[TranscriptFile], tail_limit: int = tmod.TAIL_LIMIT) -> dict[str, tmod.TranscriptMeta]:
    def one(tf):
        return tf.session_id, tmod.read_meta(tf, tail_limit=tail_limit)

    if not tfs:
        return {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        return dict(ex.map(one, tfs))


def _fill(c: Candidate, meta: tmod.TranscriptMeta | None, reg: RegistryEntry | None, history: dict) -> None:
    if meta is not None:
        c.cwd = c.cwd or meta.cwd
        c.git_branch = "" if meta.git_branch == "HEAD" else meta.git_branch
    h = history.get(c.session_id)
    if not c.cwd and h is not None:
        c.cwd = h.project
    title = tmod.best_title(meta, reg.name if reg else c.title, reg.name_source if reg else "")
    if title == "(untitled)" and h is not None and h.last_prompt:
        title = tmod.clean_text(h.last_prompt)
    c.title = title
    prompt = (meta.last_prompt if meta is not None else "") or (h.last_prompt if h is not None else "")
    c.last_prompt = tmod.clean_text(prompt, 200) if prompt else ""


def live_snapshot(entries: list[RegistryEntry], alive: dict[int, bool]) -> dict[str, dict]:
    return {e.session_id: entry_to_snapshot(e) for e in entries if alive.get(e.pid) and e.interactive}


def scan_source(src: Source, cfg: dict, store: Store, store_data: dict, want_all: bool = True,
                now: int | None = None) -> EnvScan:
    env = src.env
    now = now or now_ms()
    errors: list[str] = []

    reg = src.registry()
    epoch, alive = src.epoch_and_liveness(reg)
    tfs = _index_transcripts(src.transcripts())
    try:
        events = src.events(now)
    except OSError as exc:
        events = []
        errors.append(f"hook events unreadable: {exc}")
    prev = Store.previous_epoch_snapshot(store_data, env.env_id, epoch)

    res = score(
        ScoreInput(
            env=env,
            now_ms=now,
            epoch_ms=epoch,
            registry=reg,
            alive=alive,
            transcripts=tfs,
            events=events,
            prev_snapshot=prev,
            reopened=store_data.get("reopened", {}).get(env.env_id, {}),
            dismissed=store_data.get("dismissed", {}).get(env.env_id, {}),
            lookback_ms=int(float(cfg.get("lookback_hours", 12)) * 3600 * 1000),
        )
    )

    # Our own snapshot of what is live right now (skip distros we just booted: nothing is live).
    if not src.was_stopped:
        try:
            store.record_snapshot(env.env_id, epoch, live_snapshot(reg, alive), now)
        except OSError as exc:
            errors.append(f"snapshot not saved: {exc}")

    history: dict = {}
    try:
        history = src.history()
    except OSError:
        pass

    # Details for the candidates.
    cand_tfs = [tfs[sid] for sid in res.candidates if sid in tfs]
    metas = _read_metas(cand_tfs)
    candidates: list[Candidate] = []
    for sid, c in res.candidates.items():
        meta = metas.get(sid)
        # Registry/snapshot/hook evidence already checked the session kind; only a transcript-only
        # (tier C) candidate relies on the transcript to tell interactive sessions from -p/SDK runs.
        if meta is not None and c.tier == TIER_C and not meta.interactive:
            continue
        if meta is not None and not meta.has_user_message:
            continue
        _fill(c, meta, res.registry_by_sid.get(sid), history)
        candidates.append(c)
    candidates.sort(key=lambda c: (c.tier or "Z", -c.last_active_ms))

    sessions: list[Candidate] = []
    if want_all:
        horizon = now - int(cfg.get("all_days", 30)) * 24 * 3600 * 1000
        recent = sorted((tf for tf in tfs.values() if tf.mtime_ms >= horizon), key=lambda t: -t.mtime_ms)
        recent = recent[: int(cfg.get("all_max_per_env", 300))]
        by_sid = {c.session_id: c for c in candidates}
        need = [tf for tf in recent if tf.session_id not in by_sid]
        all_metas = _read_metas(need, tail_limit=ALL_VIEW_TAIL_LIMIT)
        for tf in recent:
            c = by_sid.get(tf.session_id)
            if c is None:
                meta = all_metas.get(tf.session_id)
                regentry = res.registry_by_sid.get(tf.session_id)
                if meta is not None and ((not meta.interactive and regentry is None) or not meta.has_user_message):
                    continue
                if tf.session_id in res.live_sids:
                    state = ST_RUNNING
                elif store_data.get("reopened", {}).get(env.env_id, {}).get(tf.session_id, 0) >= epoch:
                    state = ST_REOPENED
                else:
                    state = ST_CLOSED
                c = Candidate(env=env, session_id=tf.session_id, state=state,
                              cwd=regentry.cwd if regentry else "", last_active_ms=tf.mtime_ms,
                              status_at_end=regentry.status if regentry else "", transcript=tf.path)
                _fill(c, meta, regentry, history)
            sessions.append(c)

    try:
        claude_cmd = src.claude_command()
    except OSError:
        claude_cmd = "claude"
    return EnvScan(env=env, epoch_ms=epoch, prev_epoch_end_ms=res.prev_epoch_end_ms, candidates=candidates,
                   sessions=sessions, errors=errors, was_stopped=src.was_stopped, claude_cmd=claude_cmd)


def scan_all(cfg: dict, store: Store, sources: list[Source], want_all: bool = True,
             progress: Callable[[str], None] | None = None) -> list[EnvScan]:
    data = store.load()
    now = now_ms()

    def run(src: Source) -> EnvScan:
        if progress:
            progress(f"Scanning {src.env.label}…")
        try:
            return scan_source(src, cfg, store, data, want_all=want_all, now=now)
        except Exception as exc:  # one broken env must not hide the others
            log.exception("scan of %s failed", src.env.env_id)
            return EnvScan(env=src.env, epoch_ms=0, prev_epoch_end_ms=0, errors=[f"scan failed: {exc}"])

    if not sources:
        return []
    with ThreadPoolExecutor(max_workers=min(6, len(sources))) as ex:
        return list(ex.map(run, sources))


def snapshot_all(sources: list[Source], store: Store, now: int | None = None) -> int:
    """Cheap periodic snapshot of live sessions (the agent's heartbeat). Returns how many are live."""
    now = now or now_ms()
    total = 0
    for src in sources:
        if src.was_stopped:
            continue
        try:
            reg = src.registry()
            epoch, alive = src.epoch_and_liveness(reg)
            live = live_snapshot(reg, alive)
            store.record_snapshot(src.env.env_id, epoch, live, now)
            total += len(live)
        except Exception as exc:
            log.warning("snapshot of %s failed: %s", src.env.env_id, exc)
    return total
