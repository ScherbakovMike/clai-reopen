"""Scan every environment and every supported CLI in it -> EnvScan.

Per environment: one epoch (restart point) and, for each CLI found there (Claude Code, Codex,
Antigravity), its live markers + session files + our snapshots, scored the same way.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import cast

from clai_reopen import tools as tools_mod
from clai_reopen.detect.scoring import ScoreInput, previous_epoch_end, score
from clai_reopen.detect.store import Store
from clai_reopen.i18n import _
from clai_reopen.model import (
    ST_CLOSED,
    ST_REOPENED,
    ST_RUNNING,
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
from clai_reopen.tools.claude import ClaudeTool

log = logging.getLogger(__name__)

ALL_VIEW_TAIL_LIMIT = 1024 * 1024
EPOCH_FUTURE_SLACK_MS = 60_000


def _read_metas(tool: Tool, env, tfs: list[TranscriptFile], tail_limit: int = tmod.TAIL_LIMIT
                ) -> dict[str, TranscriptMeta | None]:
    def one(tf: TranscriptFile) -> tuple[str, TranscriptMeta | None]:
        try:
            return tf.session_id, tool.read_meta(env, tf, tail_limit)
        except Exception:  # one odd session file must not fail the whole environment
            log.warning("reading %s session %s failed", tool.name, tf.session_id[:8], exc_info=True)
            return tf.session_id, None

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


def epoch_trusted(src: Source, epoch: int, now: int) -> bool:
    """False when the source had to guess its epoch (it sets `epoch_fallback`, e.g. after a failed WSL
    probe) or the value is impossible. Nothing is recorded or offered against such an epoch: a
    snapshot rolled over at a wrong epoch would replace the real previous-epoch snapshot, and the
    current epoch's own snapshot would pass for the previous one."""
    if getattr(src, "epoch_fallback", False):
        return False
    return 0 < epoch <= now + EPOCH_FUTURE_SLACK_MS


def _tools_for(src: Source) -> list[Tool]:
    wanted = getattr(src, "tools", None)  # None: every CLI; extra Claude dirs share a home -> ("claude",)
    return [t for t in tools_mod.TOOLS if wanted is None or t.name in wanted]


def _collect(src: Source, now: int, live_only: bool = False
             ) -> tuple[int, dict[int, bool], dict[str, ToolData], list[str]]:
    """Epoch + liveness for the env, then every present tool's raw data.

    live_only: only the live markers (ToolData.entries; no transcripts / events) -- the cheap path for
    the agent's heartbeat and for re-checks before launching. Registry entries whose liveness the
    source can't tell (no value, or None, for their pid) are left out: neither live nor dead."""
    errors: list[str] = []
    claude = cast(ClaudeTool, tools_mod.get("claude"))
    want = _tools_for(src)
    reg: list[RegistryEntry] = []
    if claude in want:
        try:
            reg = claude.registry(src.env) if claude.present(src.env) else []
        except Exception as exc:  # e.g. a registry file of an unexpected shape
            log.exception("claude registry in %s failed", src.env.env_id)
            errors.append(f"{claude.label}: {exc}")
    epoch, alive = src.epoch_and_liveness(reg)
    known: list[RegistryEntry] = []
    for e in reg:
        state = alive.get(e.pid)
        if state is None:
            continue
        e.alive = bool(state)
        known.append(e)
    data: dict[str, ToolData] = {}
    for tool in want:
        try:
            if not tool.present(src.env):
                continue
            tool_reg = known if tool.name == "claude" else None
            if live_only:
                data[tool.name] = ToolData(entries=tool.live_entries(src, now, tool_reg))
            else:
                data[tool.name] = tool.collect(src, now, tool_reg)
        except Exception as exc:  # one CLI's odd data must not hide the others
            log.exception("%s scan in %s failed", tool.name, src.env.env_id)
            errors.append(f"{tool.label}: {exc}")
    return epoch, alive, data, errors


