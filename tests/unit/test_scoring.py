from pathlib import Path

from conftest import HOUR, sid

from clai_reopen.detect.scoring import ScoreInput, score
from clai_reopen.model import (
    ST_CLOSED,
    ST_DISMISSED,
    ST_INTERRUPTED,
    ST_REOPENED,
    ST_RUNNING,
    TIER_A,
    TIER_B,
    TIER_C,
    Env,
    HookEvent,
    RegistryEntry,
    TranscriptFile,
)

ENV = Env(env_id="linux:t", kind="linux", label="T", claude_dir=Path("/x"), home=Path("/h"))
B = 1_796_200_000_000  # epoch start (boot)
NOW = B + 10 * 60 * 1000


def tf(s, mtime):
    return TranscriptFile(s, Path(f"/x/{s}.jsonl"), mtime, 100)


def reg(pid, s, started, updated=None, **kw):
    return RegistryEntry(pid=pid, session_id=s, cwd="/p", started_at=started, updated_at=updated or started, **kw)


def run(**kw):
    base = dict(env=ENV, now_ms=NOW, epoch_ms=B, registry=[], alive={}, transcripts={})
    base.update(kw)
    return score(ScoreInput(**base))


def test_dead_registry_entry_is_tier_a():
    s = sid()
    r = run(registry=[reg(1, s, B - 5 * HOUR, B - 600_000, status="busy")], transcripts={s: tf(s, B - 600_000)})
    c = r.candidates[s]
    assert (c.tier, c.state, c.status_at_end) == (TIER_A, ST_INTERRUPTED, "busy")
    assert c.preselect


def test_live_entry_is_running_not_candidate_unless_other_evidence():
    s = sid()
    r = run(registry=[reg(1, s, B + 1000)], alive={1: True}, transcripts={s: tf(s, B + 5000)})
    assert s in r.live_sids and s not in r.candidates


def test_session_reopened_by_resume_is_running():
    """Resumed after boot: live registry entry, previous snapshot also had it."""
    s = sid()
    prev = {"taken_at": B - 60_000, "sessions": {s: {"cwd": "/p"}}}
    r = run(registry=[reg(7, s, B + 60_000)], alive={7: True}, transcripts={s: tf(s, B + 70_000)}, prev_snapshot=prev)
    assert r.candidates[s].state == ST_RUNNING


def test_crashed_in_current_epoch_is_tier_a():
    s = sid()
    r = run(registry=[reg(1, s, B + 60_000)], alive={1: False}, transcripts={s: tf(s, B + 90_000)})
    c = r.candidates[s]
    assert c.tier == TIER_A and "unexpectedly" in c.reasons[0]


def test_fresh_snapshot_is_tier_a_old_snapshot_is_tier_b():
    s1, s2 = sid(), sid()
    end = B - 120_000
    fresh = {"taken_at": end, "sessions": {s1: {"cwd": "/a", "status": "idle"}}}
    r = run(prev_snapshot=fresh, transcripts={s1: tf(s1, end - HOUR)})
    assert r.candidates[s1].tier == TIER_A
    old = {"taken_at": end - 3 * HOUR, "sessions": {s2: {"cwd": "/b"}}}
    # something else was active until `end`, so the snapshot is 3h older than E
    other = sid()
    r = run(prev_snapshot=old, transcripts={s2: tf(s2, end - 4 * HOUR), other: tf(other, end)})
    assert r.candidates[s2].tier == TIER_B
    assert r.prev_epoch_end_ms == end


def test_snapshot_ignores_non_interactive():
    s = sid()
    snap = {"taken_at": B - 1000, "sessions": {s: {"kind": "bg"}}}
    # transcript outside the lookback window, so only the (ignored) snapshot could make it a candidate
    assert s not in run(prev_snapshot=snap, transcripts={s: tf(s, B - 13 * HOUR)}).candidates


def test_hook_start_without_end_is_tier_a():
    s = sid()
    r = run(events=[HookEvent(s, "SessionStart", B - HOUR)], transcripts={s: tf(s, B - 2 * HOUR)})
    assert r.candidates[s].tier == TIER_A


def test_hook_end_user_exit_is_closed_even_if_recent():
    s = sid()
    r = run(events=[HookEvent(s, "SessionStart", B - 2 * HOUR), HookEvent(s, "SessionEnd", B - 60_000, "prompt_input_exit")],
            transcripts={s: tf(s, B - 60_000)})
    assert r.candidates[s].state == ST_CLOSED


