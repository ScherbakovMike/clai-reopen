"""Regression tests for the detection-core review: closes vs snapshots, activity after the restart,
hook-only evidence, unknown lock state, stale evidence, robust parsing, guessed epochs, state file."""

import errno
import json
import sys
from pathlib import Path

import pytest
from conftest import HOUR, FakeSource, sid, write_agy, write_codex_rollout

from clai_reopen import tools
from clai_reopen.detect import scan as scan_mod
from clai_reopen.detect.scan import scan_source, snapshot_all
from clai_reopen.detect.scoring import STALE_EVIDENCE_MS, ScoreInput, score
from clai_reopen.model import (
    ST_CLOSED,
    ST_INTERRUPTED,
    TIER_A,
    TIER_C,
    Env,
    HookEvent,
    RegistryEntry,
    TranscriptFile,
    is_session_id,
)
from clai_reopen.parsing import history as hist_mod
from clai_reopen.parsing import registry as reg_mod
from clai_reopen.sysinfo import boot, locks, winapi
from clai_reopen.tools.agy import looks_temporary, parse_time_ms, uri_to_path

ENV = Env(env_id="linux:t", kind="linux", label="T", claude_dir=Path("/x"), home=Path("/h"))
B = 1_796_200_000_000
MIN = 60_000
DAY = 24 * HOUR


def tf(s, mtime):
    return TranscriptFile(s, Path(f"/x/{s}.jsonl"), mtime, 100)


def run(**kw):
    base = dict(env=ENV, now_ms=B + 30 * MIN, epoch_ms=B, registry=[], alive={}, transcripts={})
    base.update(kw)
    return score(ScoreInput(**base))


# -- 1: a close seen by the hook beats an older snapshot -------------------------------------------
def test_exit_after_the_last_snapshot_is_closed():
    s = sid()
    end = B - 2 * MIN
    r = run(prev_snapshot={"taken_at": end - MIN, "sessions": {s: {"cwd": "/p"}}},
            events=[HookEvent(s, "SessionStart", end - HOUR), HookEvent(s, "SessionEnd", end - 30_000,
                                                                       "prompt_input_exit")],
            transcripts={s: tf(s, end - 30_000)})
    c = r.candidates[s]
    assert c.state == ST_CLOSED and not c.preselect


def test_snapshot_taken_after_the_close_means_it_ran_again():
    s = sid()
    end = B - 2 * MIN
    r = run(prev_snapshot={"taken_at": end, "sessions": {s: {"cwd": "/p"}}},
            events=[HookEvent(s, "SessionEnd", end - HOUR, "clear")], transcripts={s: tf(s, end)})
    assert (r.candidates[s].tier, r.candidates[s].state) == (TIER_A, ST_INTERRUPTED)


# -- 2: evidence from the current epoch ----------------------------------------------------------
def test_used_again_after_the_restart_is_not_preselected():
    s = sid()
    end = B - 2 * MIN
    r = run(prev_snapshot={"taken_at": end, "sessions": {s: {"cwd": "/p"}}}, transcripts={s: tf(s, B + 10 * MIN)},
            tool="codex")
    c = r.candidates[s]
    assert c.tier == TIER_C and c.state == ST_INTERRUPTED and not c.preselect
    assert "after the restart" in c.reasons[-1]


def test_agy_times_are_not_activity():
    s = sid()
    end = B - 2 * MIN
    r = run(prev_snapshot={"taken_at": end, "sessions": {s: {}}}, transcripts={s: tf(s, B + 10 * MIN)},
            tool="agy", mtime_is_activity=False)
    assert r.candidates[s].tier == TIER_A


def test_hook_end_after_the_restart_is_closed_not_shutdown():
    s = sid()
    end = B - 2 * MIN
    r = run(prev_snapshot={"taken_at": end - 3 * HOUR, "sessions": {s: {}}},
            events=[HookEvent(s, "SessionStart", B + 5 * MIN, source="resume"), HookEvent(s, "SessionEnd", B + 10 * MIN, "other")],
            transcripts={s: tf(s, B + 10 * MIN), sid(): tf(sid(), end)})
    c = r.candidates[s]
    assert c.state == ST_CLOSED and not c.preselect
    assert not any("shutdown" in x for x in c.reasons)


def test_crash_in_the_current_epoch_stays_tier_a():
    s = sid()
    r = run(registry=[RegistryEntry(pid=1, session_id=s, cwd="/p", started_at=B + MIN, updated_at=B + 2 * MIN)],
            alive={1: False}, transcripts={s: tf(s, B + 3 * MIN)})
    assert r.candidates[s].tier == TIER_A and r.candidates[s].preselect


