"""Decide, per environment, which sessions were open when the previous epoch ended.

Pure logic: all inputs are passed in, so it is fully unit-testable.

Tiers
  A  certainly open: left in Claude's registry with a dead process; or in our last snapshot of the
     previous epoch (taken close to its end); or the hook saw SessionStart and never SessionEnd.
  B  probably open: in an older snapshot of the previous epoch; or the hook saw SessionEnd with
     reason "other" right at the end of the previous epoch (shutdown).
  C  recently active: transcript touched within `lookback` before the end of the previous epoch.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from clai_reopen.model import (
    ST_CLOSED,
    ST_DISMISSED,
    ST_INTERRUPTED,
    ST_REOPENED,
    ST_RUNNING,
    TIER_A,
    TIER_B,
    TIER_C,
    Candidate,
    Env,
    HookEvent,
    RegistryEntry,
    TranscriptFile,
)
from clai_reopen.parsing.events import last_event_per_session
from clai_reopen.util import fmt_delta, fmt_time

# SessionEnd reasons that mean the user deliberately left the session.
USER_CLOSE_REASONS = {"prompt_input_exit", "clear", "logout", "resume"}
SNAPSHOT_FRESH_MS = 5 * 60 * 1000  # snapshot this close to E counts as "at the end"
SHUTDOWN_END_WINDOW_MS = 2 * 60 * 1000


@dataclass
class ScoreInput:
    env: Env
    now_ms: int
    epoch_ms: int  # B
    registry: list[RegistryEntry]
    alive: dict[int, bool]
    transcripts: dict[str, TranscriptFile]
    events: list[HookEvent] = field(default_factory=list)
    prev_snapshot: dict | None = None  # {"taken_at", "epoch", "sessions": {sid: {...}}}
    reopened: dict[str, int] = field(default_factory=dict)  # sid -> ms
    dismissed: dict[str, int] = field(default_factory=dict)
    lookback_ms: int = 12 * 3600 * 1000
    tool: str = "claude"
    tool_label: str = "Claude"
    # end of the previous epoch for the whole environment (all CLIs); computed from this input if None
    prev_epoch_end_ms: int | None = None


def entry_alive(inp: ScoreInput, e: RegistryEntry) -> bool:
    """Lock-based entries (Codex, Antigravity) carry their own flag; Claude's are checked by pid."""
    return bool(e.alive) if e.alive is not None else bool(inp.alive.get(e.pid))


@dataclass
class ScoreResult:
    candidates: dict[str, Candidate]
    live_sids: set[str]
    prev_epoch_end_ms: int
    registry_by_sid: dict[str, RegistryEntry]


def _snapshot_interactive(s: dict) -> bool:
    return (s.get("kind") or "interactive") == "interactive" and (s.get("entrypoint") or "cli") == "cli"


def previous_epoch_end(inp: ScoreInput) -> int:
    b = inp.epoch_ms
    times: list[int] = []
    if inp.prev_snapshot:
        times.append(int(inp.prev_snapshot.get("taken_at", 0)))
    times += [e.updated_at for e in inp.registry if 0 < e.updated_at < b]
    times += [tf.mtime_ms for tf in inp.transcripts.values() if tf.mtime_ms < b]
    times += [ev.at_ms for ev in inp.events if ev.at_ms < b]
    times = [t for t in times if t > 0]
    return max(times) if times else b