def test_hook_end_other_at_shutdown_is_tier_b():
    s = sid()
    end = B - 300_000
    r = run(events=[HookEvent(s, "SessionStart", end - HOUR), HookEvent(s, "SessionEnd", end, "other")],
            transcripts={s: tf(s, end - 10_000)})
    c = r.candidates[s]
    assert c.tier == TIER_B and c.state == ST_INTERRUPTED


def test_hook_end_other_long_before_restart_is_closed():
    s, other = sid(), sid()
    end = B - 300_000
    r = run(events=[HookEvent(s, "SessionEnd", end - 3 * HOUR, "other")],
            transcripts={s: tf(s, end - 3 * HOUR), other: tf(other, end)})
    assert r.candidates[s].state == ST_CLOSED


def test_registry_beats_hook_end():
    """A dead registry entry is direct evidence even if an 'other' end event exists."""
    s, other = sid(), sid()
    end = B - 300_000
    r = run(registry=[reg(1, s, end - 5 * HOUR, end)],
            events=[HookEvent(s, "SessionEnd", end - 3 * HOUR, "other")],
            transcripts={s: tf(s, end), other: tf(other, end)})
    assert r.candidates[s].tier == TIER_A and r.candidates[s].state == ST_INTERRUPTED


def test_tier_c_window():
    inside, outside, after_boot = sid(), sid(), sid()
    end = B - 60_000
    r = run(transcripts={inside: tf(inside, end - 11 * HOUR), outside: tf(outside, end - 13 * HOUR),
                         after_boot: tf(after_boot, B + 1000)},
            lookback_ms=12 * HOUR)
    # E is the newest pre-boot activity
    assert r.prev_epoch_end_ms == end - 11 * HOUR
    r = run(transcripts={inside: tf(inside, end - 11 * HOUR), outside: tf(outside, end - 13 * HOUR),
                         sid(): tf(sid(), end)}, lookback_ms=12 * HOUR)
    assert r.candidates[inside].tier == TIER_C
    assert outside not in r.candidates
    assert after_boot not in r.candidates
    assert not r.candidates[inside].preselect


def test_reopened_and_dismissed_states():
    a, b, c = sid(), sid(), sid()
    regs = [reg(1, a, B - HOUR), reg(2, b, B - HOUR, B - 1000), reg(3, c, B - HOUR, B - 1000)]
    tfs = {a: tf(a, B - 1000), b: tf(b, B - 1000), c: tf(c, B - 1000)}
    r = run(registry=regs, transcripts=tfs, reopened={a: B + 5000, c: B - 10 * HOUR}, dismissed={b: B + 1})
    assert r.candidates[a].state == ST_REOPENED
    assert r.candidates[b].state == ST_DISMISSED
    assert r.candidates[c].state == ST_INTERRUPTED  # reopened in an older epoch doesn't count


def test_dismissal_expires_when_session_is_active_again():
    s = sid()
    r = run(registry=[reg(1, s, B - HOUR, B - 1000)], transcripts={s: tf(s, B - 1000)}, dismissed={s: B - 2 * HOUR})
    assert r.candidates[s].state == ST_INTERRUPTED


def test_no_transcript_means_nothing_to_resume():
    s = sid()
    assert s not in run(registry=[reg(1, s, B - HOUR)]).candidates


def test_non_interactive_registry_entries_ignored():
    s = sid()
    r = run(registry=[reg(1, s, B - HOUR, kind="bg")], transcripts={s: tf(s, B - 20 * HOUR)})
    assert s not in r.candidates


def test_same_session_two_pids_one_alive_is_running():
    s = sid()
    r = run(registry=[reg(1, s, B - HOUR), reg(2, s, B + 1000)], alive={1: False, 2: True}, transcripts={s: tf(s, B + 2000)})
    assert s in r.live_sids
    assert s not in r.candidates  # the dead pid of a live session is no evidence of anything
    # with previous-epoch evidence it is listed, as running
    r = run(registry=[reg(1, s, B - HOUR), reg(2, s, B + 1000)], alive={1: False, 2: True},
            transcripts={s: tf(s, B + 2000)}, prev_snapshot={"taken_at": B - 60_000, "sessions": {s: {}}})
    assert r.candidates[s].state == ST_RUNNING


def test_prev_epoch_end_defaults_to_epoch_when_no_data():
    assert run().prev_epoch_end_ms == B
