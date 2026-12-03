import json

from conftest import HOUR, sid

from clai_reopen.parsing import events as ev_mod
from clai_reopen.parsing import history as hist_mod
from clai_reopen.parsing import registry as reg_mod
from clai_reopen.parsing import transcript as tr_mod

NOW = 1_796_200_000_000


def test_registry_parse_and_bad_files(fake_home):
    s = sid()
    fake_home.registry(123, s, "/p", NOW - HOUR, status="busy", name="nice", proc_start="456")
    (fake_home.claude / "sessions" / "999.json").write_text("{not json")
    (fake_home.claude / "sessions" / "998.json").write_text(json.dumps({"pid": 998, "sessionId": "nope"}))
    (fake_home.claude / "sessions" / "123.abcdef.key").write_text("{}")
    entries = reg_mod.read_registry(fake_home.claude)
    assert len(entries) == 1
    e = entries[0]
    assert (e.pid, e.session_id, e.cwd, e.status, e.name, e.proc_start) == (123, s, "/p", "busy", "nice", "456")
    assert e.interactive


def test_registry_non_interactive():
    e = reg_mod.parse_entry({"pid": 1, "sessionId": sid(), "kind": "bg"})
    assert e is not None and not e.interactive


def test_list_transcripts_ignores_nested_and_non_uuid(fake_home):
    s = sid()
    fake_home.transcript(s, "/proj", NOW)
    nested = fake_home.claude / "projects" / "-proj" / s / "subagents"
    nested.mkdir(parents=True)
    (nested / "agent-abc.jsonl").write_text("{}\n")
    (fake_home.claude / "projects" / "-proj" / "notes.jsonl").write_text("{}\n")
    tfs = tr_mod.list_transcripts(fake_home.claude)
    assert [t.session_id for t in tfs] == [s]
    assert abs(tfs[0].mtime_ms - NOW) < 2000


def test_transcript_meta_head_and_tail(fake_home):
    s = sid()
    p = fake_home.transcript(s, "/work/app", NOW, title="Fix the parser", last_prompt="please\r\nfix", branch="dev",
                             big_blob_kb=600)
    tf = tr_mod.TranscriptFile(s, p, NOW, p.stat().st_size)
    m = tr_mod.read_meta(tf)
    assert m.cwd == "/work/app"
    assert m.entrypoint == "cli"
    assert m.ai_title == "Fix the parser"
    assert m.last_prompt == "please\r\nfix"
    assert m.git_branch == "dev"
    assert m.has_user_message and m.interactive
    assert tr_mod.best_title(m) == "Fix the parser"


def test_transcript_meta_tolerates_spaced_json(fake_home):
    s = sid()
    p = fake_home.transcript(s, "/w", NOW, title="Spaced", branch="feat/x", compact=False)
    m = tr_mod.read_meta(tr_mod.TranscriptFile(s, p, NOW, p.stat().st_size))
    assert (m.ai_title, m.git_branch, m.cwd) == ("Spaced", "feat/x", "/w")


def test_transcript_tail_limit(fake_home):
    """Metadata 600 KB from the end: found with a 1 MB tail, not with a 256 KB one (head still gives cwd)."""
    s = sid()
    p = fake_home.transcript(s, "/w", NOW, title="T", big_blob_kb=600)
    size = p.stat().st_size
    m = tr_mod.read_meta(tr_mod.TranscriptFile(s, p, NOW, size), tail_limit=1024 * 1024)
    assert (m.ai_title, m.last_prompt) == ("T", "hello")
    m = tr_mod.read_meta(tr_mod.TranscriptFile(s, p, NOW, size), tail_limit=256 * 1024)
    assert (m.ai_title, m.last_prompt, m.cwd) == ("", "", "/w")


def test_transcript_sdk_and_bg_are_not_interactive(fake_home):
    a, b = sid(), sid()
    pa = fake_home.transcript(a, "/w", NOW, entrypoint="sdk-cli")
    pb = fake_home.transcript(b, "/w", NOW, session_kind="bg")
    ma = tr_mod.read_meta(tr_mod.TranscriptFile(a, pa, NOW, pa.stat().st_size))
    mb = tr_mod.read_meta(tr_mod.TranscriptFile(b, pb, NOW, pb.stat().st_size))
    assert not ma.interactive
    assert not mb.interactive


def test_best_title_fallbacks():
    m = tr_mod.TranscriptMeta(session_id=sid(), last_prompt="  do   the\nthing  ")
    assert tr_mod.best_title(m) == "do the thing"
    assert tr_mod.best_title(m, "my-name", "auto") == "my-name"
    assert tr_mod.best_title(m, "derived-name", "derived") == "do the thing"
    assert tr_mod.best_title(None) == "(untitled)"
    assert len(tr_mod.clean_text("x" * 500)) == 120


def test_events_order_and_filter(fake_home):
    s = sid()
    fake_home.event(s, "SessionEnd", 2000, reason="other")
    fake_home.event(s, "SessionStart", 1000)
    (fake_home.home / ".clai-reopen" / "events" / "3000-1.json").write_text('{"session_id":"bad"}')
    evs = ev_mod.read_events(fake_home.home)
    assert [e.event for e in evs] == ["SessionStart", "SessionEnd"]
    last = ev_mod.last_event_per_session(evs)
    assert last[s].reason == "other"


def test_events_same_second_start_before_end(fake_home):
    s = sid()
    d = fake_home.home / ".clai-reopen" / "events"
    d.mkdir(parents=True)
    (d / "1700000000-2.json").write_text(json.dumps({"session_id": s, "hook_event_name": "SessionEnd", "reason": "other"}))
    (d / "1700000000-1.json").write_text(json.dumps({"session_id": s, "hook_event_name": "SessionStart"}))
    evs = ev_mod.read_events(fake_home.home)
    assert evs[0].at_ms == 1_700_000_000_000
    assert ev_mod.last_event_per_session(evs)[s].event == "SessionEnd"


def test_events_utf8_bom(fake_home):
    s = sid()
    d = fake_home.home / ".clai-reopen" / "events"
    d.mkdir(parents=True)
    (d / "1700000000000-1.json").write_bytes(
        b"\xef\xbb\xbf" + json.dumps({"session_id": s, "hook_event_name": "SessionStart", "cwd": "C:\\Рабочий"},
                                     ensure_ascii=False).encode())
    evs = ev_mod.read_events(fake_home.home)
    assert evs[0].cwd == "C:\\Рабочий"


def test_history(fake_home):
    s = sid()
    lines = [
        {"display": "first", "timestamp": 1, "project": "/a", "sessionId": s},
        {"display": "second", "timestamp": 2, "project": "/a", "sessionId": s},
        {"display": "x", "timestamp": 3, "project": "/b"},
    ]
    (fake_home.claude / "history.jsonl").write_text("\n".join(json.dumps(x) for x in lines))
    h = hist_mod.read_history(fake_home.claude)
    assert h[s].last_prompt == "second" and h[s].project == "/a"