# -- 10: stale evidence --------------------------------------------------------------------------
def test_old_hook_start_is_not_tier_a():
    s, other = sid(), sid()
    end = B - 2 * MIN
    r = run(events=[HookEvent(s, "SessionStart", end - STALE_EVIDENCE_MS - HOUR)],
            transcripts={s: tf(s, end - STALE_EVIDENCE_MS - HOUR), other: tf(other, end)})
    assert s not in r.candidates


def test_start_before_the_previous_epoch_is_stale_when_the_snapshot_knows_it():
    s, other = sid(), sid()
    end = B - 2 * MIN
    prev = {"taken_at": end, "epoch": end - 2 * DAY, "sessions": {}}
    r = run(prev_snapshot=prev, events=[HookEvent(s, "SessionStart", end - 3 * DAY)],
            transcripts={s: tf(s, end - 3 * DAY), other: tf(other, end)})
    assert s not in r.candidates
    r = run(prev_snapshot=prev, events=[HookEvent(s, "SessionStart", end - DAY)],
            transcripts={s: tf(s, end - DAY), other: tf(other, end)})
    assert r.candidates[s].tier == TIER_A


def test_old_codex_lock_is_not_tier_a():
    s, other = sid(), sid()
    end = B - 2 * MIN
    old = end - STALE_EVIDENCE_MS - DAY
    e = RegistryEntry(pid=0, session_id=s, cwd="", started_at=old, updated_at=old, alive=False)
    r = run(registry=[e], transcripts={s: tf(s, old), other: tf(other, end)}, tool="codex")
    assert s not in r.candidates



def test_reused_old_codex_lock_counts_from_the_rollout():
    """An old lock file reused by a run just before the restart: the rollout's mtime is the evidence."""
    s = sid()
    end = B - 2 * MIN
    old = end - STALE_EVIDENCE_MS - DAY
    e = RegistryEntry(pid=0, session_id=s, cwd="", started_at=old, updated_at=end - MIN, alive=False)
    r = run(registry=[e], transcripts={s: tf(s, end - MIN)}, tool="codex")
    assert r.candidates[s].tier == TIER_A and r.candidates[s].preselect


def test_ran_again_after_exit_drops_the_exit_reason():
    s = sid()
    end = B - 2 * MIN
    r = run(registry=[RegistryEntry(pid=1, session_id=s, cwd="/p", started_at=end - HOUR, updated_at=end)],
            alive={1: False}, events=[HookEvent(s, "SessionEnd", end - 2 * HOUR, "prompt_input_exit")],
            transcripts={s: tf(s, end)})
    c = r.candidates[s]
    assert c.tier == TIER_A and not any(x.startswith("You closed it") for x in c.reasons)

def test_snapshot_long_before_the_end_is_no_evidence():
    s, other = sid(), sid()
    end = B - 2 * MIN
    r = run(prev_snapshot={"taken_at": end - 20 * HOUR, "sessions": {s: {}}},
            transcripts={s: tf(s, end - 20 * HOUR), other: tf(other, end)})
    assert s not in r.candidates


# -- 3: hook-only evidence needs the session file's kind -------------------------------------------
def test_hook_only_sdk_run_is_not_offered(fake_home, store):
    s = sid()
    end = B - MIN
    fake_home.transcript(s, "/work/script", end - 10 * MIN, entrypoint="sdk-cli")
    fake_home.event(s, "SessionStart", end - 11 * MIN)  # a `claude -p` killed by its caller
    scan = scan_source(FakeSource(fake_home, epoch=B), {"lookback_hours": 12, "all_days": 30000}, store,
                       store.load(), now=B + MIN)
    assert s not in {c.session_id for c in scan.candidates}


# -- 4: unknown lock state is not "free" ----------------------------------------------------------
class UnknownLocks(FakeSource):
    def locked(self, paths):
        return {p: None for p in paths}


def test_codex_lock_of_unknown_state_is_no_evidence(fake_home, store):
    s = sid()
    write_codex_rollout(fake_home.home, s, "/work/live", B + 50_000)
    d = fake_home.home / ".codex" / "thread-writer-locks"
    d.mkdir(parents=True)
    (d / f"{s}.lock").write_text("")
    scan = scan_source(UnknownLocks(fake_home, epoch=B), {"lookback_hours": 12, "all_days": 30000}, store,
                       store.load(), now=B + MIN)
    assert s not in {c.session_id for c in scan.candidates}
    assert tools.get("codex").lock_entries(UnknownLocks(fake_home, epoch=B)) == []


def test_lock_probe_output_keeps_unknown():
    out = locks.parse_lock_probe("held /a\nfree /b c\nunknown /d\nmissing /e\ngarbage\n")
    assert out == {"/a": True, "/b c": False, "/d": None, "/e": None}


def test_locked_map_keeps_none(tmp_path):
    missing = tmp_path / "nope.lock"
    free = tmp_path / "free.lock"
    free.write_text("")
    assert locks.locked_map([missing, free]) == {missing: None, free: False}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows byte-range locks")