def scan_source(src: Source, cfg: dict, store: Store, store_data: dict, want_all: bool = True,
                now: int | None = None) -> EnvScan:
    env = src.env
    now = now or now_ms()
    epoch, alive, data, errors = _collect(src, now)
    trusted = epoch_trusted(src, epoch, now)
    if not trusted:
        errors.append(_("could not tell when this environment last started: only recent sessions are listed"))
    lookback_ms = int(float(cfg.get("lookback_hours", 12)) * 3600 * 1000)
    reopened = store_data.get("reopened", {}).get(env.env_id, {})
    seen_live = store_data.get("seen_live", {}).get(env.env_id, {})
    dismissed = store_data.get("dismissed", {}).get(env.env_id, {})

    inputs: dict[str, ScoreInput] = {}
    for name, td in data.items():
        tool = tools_mod.get(name)
        prev = Store.previous_epoch_snapshot(store_data, tool.snapshot_key(env.env_id), epoch) if trusted else None
        inputs[name] = ScoreInput(
            env=env, now_ms=now, epoch_ms=epoch, registry=td.entries, alive=alive, transcripts=td.transcripts,
            events=td.events, prev_snapshot=prev, reopened=reopened, seen_live=seen_live, dismissed=dismissed,
            lookback_ms=lookback_ms,
            tool=name, tool_label=tool.live_label(), mtime_is_activity=tool.mtime_is_activity)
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
        running_again = sorted(res.live_sids & set(reopened))
        if running_again and not src.was_stopped:  # reopened and running: once it isn't, it was closed
            try:
                store.mark_seen_live([(env.env_id, s) for s in running_again], now)
            except OSError as exc:
                log.warning("seen-running marks not saved: %s", exc)
        if trusted and not src.was_stopped:  # our own snapshot of what is live right now
            try:
                store.record_snapshot(tool.snapshot_key(env.env_id), epoch, live_snapshot(inp.registry, alive), now)
            except OSError as exc:
                errors.append(_("snapshot not saved: {error}").format(error=exc))
        try:
            history = tool.history(env)
        except Exception as exc:  # history is only a fallback for titles / cwd
            log.warning("%s history in %s unreadable: %s", name, env.env_id, type(exc).__name__)
            history = {}
        tfs = inp.transcripts
        mine: list[Candidate] = []
        if trusted:
            metas = _read_metas(tool, env, [tfs[sid] for sid in res.candidates if sid in tfs])
            for sid, c in res.candidates.items():
                meta = metas.get(sid)
                if meta is not None and not meta.interactive and not (name == "claude" and sid in res.vetted):
                    # Claude's registry and our snapshots only hold interactive sessions; everything else
                    # (hook events, transcripts, Codex/agy lock files) needs the session file to tell
                    # interactive sessions from exec / -p / SDK runs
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
                    elif tf.session_id in res.reopened_sids:  # reopened, its CLI still starting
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
            # i18n: {place} is like "Windows" or "WSL · Ubuntu"
            progress(_("Scanning {place}…").format(place=src.env.label))
        try:
            return scan_source(src, cfg, store, data, want_all=want_all, now=now)
        except Exception as exc:  # one broken env must not hide the others
            log.exception("scan of %s failed", src.env.env_id)
            return EnvScan(env=src.env, epoch_ms=0, prev_epoch_end_ms=0,
                           errors=[_("scan failed: {error}").format(error=exc)])

    if not sources:
        return []
    with ThreadPoolExecutor(max_workers=min(6, len(sources))) as ex:
        return list(ex.map(run, sources))


def snapshot_all(sources: list[Source], store: Store, now: int | None = None) -> int:
    """Periodic snapshot of live sessions of every CLI (the agent's heartbeat): live markers only."""
    now = now or now_ms()
    total = 0
    for src in sources:
        if src.was_stopped:
            continue
        try:
            epoch, alive, data, _errors = _collect(src, now, live_only=True)
            if not epoch_trusted(src, epoch, now):
                continue  # don't let a guessed epoch roll the stored snapshots over
            for name, td in data.items():
                live = live_snapshot(td.entries, alive)
                store.record_snapshot(tools_mod.get(name).snapshot_key(src.env.env_id), epoch, live, now)
                total += len(live)
        except Exception as exc:
            log.warning("snapshot of %s failed: %s", src.env.env_id, exc)
    return total