def score(inp: ScoreInput) -> ScoreResult:
    b = inp.epoch_ms
    reg_by_sid: dict[str, RegistryEntry] = {}
    live: set[str] = set()
    for e in inp.registry:
        if entry_alive(inp, e):
            live.add(e.session_id)
            reg_by_sid[e.session_id] = e
        elif e.session_id not in reg_by_sid or e.updated_at > reg_by_sid[e.session_id].updated_at:
            if e.session_id not in live:
                reg_by_sid[e.session_id] = e
    dead_reg = {sid: e for sid, e in reg_by_sid.items() if sid not in live and e.interactive}

    prev = inp.prev_snapshot or {}
    prev_taken = int(prev.get("taken_at", 0))
    prev_sessions = {sid: s for sid, s in (prev.get("sessions") or {}).items() if _snapshot_interactive(s)}
    last_ev = last_event_per_session(inp.events)
    end = inp.prev_epoch_end_ms if inp.prev_epoch_end_ms is not None else previous_epoch_end(inp)
    lookback_from = end - inp.lookback_ms

    sids: set[str] = set(dead_reg) | set(prev_sessions)
    sids |= {sid for sid, ev in last_ev.items() if ev.event == "SessionStart"}
    sids |= {sid for sid, tf in inp.transcripts.items() if lookback_from <= tf.mtime_ms <= end and tf.mtime_ms < b}

    out: dict[str, Candidate] = {}
    for sid in sids:
        tf = inp.transcripts.get(sid)
        reasons: list[str] = []
        tier: str | None = None
        closed = False

        reg = dead_reg.get(sid)
        if reg is not None:
            tier = TIER_A
            if reg.started_at and reg.started_at >= b:
                reasons.append("Its process ended unexpectedly")
            else:
                reasons.append(f"{inp.tool_label} still listed it as running at the restart")

        snap = prev_sessions.get(sid)
        if snap is not None:
            when = fmt_time(prev_taken, inp.now_ms)
            if prev_taken >= end - SNAPSHOT_FRESH_MS:
                tier = tier or TIER_A
                reasons.append(f"Seen open at {when}, just before the restart")
            else:
                tier = tier or TIER_B
                reasons.append(f"Seen open at {when}")

        ev = last_ev.get(sid)
        if ev is not None:
            ev_when = fmt_time(ev.at_ms, inp.now_ms)
            if ev.event == "SessionStart":
                if sid not in live:
                    tier = TIER_A
                    reasons.append(f"Started {ev_when} and never closed (tracking hook)")
            elif ev.reason in USER_CLOSE_REASONS:
                closed = True
                how = {"prompt_input_exit": "with /exit", "clear": "with /clear", "logout": "by logging out",
                       "resume": "by switching with /resume"}.get(ev.reason, f"({ev.reason})")
                reasons.append(f"You closed it {how} at {ev_when}")
            elif ev.at_ms >= end - SHUTDOWN_END_WINDOW_MS:
                tier = tier or TIER_B
                reasons.append(f"Ended at shutdown, {ev_when} (tracking hook)")
            elif reg is None and snap is None:
                closed = True
                reasons.append(f"Ended at {ev_when}, well before the restart")

        if tier is None and tf is not None and lookback_from <= tf.mtime_ms <= end and tf.mtime_ms < b:
            tier = TIER_C
            delta = end - tf.mtime_ms
            reasons.append("The last session active before the restart" if delta < 60_000 else
                           f"Last active {fmt_time(tf.mtime_ms, inp.now_ms)}, {fmt_delta(delta)} before the restart")

        if tier is None and not closed:
            continue
        if tf is None:
            continue  # no transcript -> nothing to resume

        snap_status = (snap or {}).get("status", "")
        last_active = max(
            tf.mtime_ms,
            reg.updated_at if reg else 0,
            int((snap or {}).get("updatedAt") or 0),
        )
        if sid in live:
            state = ST_RUNNING
        elif inp.reopened.get(sid, 0) >= b:
            state = ST_REOPENED
        elif closed and tier != TIER_A:
            state = ST_CLOSED
        elif inp.dismissed.get(sid, 0) >= last_active:
            state = ST_DISMISSED
        else:
            state = ST_INTERRUPTED

        cwd = (reg.cwd if reg else "") or (snap or {}).get("cwd", "") or (ev.cwd if ev else "")
        out[sid] = Candidate(
            env=inp.env,
            session_id=sid,
            state=state,
            tier=tier,
            reasons=reasons,
            cwd=cwd,
            title=(reg.name if reg else "") or (snap or {}).get("name", ""),
            last_active_ms=last_active,
            status_at_end=(reg.status if reg else "") or snap_status,
            transcript=tf.path,
            tool=inp.tool,
        )
    return ScoreResult(candidates=out, live_sids=live, prev_epoch_end_ms=end, registry_by_sid=reg_by_sid)
