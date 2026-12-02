from conftest import HOUR, FakeSource, sid

from claude_reopen.detect.scan import scan_source, snapshot_all
from claude_reopen.detect.store import Store
from claude_reopen.model import ST_INTERRUPTED, ST_RUNNING, TIER_A, TIER_C

B = 1_796_200_000_000


def test_snapshot_rollover(store):
    store.record_snapshot("e", epoch_ms=1000, sessions={"s1": {}}, now_ms=5000)
    store.record_snapshot("e", epoch_ms=1000, sessions={"s1": {}, "s2": {}}, now_ms=6000)
    data = store.load()
    assert Store.previous_epoch_snapshot(data, "e", 1000) is None
    # new epoch at 10000: the stored one (taken 6000) becomes the previous epoch's
    assert set(Store.previous_epoch_snapshot(data, "e", 10_000)["sessions"]) == {"s1", "s2"}
    store.record_snapshot("e", epoch_ms=10_000, sessions={}, now_ms=11_000)
    data = store.load()
    prev = Store.previous_epoch_snapshot(data, "e", 10_000)
    assert prev["taken_at"] == 6000 and set(prev["sessions"]) == {"s1", "s2"}
    # further snapshots in the same epoch keep `previous`
    store.record_snapshot("e", epoch_ms=10_000, sessions={"s3": {}}, now_ms=12_000)
    assert Store.previous_epoch_snapshot(store.load(), "e", 10_000)["taken_at"] == 6000


def test_marks(store):
    store.mark_reopened([("e", "a")], 100)
    store.mark_dismissed([("e", "b")], 200)
    d = store.load()
    assert d["reopened"]["e"]["a"] == 100 and d["dismissed"]["e"]["b"] == 200


def test_scan_end_to_end(fake_home, store):
    a, b, c, running = sid(), sid(), sid(), sid()
    end = B - 60_000
    fake_home.registry(11, a, "/proj/a", B - 3 * HOUR, end, status="busy")
    fake_home.transcript(a, "/proj/a", end, title="Session A")
    fake_home.transcript(b, "/proj/b", end - 2 * HOUR, title="Session B")  # tier C only
    fake_home.transcript(c, "/proj/c", end - 30 * HOUR, title="Old")  # outside lookback
    fake_home.registry(12, running, "/proj/r", B + 1000)
    fake_home.transcript(running, "/proj/r", B + 2000, title="Running")
    sdk = sid()
    fake_home.transcript(sdk, "/tmp/fr-agent-1", end - HOUR, entrypoint="sdk-cli")

    src = FakeSource(fake_home, epoch=B, alive_pids={12})
    cfg = {"lookback_hours": 12, "all_days": 30000, "all_max_per_env": 100}
    scan = scan_source(src, cfg, store, store.load(), now=B + 10 * 60_000)
    by = {x.session_id: x for x in scan.candidates}
    assert by[a].tier == TIER_A and by[a].title == "Session A" and by[a].cwd == "/proj/a"
    assert by[a].status_at_end == "busy" and by[a].git_branch == "main"
    assert by[b].tier == TIER_C and by[b].cwd == "/proj/b"
    assert c not in by and sdk not in by
    all_by = {x.session_id: x for x in scan.sessions}
    assert all_by[running].state == ST_RUNNING
    assert sdk not in all_by
    assert all_by[a].state == ST_INTERRUPTED
    # the scan recorded a snapshot of the live session
    snap = store.load()["snapshots"]["linux:test"]["current"]
    assert set(snap["sessions"]) == {running}


def test_snapshot_survives_registry_pruning(fake_home, store):
    """Claude prunes stale registry entries on its next start: our snapshot must still offer them."""
    a = sid()
    end = B - 60_000
    p = fake_home.registry(21, a, "/proj/a", B - 3 * HOUR, end)
    fake_home.transcript(a, "/proj/a", end - HOUR)
    # agent heartbeat in the previous epoch, while a was alive
    snapshot_all([FakeSource(fake_home, epoch=B - 5 * HOUR, alive_pids={21})], store, now=end - 30_000)
    p.unlink()  # pruned by a fresh `claude` start after the reboot
    scan = scan_source(FakeSource(fake_home, epoch=B), {"lookback_hours": 0}, store, store.load(),
                       want_all=False, now=B + 60_000)
    assert [x.session_id for x in scan.candidates] == [a]
    assert scan.candidates[0].tier == TIER_A


def test_stopped_source_does_not_record_snapshot(fake_home, store):
    src = FakeSource(fake_home, epoch=B, was_stopped=True)
    scan_source(src, {}, store, store.load(), want_all=False, now=B + 1)
    assert "snapshots" not in store.load()
