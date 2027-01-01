"""Decide, per environment, which sessions were open when the previous epoch ended.

Pure logic: all inputs are passed in, so it is fully unit-testable.

Tiers
  A  certainly open: left in the CLI's registry (or lock files) with a dead process; or in our last
     snapshot of the previous epoch (taken close to its end); or the hook saw SessionStart and never
     SessionEnd.
  B  probably open: in an older snapshot of the previous epoch; or the hook saw SessionEnd with
     reason "other" right at the end of the previous epoch (shutdown).
  C  recently active: transcript touched within `lookback` before the end of the previous epoch.

Evidence from before the previous epoch (a start event or lock file left by an older restart, a
snapshot taken long before the end) says nothing about the last restart. A session the user closed
after the evidence was taken, or used again after the restart, is not "interrupted".
"""

from __future__ import annotations

from dataclasses import dataclass, field

from clai_reopen.i18n import _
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
from clai_reopen.util import as_int, fmt_delta, fmt_time

# SessionEnd reasons that mean the user deliberately left the session.
USER_CLOSE_REASONS = {"prompt_input_exit", "clear", "logout", "resume"}
SNAPSHOT_FRESH_MS = 5 * 60 * 1000  # snapshot this close to E counts as "at the end"
SHUTDOWN_END_WINDOW_MS = 2 * 60 * 1000
# A snapshot taken longer than max(this, lookback) before E (the agent was not running at the end)
# is no evidence by itself.
SNAPSHOT_MAX_AGE_MS = 12 * 3600 * 1000
# When our snapshot doesn't tell when the previous epoch started: hook starts and lock files older
# than E - this belong to an older restart.
STALE_EVIDENCE_MS = 7 * 24 * 3600 * 1000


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
    seen_live: dict[str, int] = field(default_factory=dict)  # sid -> ms: a reopened session seen running then
    dismissed: dict[str, int] = field(default_factory=dict)
    lookback_ms: int = 12 * 3600 * 1000
    tool: str = "claude"
    tool_label: str = "Claude"
    # end of the previous epoch for the whole environment (all CLIs); computed from this input if None
    prev_epoch_end_ms: int | None = None
    # a transcript's mtime changes only when its session is used (False for agy: times come from a DB)
    mtime_is_activity: bool = True


def entry_alive(inp: ScoreInput, e: RegistryEntry) -> bool:
    """Lock-based entries (Codex, Antigravity) carry their own flag; Claude's are checked by pid."""
    return bool(e.alive) if e.alive is not None else bool(inp.alive.get(e.pid))


@dataclass
class ScoreResult:
    candidates: dict[str, Candidate]
    live_sids: set[str]
    prev_epoch_end_ms: int
    registry_by_sid: dict[str, RegistryEntry]
    # sessions with registry / snapshot evidence, which only ever holds interactive sessions; hook
    # events and transcripts carry no session kind, so those candidates still need their file checked
    vetted: set[str] = field(default_factory=set)
    # reopened by this app and still starting, not running yet (reopen_holds)
    reopened_sids: set[str] = field(default_factory=set)


# A reopened CLI can take this long to show up as running (Windows Terminal, a WSL distro starting). Until
# then it stays "Reopened", so a second click doesn't open it twice.
REOPEN_GRACE_MS = 60_000
REOPEN_SLACK_MS = 60_000  # the reopen is recorded once the terminal is asked to open: the CLI starts about then


def reopen_holds(reopened_at: int, epoch_ms: int, now_ms: int, ended_at: int = 0, seen_live_at: int = 0) -> bool:
    """Whether a session this app reopened, and that isn't running now, still counts as "Reopened". It does
    only while its CLI may still be starting: for REOPEN_GRACE_MS after the reopen, and not once it is known
    to have run since and stopped: seen running after the reopen (seen_live_at; Claude Code leaves nothing
    behind when its terminal closes), or a run of it that started since seen to have ended (ended_at: a dead
    registry entry's or lock's start, an end event). After that it was closed (its terminal too), and it can
    be reopened again."""
    if reopened_at <= 0 or reopened_at < epoch_ms:
        return False
    if seen_live_at >= reopened_at:
        return False
    if ended_at and ended_at >= max(epoch_ms, reopened_at - REOPEN_SLACK_MS):
        return False
    return now_ms - reopened_at < REOPEN_GRACE_MS