def test_windows_lock_held_by_another_handle(tmp_path):
    import msvcrt

    p = tmp_path / "held.lock"
    p.write_text("x")
    with open(p, "r+b") as f:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            assert locks.is_locked(p) is True
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    assert locks.is_locked(p) is False


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX locks")
def test_posix_lock_errors(tmp_path, monkeypatch):
    import fcntl

    p = tmp_path / "x.lock"
    p.write_text("")
    with open(p) as holder:
        fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
        assert locks.is_locked(p) is True
    assert locks.is_locked(p) is False

    def no_locks(fd, op):
        raise OSError(errno.ENOLCK, "no locks")

    monkeypatch.setattr(locks.fcntl, "flock", no_locks)
    assert locks.is_locked(p) is None  # e.g. NFS without lockd: can't tell, not "held"


# -- 6: Go timestamps on any Python ----------------------------------------------------------------
@pytest.mark.parametrize("frac", ["", ".9", ".96", ".961", ".9618", ".96185", ".961856", ".9618567", ".961856789"])
def test_agy_time_any_fraction_length(frac):
    ms = parse_time_ms(f"2026-12-02 12:32:34{frac}+00:00")
    assert 1796214754000 <= ms <= 1796214754999
    assert ms == 1796214754000 + int((frac[1:] + "000")[:3] or 0)


def test_agy_time_edge_values():
    assert parse_time_ms("2026-12-02T12:32:34.5Z") == 1796214754500
    assert parse_time_ms("0001-01-01 00:00:00+00:00") == 0  # Go's zero time
    assert parse_time_ms("garbage") == 0 and parse_time_ms(None) == 0
    assert parse_time_ms(1796214754) == 1796214754000


# -- 14: Antigravity paths ---------------------------------------------------------------------------
def test_temporary_paths_are_anchored():
    assert looks_temporary("/tmp/scratch-1") and looks_temporary("C:\\Users\\a\\AppData\\Local\\Temp\\x")
    assert looks_temporary("/home/sam/x/fr-agent-12")
    assert not looks_temporary("/home/sam/tmp/app")
    assert not looks_temporary("D:\\Temp\\billing")


def test_uri_with_host_keeps_it():
    assert uri_to_path("file://wsl.localhost/Ubuntu/home/sam/app", windows=True) == "\\\\wsl.localhost\\Ubuntu\\home\\sam\\app"
    assert uri_to_path("file://localhost/home/sam/app", windows=False) == "/home/sam/app"


# -- 11: odd field types -------------------------------------------------------------------------
def test_is_session_id_types():
    good = "0f5b9d6e-1111-4c4c-9a9a-123456789abc"
    assert is_session_id(good)
    assert not is_session_id(good + "\n")
    assert not is_session_id(12345) and not is_session_id(None) and not is_session_id(["x"])


def test_registry_and_history_survive_odd_types(fake_home):
    s = sid()
    (fake_home.claude / "sessions" / "5.json").write_text(json.dumps({"pid": 5, "sessionId": 12345}))
    fake_home.registry(6, s, "/p", B)
    assert [e.session_id for e in reg_mod.read_registry(fake_home.claude)] == [s]
    (fake_home.claude / "history.jsonl").write_text(
        json.dumps({"sessionId": s, "timestamp": "2026-12-01T10:00:00Z", "display": "x", "project": "/p"}) + "\n"
        + json.dumps({"sessionId": 7, "timestamp": 1}) + "\n")
    h = hist_mod.read_history(fake_home.claude)
    assert h[s].last_at_ms == 0 and h[s].last_prompt == "x"


def test_scan_survives_a_failing_registry_and_history(fake_home, store, monkeypatch):
    a = sid()
    fake_home.transcript(a, "/proj/a", B - HOUR, title="A")
    claude = tools.get("claude")

    def boom(*args, **kw):
        raise TypeError("odd file")

    monkeypatch.setattr(claude, "registry", boom)
    monkeypatch.setattr(claude, "history", boom)
    scan = scan_source(FakeSource(fake_home, epoch=B), {"lookback_hours": 12, "all_days": 30000}, store,
                       store.load(), now=B + MIN)
    assert [c.session_id for c in scan.candidates] == [a]
    assert any("odd file" in e for e in scan.errors)


# -- 9: guessed epochs and unknown liveness ---------------------------------------------------------
class GuessedEpoch(FakeSource):
    epoch_fallback = True


def test_guessed_epoch_records_and_offers_nothing(fake_home, store):
    a = sid()
    fake_home.transcript(a, "/proj/a", B - HOUR, title="A")
    store.record_snapshot("linux:test", B - DAY, {a: {}}, B - MIN)
    before = store.load()["snapshots"]
    scan = scan_source(GuessedEpoch(fake_home, epoch=B), {"lookback_hours": 12, "all_days": 30000}, store,
                       store.load(), now=B + MIN)
    assert scan.candidates == [] and scan.errors
    assert a in {c.session_id for c in scan.sessions}
    assert store.load()["snapshots"] == before
    snapshot_all([GuessedEpoch(fake_home, epoch=B)], store, now=B + MIN)
    assert store.load()["snapshots"] == before


