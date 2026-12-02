"""Codex and Antigravity: parsing, liveness via lock files, and detection through the shared scorer."""

import datetime as dt
import os

from conftest import HOUR, FakeSource, sid, write_agy, write_codex_rollout

from clai_reopen import tools
from clai_reopen.detect.scan import scan_source, snapshot_all
from clai_reopen.model import ST_INTERRUPTED, ST_RUNNING, TIER_A, TIER_C, TranscriptFile
from clai_reopen.tools.agy import looks_temporary, parse_time_ms, uri_to_path

B = 1_796_200_000_000


def iso(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f") + "1+00:00"


# -- Codex -----------------------------------------------------------------------------------------
def test_codex_meta(fake_home):
    s = sid()
    p = write_codex_rollout(fake_home.home, s, "/work/api", B - HOUR, prompts=("Add pagination", "Now add tests"),
                            branch="feat/x")
    codex = tools.get("codex")
    tfs = codex.list_rollouts(FakeSource(fake_home, epoch=B).env)
    assert list(tfs) == [s] and tfs[s].path == p
    m = codex.read_meta(FakeSource(fake_home, epoch=B).env, tfs[s], 1024 * 1024)
    assert (m.cwd, m.git_branch, m.entrypoint) == ("/work/api", "feat/x", "cli")
    assert m.ai_title == "Add pagination"  # first real prompt, not the <environment_context>
    assert m.last_prompt == "Now add tests"
    assert m.has_user_message and m.interactive


def test_codex_exec_runs_are_not_interactive(fake_home):
    s = sid()
    write_codex_rollout(fake_home.home, s, "/tmp/x", B - HOUR, originator="codex_exec")
    env = FakeSource(fake_home, epoch=B).env
    codex = tools.get("codex")
    m = codex.read_meta(env, codex.list_rollouts(env)[s], 1024 * 1024)
    assert not m.interactive


def test_codex_stale_lock_is_tier_a_and_held_lock_is_running(fake_home, store):
    dead, live, recent = sid(), sid(), sid()
    end = B - 60_000
    write_codex_rollout(fake_home.home, dead, "/work/a", end - 5 * 60_000, prompts=("Refactor the parser",))
    write_codex_rollout(fake_home.home, live, "/work/b", B + 60_000, prompts=("Still going",))
    write_codex_rollout(fake_home.home, recent, "/work/c", end - 2 * HOUR, prompts=("Old question",))
    locks = fake_home.home / ".codex" / "thread-writer-locks"
    locks.mkdir(parents=True)
    (locks / f"{dead}.lock").write_text("")  # left behind: the process was killed by the restart
    os.utime(locks / f"{dead}.lock", ((end - HOUR) / 1000, (end - HOUR) / 1000))  # created when it started
    (locks / f"{live}.lock").write_text("")
    (locks / ".coordination.lock").write_text("")
    src = FakeSource(fake_home, epoch=B, held_locks={live})
    scan = scan_source(src, {"lookback_hours": 12, "all_days": 30000}, store, store.load(), now=B + 120_000)
    by = {c.session_id: c for c in scan.candidates}
    assert by[dead].tool == "codex" and by[dead].tier == TIER_A and by[dead].state == ST_INTERRUPTED
    assert "Codex still listed it as running" in by[dead].reasons[0]
    assert by[dead].title == "Refactor the parser" and by[dead].cwd == "/work/a"
    assert by[recent].tier == TIER_C
    all_by = {c.session_id: c for c in scan.sessions}
    assert all_by[live].state == ST_RUNNING
    assert "codex" in scan.tools and scan.tool_cmds["codex"] == "codex"


# -- Antigravity -------------------------------------------------------------------------------------
def test_agy_helpers():
    assert parse_time_ms("2026-12-02 12:32:34.9618567+00:00") == 1796214754961
    assert uri_to_path("file:///C:/Users/admin/My%20Proj", windows=True) == "C:\\Users\\admin\\My Proj"
    assert uri_to_path("file:///home/sam/src/x", windows=False) == "/home/sam/src/x"
    assert looks_temporary("C:\\Users\\admin\\AppData\\Local\\Temp\\claude\\scratchpad")
    assert not looks_temporary("/home/sam/src/x")


def test_agy_meta_and_filters(fake_home):
    a, tool_run, child = sid(), sid(), sid()
    write_agy(fake_home.home, [
        {"id": a, "title": "Draft the architecture review", "modified": iso(B - HOUR), "last_input": iso(B - HOUR),
         "uris": ["file:///tmp/scratch-1", "file:///home/sam/docs/arch"]},
        {"id": tool_run, "title": "Second opinion", "modified": iso(B - HOUR), "uris": ["file:///tmp/fr-agent-1"]},
        {"id": child, "title": "Sub task", "modified": iso(B - HOUR), "uris": ["file:///home/sam/docs/arch"],
         "parent": a, "depth": 1},
    ], history=[{"display": "Compare the event bus options", "timestamp": B - HOUR - 5000,
                 "workspace": "/home/sam/docs/arch"}])
    src = FakeSource(fake_home, epoch=B)
    agy = tools.get("agy")
    data = agy.collect(src, B)
    assert set(data.transcripts) == {a, tool_run}  # sub-agent conversations are skipped
    m = agy.read_meta(src.env, data.transcripts[a], 0)
    assert m.cwd == "/home/sam/docs/arch"  # the project, not the temp scratch dir
    assert m.ai_title == "Draft the architecture review"
    assert m.last_prompt == "Compare the event bus options"
    assert m.interactive
    assert not agy.read_meta(src.env, data.transcripts[tool_run], 0).interactive


def test_agy_live_lock_snapshot_then_restart(fake_home, store):
    a = sid()
    end = B - 60_000
    write_agy(fake_home.home, [{"id": a, "title": "Redesign onboarding", "modified": iso(end - 20 * 60_000),
                                "uris": ["file:///home/sam/app"]}])
    # while it runs, the agent sees the presence lock held and snapshots it
    snapshot_all([FakeSource(fake_home, epoch=B - 5 * HOUR, held_locks={a})], store, now=end - 30_000)
    # after the restart nothing holds the lock any more; the lock *file* is still there (it always is)
    scan = scan_source(FakeSource(fake_home, epoch=B), {"lookback_hours": 0}, store, store.load(),
                       want_all=False, now=B + 60_000)
    c = {x.session_id: x for x in scan.candidates}[a]
    assert (c.tool, c.tier, c.state, c.cwd) == ("agy", TIER_A, ST_INTERRUPTED, "/home/sam/app")


def test_all_three_tools_in_one_environment(fake_home, store):
    end = B - 60_000
    cl, cx, ag = sid(), sid(), sid()
    fake_home.registry(11, cl, "/p/claude", B - 3 * HOUR, end)
    fake_home.transcript(cl, "/p/claude", end, title="Claude work")
    write_codex_rollout(fake_home.home, cx, "/p/codex", end - 60_000, prompts=("Codex work",))
    (fake_home.home / ".codex" / "thread-writer-locks").mkdir(parents=True)
    (fake_home.home / ".codex" / "thread-writer-locks" / f"{cx}.lock").write_text("")
    write_agy(fake_home.home, [{"id": ag, "title": "Agy work", "modified": iso(end - 120_000),
                                "uris": ["file:///p/agy"]}])
    scan = scan_source(FakeSource(fake_home, epoch=B), {"lookback_hours": 12, "all_days": 30000}, store,
                       store.load(), now=B + 60_000)
    tools_found = {c.session_id: (c.tool, c.tier) for c in scan.candidates}
    assert tools_found[cl] == ("claude", TIER_A)
    assert tools_found[cx] == ("codex", TIER_A)
    assert tools_found[ag] == ("agy", TIER_C)  # no lock was ever seen held: only "recently active"
    assert set(scan.tools) == {"claude", "codex", "agy"}


def test_codex_session_id_from_file_name(fake_home):
    s = sid()
    write_codex_rollout(fake_home.home, s, "/w", B)
    tf = tools.get("codex").list_rollouts(FakeSource(fake_home, epoch=B).env)[s]
    assert isinstance(tf, TranscriptFile) and tf.path.name.endswith(f"{s}.jsonl")