def _snapshot_interactive(s: dict) -> bool:
    return (s.get("kind") or "interactive") == "interactive" and (s.get("entrypoint") or "cli") == "cli"


def previous_epoch_end(inp: ScoreInput) -> int:
    b = inp.epoch_ms
    times: list[int] = []
    if inp.prev_snapshot:
        times.append(as_int(inp.prev_snapshot.get("taken_at")))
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
    prev_taken = as_int(prev.get("taken_at"))
    raw_sessions = prev.get("sessions")
    prev_sessions = ({sid: s for sid, s in raw_sessions.items() if isinstance(s, dict) and _snapshot_interactive(s)}
                     if isinstance(raw_sessions, dict) else {})
    last_ev = last_event_per_session(inp.events)
    # the newest sign that a run of a session ended: a dead registry entry / lock (when it started), an end event
    ended: dict[str, int] = {}
    for e in inp.registry:
        if e.session_id not in live:
            ended[e.session_id] = max(ended.get(e.session_id, 0), e.started_at)
    for sid, ev in last_ev.items():
        if ev.event != "SessionStart":
            ended[sid] = max(ended.get(sid, 0), ev.at_ms)
    reopened_sids = {sid for sid, at in inp.reopened.items()
                     if sid not in live and reopen_holds(as_int(at), b, inp.now_ms, ended.get(sid, 0),
                                                         as_int(inp.seen_live.get(sid)))}
    end = inp.prev_epoch_end_ms if inp.prev_epoch_end_ms is not None else previous_epoch_end(inp)
    lookback_from = end - inp.lookback_ms
    # start of the previous epoch, recorded with our snapshot; evidence from before it is about an older restart
    prev_start = as_int(prev.get("epoch"))
    stale_before = prev_start if 0 < prev_start <= prev_taken else end - STALE_EVIDENCE_MS
    snap_usable = prev_taken >= end - max(inp.lookback_ms, SNAPSHOT_MAX_AGE_MS)

    sids: set[str] = set(dead_reg) | (set(prev_sessions) if snap_usable else set())
    sids |= {sid for sid, ev in last_ev.items() if ev.event == "SessionStart"}
    sids |= {sid for sid, tf in inp.transcripts.items() if lookback_from <= tf.mtime_ms <= end and tf.mtime_ms < b}

    out: dict[str, Candidate] = {}
    vetted: set[str] = set()
    for sid in sids:
        tf = inp.transcripts.get(sid)
        reasons: list[str] = []
        user_closed: list[str] = []  # reasons that no longer hold if the session ran again later
        tier: str | None = None

        reg = dead_reg.get(sid)
        # a lock-file entry (pid 0) may be an old file reused by a later run: its newest sign of life is
        # the rollout's mtime, not the lock's own
        reg_seen = 0
        if reg is not None:
            reg_seen = max(reg.started_at, reg.updated_at) if reg.pid == 0 else reg.started_at
        reg_counts = reg is not None and not (0 < reg_seen < stale_before)
        if reg is not None and reg_counts:
            tier = TIER_A
            if reg.started_at and reg.started_at >= b:
                reasons.append(_("Its process ended unexpectedly"))
            else:
                reasons.append(_("{agent} still listed it as running at the restart").format(agent=inp.tool_label))

        snap = prev_sessions.get(sid)
        snap_counts = snap is not None and snap_usable
        if snap_counts:
            when = fmt_time(prev_taken, inp.now_ms)
            if prev_taken >= end - SNAPSHOT_FRESH_MS:
                tier = tier or TIER_A
                reasons.append(_("Seen open at {time}, just before the restart").format(time=when))
            else:
                tier = tier or TIER_B
                reasons.append(_("Seen open at {time}").format(time=when))

        ev = last_ev.get(sid)
        closed_at: int | None = None
        if ev is not None:
            ev_when = fmt_time(ev.at_ms, inp.now_ms)
            if ev.event == "SessionStart":
                if sid not in live and ev.at_ms >= stale_before:
                    tier = TIER_A
                    reasons.append(_("Started {time} and never closed (tracking hook)").format(time=ev_when))
            elif ev.reason in USER_CLOSE_REASONS:
                closed_at = ev.at_ms
                how = {"prompt_input_exit": _("You closed it with /exit at {time}"),
                       "clear": _("You closed it with /clear at {time}"),
                       "logout": _("You closed it by logging out at {time}"),
                       "resume": _("You closed it by switching with /resume at {time}")}.get(ev.reason)
                # i18n: {how} is a technical reason from Claude Code, in English
                user_closed.append(how.format(time=ev_when) if how else
                                   _("You closed it ({how}) at {time}").format(how=ev.reason, time=ev_when))
                reasons.append(user_closed[-1])
            elif ev.at_ms >= b:
                closed_at = ev.at_ms
                reasons.append(_("Ended at {time}, after the restart").format(time=ev_when))
            elif ev.at_ms >= end - SHUTDOWN_END_WINDOW_MS:
                tier = tier or TIER_B
                reasons.append(_("Ended at shutdown, {time} (tracking hook)").format(time=ev_when))
            elif not reg_counts and not snap_counts:
                closed_at = ev.at_ms
                user_closed.append(_("Ended at {time}, well before the restart").format(time=ev_when))
                reasons.append(user_closed[-1])

        closed = False
        if closed_at is not None:
            # the end beats the evidence it postdates; a registry entry started later, or a snapshot
            # taken later, means the session ran again after that end
            ran_again = ((reg is not None and reg_counts and reg.started_at > closed_at)
                         or (snap_counts and prev_taken > closed_at))
            if not ran_again:
                closed = True
                tier = None
            else:  # it ran again: "you closed it" no longer explains anything
                reasons = [r for r in reasons if r not in user_closed]

        if tier is None and tf is not None and lookback_from <= tf.mtime_ms <= end and tf.mtime_ms < b:
            tier = TIER_C
            delta = end - tf.mtime_ms
            reasons.append(_("The last session active before the restart") if delta < 60_000 else
                           _("Last active {time}, {delta} before the restart").format(
                               time=fmt_time(tf.mtime_ms, inp.now_ms), delta=fmt_delta(delta)))

        if tier is None and not closed:
            continue
        if tf is None:
            continue  # no transcript -> nothing to resume

        if (tier in (TIER_A, TIER_B) and not closed and sid not in live and inp.mtime_is_activity
                and tf.mtime_ms >= b):
            # used again after the restart (resumed by hand, since ended): the old evidence no longer
            # means "interrupted". Keep it listed, but don't preselect it.
            current_run = ((reg is not None and reg_counts and reg.started_at >= b)
                           or (ev is not None and ev.event == "SessionStart" and ev.at_ms >= b))
            if not current_run:
                tier = TIER_C
                reasons.append(_("Used again after the restart, last at {time}").format(
                    time=fmt_time(tf.mtime_ms, inp.now_ms)))

        if reg_counts or snap_counts:
            vetted.add(sid)
        snap_d = snap or {}
        last_active = max(tf.mtime_ms, reg.updated_at if reg else 0, as_int(snap_d.get("updatedAt")))
        if sid in live:
            state = ST_RUNNING
        elif sid in reopened_sids:
            state = ST_REOPENED
        elif closed:
            state = ST_CLOSED
        elif 0 < as_int(inp.dismissed.get(sid)) >= last_active:
            state = ST_DISMISSED
        else:
            state = ST_INTERRUPTED

        cwd = (reg.cwd if reg else "") or str(snap_d.get("cwd") or "") or (ev.cwd if ev else "")
        out[sid] = Candidate(
            env=inp.env,
            session_id=sid,
            state=state,
            tier=tier,
            reasons=reasons,
            cwd=cwd,
            title=(reg.name if reg else "") or str(snap_d.get("name") or ""),
            last_active_ms=last_active,
            status_at_end=(reg.status if reg else "") or str(snap_d.get("status") or ""),
            transcript=tf.path,
            tool=inp.tool,
        )
    return ScoreResult(candidates=out, live_sids=live, prev_epoch_end_ms=end, registry_by_sid=reg_by_sid,
                       vetted=vetted, reopened_sids=reopened_sids)