def test_store_ignores_impossible_epochs(store):
    store.record_snapshot("e", epoch_ms=10_000_000, sessions={"s": {}}, now_ms=5_000)  # in the future
    store.record_snapshot("e", epoch_ms=0, sessions={"s": {}}, now_ms=5_000)  # unknown
    assert "snapshots" not in store.load()


class UnknownLiveness(FakeSource):
    def liveness(self, entries, epoch_ms):
        return {}


def test_unknown_liveness_is_neither_live_nor_dead(fake_home, store):
    a = sid()
    fake_home.registry(11, a, "/proj/a", B - 3 * HOUR, B - MIN)
    fake_home.transcript(a, "/proj/a", B - 30 * DAY)  # outside the "recently active" window
    fake_home.transcript(sid(), "/proj/b", B - MIN)
    cfg = {"lookback_hours": 12, "all_days": 30000}
    scan = scan_source(UnknownLiveness(fake_home, epoch=B), cfg, store, store.load(), now=B + MIN)
    assert a not in {c.session_id for c in scan.candidates}
    scan = scan_source(FakeSource(fake_home, epoch=B), cfg, store, store.load(), now=B + MIN)  # known dead
    assert {c.session_id: c.tier for c in scan.candidates}[a] == TIER_A


# -- 12: state file ---------------------------------------------------------------------------------
def test_corrupt_state_file_is_kept_aside(store):
    store.dir.mkdir(parents=True, exist_ok=True)
    store.path.write_bytes(b"\x00" * 64)  # what a power cut can leave behind
    assert store.load() == {"version": 1}
    assert list(store.dir.glob("state.corrupt-*.json"))
    store.mark_dismissed([("e", "s")], 1)
    assert store.load()["dismissed"] == {"e": {"s": 1}}


# -- 13 + tools filter: the heartbeat and extra Claude dirs ------------------------------------------
def test_heartbeat_reads_only_live_markers(fake_home, store, monkeypatch):
    s = sid()
    write_codex_rollout(fake_home.home, s, "/w", B - MIN)
    d = fake_home.home / ".codex" / "thread-writer-locks"
    d.mkdir(parents=True)
    (d / f"{s}.lock").write_text("")

    def no_walk(*a, **kw):
        raise AssertionError("the heartbeat must not walk every rollout")

    monkeypatch.setattr(tools.get("codex"), "list_rollouts", no_walk)
    snapshot_all([FakeSource(fake_home, epoch=B, held_locks={s})], store, now=B + MIN)
    assert set(store.load()["snapshots"]["linux:test|codex"]["current"]["sessions"]) == {s}


def test_extra_claude_dir_source_scans_only_claude(fake_home, store):
    write_codex_rollout(fake_home.home, sid(), "/w", B - HOUR)
    write_agy(fake_home.home, [{"id": sid(), "modified": "2026-12-02 08:00:00+00:00", "uris": ["file:///w"]}])
    src = FakeSource(fake_home, epoch=B)
    src.tools = ("claude",)
    _epoch, _alive, data, _errors = scan_mod._collect(src, B + MIN)
    assert set(data) == {"claude"}


# -- 8: Windows logon time ---------------------------------------------------------------------------
def test_windows_epoch_prefers_session_logon_time(monkeypatch):
    logon_ms = 1_796_100_000_000
    monkeypatch.setattr(winapi, "session_logon_filetime", lambda: winapi.unix_ms_to_filetime(logon_ms))
    assert boot.windows_epoch_ms() == logon_ms


@pytest.mark.skipif(sys.platform != "win32", reason="Windows API")
def test_session_logon_time_is_readable_without_elevation():
    import time

    ft = winapi.session_logon_filetime()
    assert ft is not None and 0 < winapi.filetime_to_unix_ms(ft) <= time.time() * 1000


def test_proc_clk_tck_is_positive():
    from clai_reopen.sysinfo import proc

    assert proc.clk_tck() > 0
    assert proc.parse_etime("x-01:00") is None and proc.parse_etime("1:zz") is None


def test_macos_ps_failure_is_unknown_not_dead(monkeypatch):
    """ps failing must not turn running sessions into "interrupted" ones."""
    from clai_reopen.sysinfo import proc

    def boom(*a, **kw):
        raise OSError("no ps")

    monkeypatch.setattr(proc.subprocess, "run", boom)
    assert proc._macos_alive_many([RegistryEntry(pid=7, session_id="s", cwd="/", started_at=1)]) == {}
