"""Scan every environment and every supported CLI in it -> EnvScan.

Per environment: one epoch (restart point) and, for each CLI found there (Claude Code, Codex,
Antigravity), its live markers + session files + our snapshots, scored the same way.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from clai_reopen import tools as tools_mod
from clai_reopen.detect.scoring import ScoreInput, previous_epoch_end, score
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
    TranscriptMeta,
    now_ms,
)
from clai_reopen.parsing import transcript as tmod
from clai_reopen.parsing.registry import entry_to_snapshot
from clai_reopen.sources.base import Source
from clai_reopen.tools.base import Tool, ToolData

log = logging.getLogger(__name__)

ALL_VIEW_TAIL_LIMIT = 1024 * 1024


def _read_metas(tool: Tool, env, tfs: list[TranscriptFile], tail_limit: int = tmod.TAIL_LIMIT
                ) -> dict[str, TranscriptMeta]:
    def one(tf):
        return tf.session_id, tool.read_meta(env, tf, tail_limit)

    if not tfs:
        return {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        return dict(ex.map(one, tfs))


def _fill(c: Candidate, meta: TranscriptMeta | None, reg: RegistryEntry | None, history: dict) -> None:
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


def _alive(e: RegistryEntry, alive_by_pid: dict[int, bool]) -> bool:
    return bool(e.alive) if e.alive is not None else bool(alive_by_pid.get(e.pid))


def live_snapshot(entries: list[RegistryEntry], alive: dict[int, bool]) -> dict[str, dict]:
    return {e.session_id: entry_to_snapshot(e) for e in entries if _alive(e, alive) and e.interactive}


def _collect(src: Source, now: int) -> tuple[int, dict[int, bool], dict[str, ToolData], list[str]]:
    """Epoch + liveness for the env, then every present tool's raw data."""
    claude = tools_mod.get("claude")
    reg = claude.registry(src.env) if claude.present(src.env) else []
    epoch, alive = src.epoch_and_liveness(reg)
    for e in reg:
        e.alive = bool(alive.get(e.pid))
    data: dict[str, ToolData] = {}
    errors: list[str] = []
    for tool in tools_mod.TOOLS:
        try:
            if not tool.present(src.env):
                continue
            data[tool.name] = tool.collect(src, now, reg if tool.name == "claude" else None)
        except Exception as exc:  # one CLI's odd data must not hide the others
            log.exception("%s scan in %s failed", tool.name, src.env.env_id)
            errors.append(f"{tool.label}: {exc}")
    return epoch, alive, data, errors


def scan_source(src: Source, cfg: dict, store: Store, store_data: dict, want_all: bool = True,
                now: int | None = None) -> EnvScan:
    env = src.env
    now = now or now_ms()
    epoch, alive, data, errors = _collect(src, now)
    lookback_ms = int(float(cfg.get("lookback_hours", 12)) * 3600 * 1000)
    reopened = store_data.get("reopened", {}).get(env.env_id, {})
    dismissed = store_data.get("dismissed", {}).get(env.env_id, {})

    inputs: dict[str, ScoreInput] = {}
    for name, td in data.items():
        tool = tools_mod.get(name)
        inputs[name] = ScoreInput(
            env=env, now_ms=now, epoch_ms=epoch, registry=td.entries, alive=alive, transcripts=td.transcripts,
            events=td.events, prev_snapshot=Store.previous_epoch_snapshot(store_data, tool.snapshot_key(env.env_id),
                                                                          epoch),
            reopened=reopened, dismissed=dismissed, lookback_ms=lookback_ms, tool=name,
            tool_label=tool.live_label())
    # one restart point for the whole environment, whichever CLI was used last
    end = max((previous_epoch_end(i) for i in inputs.values()), default=epoch)
    for i in inputs.values():
        i.prev_epoch_end_ms = end

    candidates: list[Candidate] = []
    sessions: list[Candidate] = []
    horizon = now - int(cfg.get("all_days", 30)) * 24 * 3600 * 1000
    for name, inp in inputs.items():
        tool = tools_mod.get(name)
        res = score(inp)
        if not src.was_stopped:  # our own snapshot of what is live right now
            try:
                store.record_snapshot(tool.snapshot_key(env.env_id), epoch, live_snapshot(inp.registry, alive), now)
            except OSError as exc:
                errors.append(f"snapshot not saved: {exc}")
        try:
            history = tool.history(env)
        except OSError:
            history = {}
        tfs = inp.transcripts
        metas = _read_metas(tool, env, [tfs[sid] for sid in res.candidates if sid in tfs])
        mine: list[Candidate] = []
        for sid, c in res.candidates.items():
            meta = metas.get(sid)
            if meta is not None and not meta.interactive and (c.tier == TIER_C or name != "claude"):
                # Claude's registry/hook evidence already checked the session kind; for the others (and
                # transcript-only matches) the session file tells interactive sessions from exec/-p runs
                continue
            if meta is not None and not meta.has_user_message:
                continue
            _fill(c, meta, res.registry_by_sid.get(sid), history)
            mine.append(c)
        candidates += mine

        if want_all:
            recent = sorted((tf for tf in tfs.values() if tf.mtime_ms >= horizon), key=lambda t: -t.mtime_ms)
            recent = recent[: int(cfg.get("all_max_per_env", 300))]
            by_sid = {c.session_id: c for c in mine}
            all_metas = _read_metas(tool, env, [tf for tf in recent if tf.session_id not in by_sid],
                                    tail_limit=ALL_VIEW_TAIL_LIMIT)
            for tf in recent:
                c = by_sid.get(tf.session_id)
                if c is None:
                    meta = all_metas.get(tf.session_id)
                    regentry = res.registry_by_sid.get(tf.session_id)
                    if meta is not None and ((not meta.interactive and regentry is None) or not meta.has_user_message):
                        continue
                    if tf.session_id in res.live_sids:
                        state = ST_RUNNING
                    elif reopened.get(tf.session_id, 0) >= epoch:
                        state = ST_REOPENED
                    else:
                        state = ST_CLOSED
                    c = Candidate(env=env, session_id=tf.session_id, state=state, tool=name,
                                  cwd=regentry.cwd if regentry else "", last_active_ms=tf.mtime_ms,
                                  status_at_end=regentry.status if regentry else "", transcript=tf.path)
                    _fill(c, meta, regentry, history)
                sessions.append(c)

    candidates.sort(key=lambda c: (c.tier or "Z", -c.last_active_ms))
    sessions.sort(key=lambda c: -c.last_active_ms)
    cmds = {}
    for name in data:
        try:
            cmds[name] = src.tool_command(name)
        except OSError:
            cmds[name] = name
    return EnvScan(env=env, epoch_ms=epoch, prev_epoch_end_ms=end, candidates=candidates, sessions=sessions,
                   errors=errors, was_stopped=src.was_stopped, claude_cmd=cmds.get("claude", "claude"),
                   tool_cmds=cmds, tools=list(data))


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
    """Cheap periodic snapshot of live sessions of every CLI (the agent's heartbeat)."""
    now = now or now_ms()
    total = 0
    for src in sources:
        if src.was_stopped:
            continue
        try:
            epoch, alive, data, _errors = _collect(src, now)
            for name, td in data.items():
                live = live_snapshot(td.entries, alive)
                store.record_snapshot(tools_mod.get(name).snapshot_key(src.env.env_id), epoch, live, now)
                total += len(live)
        except Exception as exc:
            log.warning("snapshot of %s failed: %s", src.env.env_id, exc)
    return total
