"""Session backups: back up, list and restore every CLI's sessions, incremental runs, versions, live copies,
sign-in files, damaged archives, path mapping and password protection."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest
from conftest import FakeClaudeHome, FakeSource, sid, write_codex_rollout

from clai_reopen.backup import archive, crypto, engine, layout, restore
from clai_reopen.backup.sessions import jsonl_cut, map_path, rewrite_cwd
from clai_reopen.model import Env

NOW = int(time.time() * 1000)


def make_agy(home: Path, cid: str, cwd: str, title: str = "Agy work", child: str | None = None) -> Path:
    """A real agy layout: the summaries database (agy's columns), a conversation database with steps,
    its brain folder, and optionally a sub-agent conversation."""
    base = home / ".gemini" / "antigravity-cli"
    (base / "conversations").mkdir(parents=True, exist_ok=True)
    db = base / "conversation_summaries.db"
    con = sqlite3.connect(db)
    con.execute("create table if not exists conversation_summaries (conversation_id text primary key, "
                "title text not null default '', preview text not null default '', step_count integer not null "
                "default 0, last_modified_time datetime not null, workspace_uris text not null, status text not "
                "null default '', parent_conversation_id text, nesting_depth integer, last_user_input_time datetime)")
    con.execute("create table if not exists conversation_parents (conversation_id text primary key, parent_id text "
                "not null) without rowid")
    uri = "file:///" + cwd.replace("\\", "/") if cwd[1:2] == ":" else "file://" + cwd
    for c, parent, depth in ((cid, None, 0), *(((child, cid, 1),) if child else ())):
        con.execute("insert or replace into conversation_summaries values (?,?,?,?,?,?,?,?,?,?)",
                    (c, title, "preview", 4, "2026-12-15 10:00:00.123+00:00", json.dumps([uri]),
                     "CASCADE_RUN_STATUS_IDLE", parent, depth, "2026-12-15 10:00:00+00:00"))
        if parent:
            con.execute("insert or replace into conversation_parents values (?, ?)", (c, parent))
        cdb = sqlite3.connect(base / "conversations" / f"{c}.db")
        cdb.execute("create table steps (idx integer primary key, data blob)")
        cdb.executemany("insert into steps (data) values (?)", [(os.urandom(64),) for _ in range(20)])
        cdb.commit()
        cdb.close()
        brain = base / "brain" / c / ".system_generated" / "logs"
        brain.mkdir(parents=True, exist_ok=True)
        (brain / "transcript_full.jsonl").write_text('{"role":"user","text":"secret KIWI-5"}\n', encoding="utf-8")
    con.commit()
    con.close()
    # sign-in files that must never be backed up
    (base / "antigravity-oauth-token").write_text("TOKEN", encoding="utf-8")
    return base


@pytest.fixture(autouse=True)
def _not_temporary(monkeypatch):
    """pytest's folders are under the system temp folder, which agy's scan takes for tool scratch space."""
    monkeypatch.setattr("clai_reopen.tools.agy.looks_temporary", lambda path: False)


class Fx:
    """One PC: a home with Claude, Codex and agy sessions, and its Source."""

    def __init__(self, root: Path, env_id: str = "linux:pc1"):
        self.fake = FakeClaudeHome(root)
        self.home = root
        self.src = FakeSource(self.fake, epoch=NOW - 3600_000, env_id=env_id,
                              kind="windows" if sys.platform == "win32" else "linux")
        (self.fake.claude / ".credentials.json").write_text('{"token":"SECRET"}', encoding="utf-8")
        (root / ".codex").mkdir(exist_ok=True)
        (root / ".codex" / "auth.json").write_text('{"token":"SECRET"}', encoding="utf-8")

    @property
    def env(self) -> Env:
        return self.src.env

    def claude(self, cwd: str, title: str = "Fix login", mtime: int = NOW - 60_000) -> str:
        s = sid()
        p = self.fake.transcript(s, cwd, mtime, title=title, last_prompt="remember PLUM-7")
        side = p.with_suffix("") / "subagents"
        side.mkdir(parents=True)
        (side / "agent-1.jsonl").write_text(json.dumps({"type": "user", "cwd": cwd}) + "\n", encoding="utf-8")
        fh = self.fake.claude / "file-history" / s
        fh.mkdir(parents=True)
        (fh / "abc@v1").write_text("old file", encoding="utf-8")
        hist = self.fake.claude / "history.jsonl"
        with open(hist, "a", encoding="utf-8") as f:
            f.write(json.dumps({"display": "remember PLUM-7", "timestamp": mtime, "project": cwd, "sessionId": s}) + "\n")
        return s

    def codex(self, cwd: str, mtime: int = NOW - 120_000) -> str:
        s = sid()
        write_codex_rollout(self.home, s, cwd, mtime, prompts=("remember FIG-3",))
        with open(self.home / ".codex" / "history.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"session_id": s, "ts": mtime // 1000, "text": "remember FIG-3"}) + "\n")
        with open(self.home / ".codex" / "session_index.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"id": s, "thread_name": "Fig", "updated_at": "2026-12-15T10:00:00Z"}) + "\n")
        return s

    def agy(self, cwd: str, child: bool = False) -> str:
        s = sid()
        make_agy(self.home, s, cwd, child=sid() if child else None)
        return s


def cfg_for(folder: Path, **kw) -> dict:
    from clai_reopen import config

    cfg = config.load()
    cfg["backup"].update({"folder": str(folder), **kw})
    return cfg


@pytest.fixture
def pc1(tmp_path):
    return Fx(tmp_path / "pc1")


@pytest.fixture
def folder(tmp_path):
    f = tmp_path / "cloud"
    f.mkdir()
    return f


def run(fx: Fx, folder: Path, password: str | None = None, **kw):
    return engine.run_backup(cfg_for(folder, **kw), password, sources=[fx.src])


def entries(folder: Path, passwords=None) -> list[dict]:
    return [e for m in engine.list_backups(folder, passwords) for e in m.entries]


# -- backing up -----------------------------------------------------------------------------------------------
def test_backup_all_three_clis_and_list(pc1, folder):
    cwd = str(pc1.home / "proj")
    c, x, a = pc1.claude(cwd), pc1.codex(cwd), pc1.agy(cwd, child=True)
    res = run(pc1, folder)
    assert (res.backed_up, res.failed) == (3, [])
    got = {e["session_id"]: e for e in entries(folder)}
    assert set(got) == {c, x, a}
    assert got[c]["title"] == "Fix login" and got[c]["cwd"] == cwd and got[c]["tool"] == "claude"
    assert got[c]["last_prompt"] == "remember PLUM-7"  # the catalog is searchable by prompt
    assert got[a]["title"] == "Agy work"
    root = layout.root(folder)
    assert (root / "README.txt").is_file()
    # every archive holds the session's files, never a sign-in file
    for e in got.values():
        stored = layout.machine_dir(folder, e["machine_id"]) / e["versions"][0]["file"]
        with zipfile.ZipFile(stored) as z:
            names = z.namelist()
        assert "session.json" in names
        assert not any(n.endswith((".credentials.json", "auth.json", "antigravity-oauth-token")) for n in names)
    with zipfile.ZipFile(layout.machine_dir(folder, got[c]["machine_id"]) / got[c]["versions"][0]["file"]) as z:
        names = set(z.namelist())
        assert any(n.endswith(f"{c}/subagents/agent-1.jsonl") for n in names)
        assert f"native/file-history/{c}/abc@v1" in names and "extras/history.jsonl" in names
    with zipfile.ZipFile(layout.machine_dir(folder, got[a]["machine_id"]) / got[a]["versions"][0]["file"]) as z:
        m = json.loads(z.read("session.json"))
        assert sum(1 for f in m["files"] if f["kind"] == "sqlite") == 2  # the conversation and its sub-agent


def test_second_run_writes_nothing_and_a_used_session_gets_one_new_version(pc1, folder):
    cwd = str(pc1.home / "proj")
    c = pc1.claude(cwd)
    pc1.codex(cwd)
    assert run(pc1, folder).backed_up == 2
    again = run(pc1, folder)
    assert (again.backed_up, again.unchanged) == (0, 2)
    p = next((pc1.fake.claude / "projects").glob(f"*/{c}.jsonl"))
    with open(p, "a", encoding="utf-8") as f:
        f.write('{"type":"user","message":{"role":"user","content":"more"}}\n')
    os.utime(p, (time.time() + 5, time.time() + 5))
    third = run(pc1, folder)
    assert (third.backed_up, third.unchanged) == (1, 1)
    e = next(e for e in entries(folder) if e["session_id"] == c)
    assert len(e["versions"]) == 2


def test_old_versions_are_pruned(pc1, folder):
    c = pc1.claude(str(pc1.home / "proj"))
    p = next((pc1.fake.claude / "projects").glob(f"*/{c}.jsonl"))
    for i in range(4):
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "x", "n": i}) + "\n")
        os.utime(p, (time.time() + i * 10, time.time() + i * 10))
        assert run(pc1, folder, keep_older=1).backed_up == 1
        time.sleep(1.05)  # archive names carry the second
    e = next(e for e in entries(folder) if e["session_id"] == c)
    assert len(e["versions"]) == 2
    sdir = layout.machine_dir(folder, e["machine_id"]) / layout.session_dir(e["env_id"], "claude", c)
    assert sorted(x.name for x in sdir.iterdir()) == sorted(v["file"].rsplit("/", 1)[1] for v in e["versions"])


def test_non_interactive_and_empty_sessions_are_skipped(pc1, folder):
    pc1.fake.transcript(sid(), "/p", NOW, entrypoint="sdk-cli")
    pc1.fake.transcript(sid(), "/p", NOW, user_message=False)
    res = run(pc1, folder)
    assert (res.backed_up, res.skipped) == (0, 2)
    assert run(pc1, folder).skipped == 2  # remembered: not read again


def test_dry_run_counts_and_writes_nothing(pc1, folder):
    pc1.claude(str(pc1.home / "proj"))
    res = engine.run_backup(cfg_for(folder), sources=[pc1.src], dry_run=True)
    assert res.backed_up == 1 and res.bytes_source > 0
    assert not layout.root(folder).exists()


def test_missing_folder_is_a_clear_error(pc1, tmp_path):
    with pytest.raises(engine.BackupError, match="can't be reached"):
        run(pc1, tmp_path / "gone")
    with pytest.raises(engine.BackupError, match="no backup folder"):
        engine.run_backup({"backup": {"folder": ""}}, sources=[pc1.src])


def test_jsonl_backup_ends_on_a_whole_line(tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_bytes(b'{"a":1}\n{"b":2}\n{"c":')
    assert jsonl_cut(p) == len(b'{"a":1}\n{"b":2}\n')
    p.write_bytes(b'{"half"')
    assert jsonl_cut(p) == 0


def test_a_transcript_written_during_the_backup_is_cut_at_a_line(pc1, folder):
    c = pc1.claude(str(pc1.home / "proj"))
    p = next((pc1.fake.claude / "projects").glob(f"*/{c}.jsonl"))
    stop = threading.Event()

    def writer():
        with open(p, "ab", buffering=0) as f:
            while not stop.is_set():
                f.write(b'{"type":"progress","data":"' + b"z" * 3000 + b'"}\n')

    t = threading.Thread(target=writer)
    t.start()
    try:
        run(pc1, folder)
    finally:
        stop.set()
        t.join()
    e = next(e for e in entries(folder) if e["session_id"] == c)
    with zipfile.ZipFile(layout.machine_dir(folder, e["machine_id"]) / e["versions"][0]["file"]) as z:
        data = z.read(f"native/{e['versions'][0]['main']['path']}")
    assert data.endswith(b"\n")
    for line in data.splitlines():
        json.loads(line)


def test_agy_database_copied_while_written_is_consistent(pc1, folder):
    a = pc1.agy(str(pc1.home / "proj"))
    db = pc1.home / ".gemini" / "antigravity-cli" / "conversations" / f"{a}.db"
    con = sqlite3.connect(db)
    con.execute("pragma journal_mode=wal")
    con.executemany("insert into steps (data) values (?)", [(os.urandom(500),) for _ in range(200)])
    con.commit()  # in the WAL, not yet in the main file: the backup API must include it
    try:
        run(pc1, folder)
    finally:
        con.close()
    e = next(e for e in entries(folder) if e["session_id"] == a)
    out = archive.work_dir()
    zpath = layout.machine_dir(folder, e["machine_id"]) / e["versions"][0]["file"]
    manifest, staged, _ex = archive.unpack(zpath, out)
    copy = staged[f"conversations/{a}.db"]
    c2 = sqlite3.connect(copy)
    assert c2.execute("pragma integrity_check").fetchone()[0] == "ok"
    assert c2.execute("select count(*) from steps").fetchone()[0] == 220
    c2.close()


# -- restoring ------------------------------------------------------------------------------------------------
def tree(base: Path) -> dict[str, bytes]:
    return {p.relative_to(base).as_posix(): p.read_bytes() for p in base.rglob("*")
            if p.is_file() and ".clai-reopen-restore" not in p.parts}


def test_round_trip_into_an_empty_pc_with_the_same_paths(pc1, folder, tmp_path):
    cwd = str(pc1.home / "proj")
    (pc1.home / "proj").mkdir()
    c, x = pc1.claude(cwd), pc1.codex(cwd)
    run(pc1, folder)
    before_claude = {k: v for k, v in tree(pc1.fake.claude).items() if c in k}
    before_codex = {k: v for k, v in tree(pc1.home / ".codex").items() if x in k}
    # the "new PC": the same home path, nothing in it
    import shutil

    shutil.rmtree(pc1.fake.claude / "projects")
    shutil.rmtree(pc1.fake.claude / "file-history")
    (pc1.fake.claude / "projects").mkdir()
    shutil.rmtree(pc1.home / ".codex" / "sessions")
    (pc1.fake.claude / "history.jsonl").unlink()
    plan = restore.plan(entries(folder), [pc1.src])
    assert {p.state for p in plan} == {restore.NEW}
    results = restore.apply(plan, folder)
    assert all(r.ok for r in results), [r.message for r in results]
    assert {k: v for k, v in tree(pc1.fake.claude).items() if c in k and "history" not in k} == \
        {k: v for k, v in before_claude.items() if "history" not in k}
    assert {k: v for k, v in tree(pc1.home / ".codex").items() if x in k} == before_codex
    assert c in (pc1.fake.claude / "history.jsonl").read_text(encoding="utf-8")
    # and the app finds them again
    from clai_reopen.detect.scan import scan_source
    from clai_reopen.detect.store import Store

    scan = scan_source(pc1.src, cfg_for(folder), Store(tmp_path / "st"), {}, want_all=True)
    assert {c, x} <= {s.session_id for s in scan.sessions}
    # restoring again: already there
    again = restore.plan(entries(folder), [pc1.src])
    assert {p.state for p in again} == {restore.SAME}


def test_restore_to_another_pc_maps_the_home_folder(pc1, folder, tmp_path):
    cwd = str(pc1.home / "work" / "app")
    c, x = pc1.claude(cwd), pc1.codex(cwd)
    a = pc1.agy(cwd)
    run(pc1, folder)
    pc2 = Fx(tmp_path / "pc2", env_id="linux:pc2")
    (pc2.home / "work" / "app").mkdir(parents=True)
    plan = restore.plan(entries(folder), [pc2.src])
    new_cwd = str(pc2.home / "work" / "app")
    assert {p.cwd for p in plan} == {new_cwd}
    results = restore.apply(plan, folder)
    assert all(r.ok for r in results), [r.message for r in results]
    # Claude: in the project folder of the new path, cwd fields rewritten
    t = next((pc2.fake.claude / "projects").glob(f"*/{c}.jsonl"))
    assert t.parent.name == re.sub(r"[^A-Za-z0-9]", "-", new_cwd)
    assert json.dumps(new_cwd)[1:-1] in t.read_text(encoding="utf-8")
    assert json.dumps(cwd)[1:-1] not in t.read_text(encoding="utf-8")
    # Codex: same dated path, cwd rewritten
    r = next((pc2.home / ".codex" / "sessions").rglob(f"*{x}.jsonl"))
    assert json.loads(r.read_text(encoding="utf-8").splitlines()[0])["payload"]["cwd"] == new_cwd
    # agy: database copied, summary row added with the mapped workspace
    base = pc2.home / ".gemini" / "antigravity-cli"
    assert (base / "conversations" / f"{a}.db").is_file()
    con = sqlite3.connect(base / "conversation_summaries.db")
    uris = json.loads(con.execute("select workspace_uris from conversation_summaries where conversation_id=?",
                                  (a,)).fetchone()[0])
    con.close()
    assert uris and new_cwd.replace("\\", "/").lstrip("/") in uris[0]
    # the app lists all three with the new folder
    from clai_reopen.detect.scan import scan_source
    from clai_reopen.detect.store import Store

    scan = scan_source(pc2.src, cfg_for(folder), Store(tmp_path / "st2"), {}, want_all=True)
    found = {s.session_id: s for s in scan.sessions}
    assert {c, x, a} <= set(found)
    assert found[c].cwd == new_cwd and found[x].cwd == new_cwd and found[a].cwd == new_cwd


def test_newer_here_is_kept_unless_forced_and_running_is_refused(pc1, folder):
    cwd = str(pc1.home / "proj")
    (pc1.home / "proj").mkdir()
    c = pc1.claude(cwd)
    run(pc1, folder)
    p = next((pc1.fake.claude / "projects").glob(f"*/{c}.jsonl"))
    with open(p, "ab") as f:
        f.write(b'{"type":"x"}\n')
    plan = restore.plan(entries(folder), [pc1.src])
    assert plan[0].state == restore.NEWER_HERE
    r = restore.apply(plan, folder)[0]
    assert not r.ok and "newer" in r.message
    r = restore.apply(plan, folder, force=True)[0]
    assert r.ok
    # the replaced copy is kept aside
    aside = list((pc1.fake.claude / restore.SAFETY_DIR).rglob(f"{c}.jsonl"))
    assert aside and aside[0].read_bytes().endswith(b'{"type":"x"}\n')
    # open in Claude right now: never written to
    pc1.fake.registry(4242, c, cwd, NOW - 1000)
    pc1.src.alive_pids = {4242}
    plan = restore.plan(entries(folder), [pc1.src])
    assert plan[0].state == restore.RUNNING
    assert not restore.apply(plan, folder, force=True)[0].ok


def test_restore_as_a_copy_gets_a_new_id(pc1, folder):
    cwd = str(pc1.home / "proj")
    (pc1.home / "proj").mkdir()
    c, x = pc1.claude(cwd), pc1.codex(cwd)
    run(pc1, folder)
    results = restore.apply(restore.plan(entries(folder), [pc1.src]), folder, as_copy=True)
    by_tool = {r.planned.tool: r for r in results}
    assert all(r.ok for r in results)
    nc, nx = by_tool["claude"].session_id, by_tool["codex"].session_id
    assert nc != c and nx != x
    t = next((pc1.fake.claude / "projects").glob(f"*/{nc}.jsonl"))
    assert c not in t.read_text(encoding="utf-8") and nc in t.read_text(encoding="utf-8")
    assert next((pc1.fake.claude / "projects").glob(f"*/{c}.jsonl"))  # the original is untouched
    assert nx[14] == "7"  # Codex ids are UUIDv7
    assert list((pc1.home / ".codex" / "sessions").rglob(f"*{nx}.jsonl"))


def test_claude_duplicate_id_in_another_project_folder_is_moved_aside(pc1, folder, tmp_path):
    cwd = str(pc1.home / "work" / "app")
    c = pc1.claude(cwd)
    run(pc1, folder)
    pc2 = Fx(tmp_path / "pc2", env_id="linux:pc2")
    (pc2.home / "work" / "app").mkdir(parents=True)
    stray = pc2.fake.claude / "projects" / "-somewhere-else"
    stray.mkdir(parents=True)
    (stray / f"{c}.jsonl").write_text('{"type":"old"}\n', encoding="utf-8")
    results = restore.apply(restore.plan(entries(folder), [pc2.src]), folder, force=True)
    assert results[0].ok
    assert not (stray / f"{c}.jsonl").exists()
    assert len(list((pc2.fake.claude / "projects").glob(f"*/{c}.jsonl"))) == 1


def test_a_tampered_or_unsafe_archive_is_refused(pc1, folder, tmp_path):
    c = pc1.claude(str(pc1.home / "proj"))
    run(pc1, folder)
    e = next(e for e in entries(folder) if e["session_id"] == c)
    stored = layout.machine_dir(folder, e["machine_id"]) / e["versions"][0]["file"]
    data = bytearray(stored.read_bytes())
    data[len(data) // 2] ^= 0xFF
    stored.write_bytes(bytes(data))
    next((pc1.fake.claude / "projects").glob(f"*/{c}.jsonl")).unlink()
    r = restore.apply(restore.plan([e], [pc1.src]), folder, force=True)[0]
    assert not r.ok and "SHA-256" in r.message
    # zip slip
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as z:
        z.writestr("session.json", json.dumps({"files": [{"path": "../../x", "sha256": ""}]}))
        z.writestr("native/../../x", "boom")
    with pytest.raises(archive.ArchiveError, match="unsafe"):
        archive.unpack(evil, tmp_path / "out")


def test_conflict_copies_and_partial_files_are_ignored(pc1, folder):
    pc1.claude(str(pc1.home / "proj"))
    run(pc1, folder)
    mroot = layout.machines_dir(folder)
    (mroot / "pc (1)").mkdir()
    (mroot / "pc (1)" / "index.json").write_text("{}")
    assert len(engine.list_backups(folder)) == 1
    assert layout.is_conflict_copy("index (1).json") and layout.is_conflict_copy("x.zip.partial")
    assert not layout.is_conflict_copy("mike-pc-3f9a1c")


def test_two_pcs_share_a_folder(pc1, folder, tmp_path, monkeypatch):
    pc1.claude(str(pc1.home / "a"))
    run(pc1, folder)
    # the second PC has its own state folder, so its own machine id
    monkeypatch.setenv("CLAI_REOPEN_STATE_DIR", str(tmp_path / "state2"))
    pc2 = Fx(tmp_path / "pc2", env_id="linux:pc2")
    pc2.claude(str(pc2.home / "b"))
    run(pc2, folder)
    machines = engine.list_backups(folder)
    assert len(machines) == 2 and sum(m.this_pc for m in machines) == 1
    assert sum(len(m.entries) for m in machines) == 2


# -- paths ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("path, maps, want", [
    ("C:\\Users\\mike\\app", [("C:\\Users\\mike", "/home/alice")], "/home/alice/app"),
    ("c:\\users\\MIKE\\app\\x", [("C:\\Users\\mike", "/home/alice")], "/home/alice/app/x"),
    ("/home/alice/app", [("/home/alice", "C:\\Users\\bob")], "C:\\Users\\bob\\app"),
    ("/home/alice", [("/home/alice", "/Users/alice")], "/Users/alice"),
    ("/home/alicia/app", [("/home/alice", "/x")], "/home/alicia/app"),
    ("/Home/alice/app", [("/home/alice", "/x")], "/Home/alice/app"),  # POSIX paths are case-sensitive
])
def test_map_path(path, maps, want):
    assert map_path(path, maps) == want


def test_rewrite_cwd_changes_only_cwd_values():
    data = b'{"cwd":"C:\\\\Users\\\\mike\\\\app","x":"C:\\\\Users\\\\mike\\\\app"}\n{"type":"y"}\n'
    out = rewrite_cwd(data, lambda p: map_path(p, [("C:\\Users\\mike", "/home/a")]))
    assert out == b'{"cwd":"/home/a/app","x":"C:\\\\Users\\\\mike\\\\app"}\n{"type":"y"}\n'


# -- passwords ------------------------------------------------------------------------------------------------
needs_crypto = pytest.mark.skipif(not crypto.available(), reason="the cryptography package isn't installed")


@needs_crypto
def test_crypto_round_trip_and_damage():
    info, master = crypto.new_key("pw")
    for size in (0, 1, (1 << 20) - 1, 1 << 20, (1 << 20) + 5, 3 * (1 << 20)):
        data = os.urandom(size)
        enc = crypto.encrypt_bytes(data, master, info)
        assert crypto.decrypt_bytes(enc, master) == data
    enc = crypto.encrypt_bytes(os.urandom(3 * (1 << 20)), master, info)
    chunk = (1 << 20) + 16
    h = crypto.HEADER_SIZE
    with pytest.raises(crypto.CryptoError):  # cut after a whole chunk
        crypto.decrypt_bytes(enc[:h + chunk], master)
    swapped = enc[:h] + enc[h + chunk:h + 2 * chunk] + enc[h:h + chunk] + enc[h + 2 * chunk:]
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt_bytes(swapped, master)
    with pytest.raises(crypto.WrongPassword):
        crypto.unlock(info, "nope")
    assert crypto.unlock(info, "pw") == master


@needs_crypto
def test_password_protected_backup_and_restore(pc1, folder, tmp_path):
    cwd = str(pc1.home / "proj")
    (pc1.home / "proj").mkdir()
    c = pc1.claude(cwd)
    with pytest.raises(engine.NeedPassword):
        run(pc1, folder, encrypt=True, remember=False)
    assert run(pc1, folder, "correct horse", encrypt=True, remember=False).backed_up == 1
    mdir = layout.list_machine_dirs(folder)[0]
    assert (mdir / "index.json.enc").exists() and not (mdir / "index.json").exists()
    stored = next(mdir.rglob("*.zip.enc"))
    assert b"PLUM-7" not in stored.read_bytes() and b"Fix login" not in (mdir / "index.json.enc").read_bytes()
    # without the password the index can't be read
    machines = engine.list_backups(folder)
    assert machines[0].locked and machines[0].entries == []
    with pytest.raises(engine.NeedPassword):
        run(pc1, folder, encrypt=True, remember=False)
    machines = engine.list_backups(folder, {mdir.name: "correct horse"})
    es = machines[0].entries
    assert [e["session_id"] for e in es] == [c]
    for p in (pc1.fake.claude / "projects").glob(f"*/{c}.jsonl"):
        p.unlink()
    bad = restore.apply(restore.plan(es, [pc1.src]), folder, passwords={mdir.name: "wrong"})
    assert not bad[0].ok and "password" in bad[0].message
    ok = restore.apply(restore.plan(es, [pc1.src]), folder, passwords={mdir.name: "correct horse"})
    assert ok[0].ok, ok[0].message
    assert "PLUM-7" in next((pc1.fake.claude / "projects").glob(f"*/{c}.jsonl")).read_text(encoding="utf-8")


@needs_crypto
def test_a_remembered_key_lets_backups_run_without_the_password(pc1, folder):
    pc1.claude(str(pc1.home / "proj"))
    assert run(pc1, folder, "pw", encrypt=True, remember=True).backed_up == 1
    pc1.claude(str(pc1.home / "proj2"))
    assert run(pc1, folder, None, encrypt=True, remember=True).backed_up == 1  # from the remembered key
    assert engine.list_backups(folder)[0].locked is False


# -- changing the password, or turning it off --------------------------------------------------------------
def _archives(folder: Path) -> list[Path]:
    return [p for p in layout.root(folder).rglob("*.zip*") if not p.name.endswith(".partial")]


@needs_crypto
def test_a_new_password_rewrites_everything_also_sessions_gone_from_this_pc(pc1, folder):
    from clai_reopen.backup import keys

    cwd = str(pc1.home / "proj")
    keep, gone = pc1.claude(cwd), pc1.claude(cwd, title="Old work", mtime=NOW - 3_600_000)
    assert run(pc1, folder, "pw-one-111", encrypt=True, remember=True).backed_up == 2
    # Claude Code deleted the older session: the backup is its only copy now
    for p in pc1.fake.claude.glob(f"projects/*/{gone}.jsonl"):
        p.unlink()
    new_id = engine.set_password(folder, "pw-two-222", remember=True)  # the old key is remembered: no asking
    run(pc1, folder, None, encrypt=True, remember=True)
    mdir = layout.machine_dir(folder, engine.machine_id())
    machine = engine.read_machine(mdir)
    assert engine.OLD_KEYS not in machine  # everything is under the new password
    index = engine.read_index(mdir, keys.load(new_id))
    assert {e["session_id"] for e in index["sessions"].values()} == {keep, gone}
    versions = [v for e in index["sessions"].values() for v in e["versions"]]
    assert {v["key_id"] for v in versions} == {new_id}
    assert sorted(p.name for p in _archives(folder)) == sorted(Path(v["file"]).name for v in versions)
    # only the new password opens them now
    keys.forget(new_id)
    assert engine.list_backups(folder, {engine.machine_id(): "pw-one-111"})[0].locked
    (m,) = engine.list_backups(folder, {engine.machine_id(): "pw-two-222"})
    entry = next(e for e in m.entries if e["session_id"] == gone)
    plan = restore.plan([entry], [pc1.src])
    (r,) = restore.apply(plan, folder, passwords={engine.machine_id(): "pw-two-222"})
    assert r.ok, r.message


@needs_crypto
def test_turning_the_password_off_rewrites_without_it(pc1, folder):
    cwd = str(pc1.home / "proj")
    pc1.claude(cwd)
    gone = pc1.claude(cwd, title="Old work", mtime=NOW - 3_600_000)
    run(pc1, folder, "pw-one-111", encrypt=True, remember=False)
    for p in pc1.fake.claude.glob(f"projects/*/{gone}.jsonl"):
        p.unlink()
    with pytest.raises(engine.NeedPassword):  # not remembered: it needs the password
        engine.remove_password(folder)
    with pytest.raises(crypto.WrongPassword):
        engine.remove_password(folder, "wrong")
    engine.remove_password(folder, "pw-one-111")
    run(pc1, folder, None, encrypt=False)
    mdir = layout.machine_dir(folder, engine.machine_id())
    assert (mdir / "index.json").is_file() and not (mdir / "index.json.enc").exists()
    assert all(p.name.endswith(".zip") for p in _archives(folder)) and len(_archives(folder)) == 2
    assert {e["session_id"] for e in entries(folder)} >= {gone}
    assert engine.OLD_KEYS not in engine.read_machine(mdir)


@needs_crypto
def test_changing_the_password_needs_the_current_one(pc1, folder):
    pc1.claude(str(pc1.home / "proj"))
    run(pc1, folder, "pw-one-111", encrypt=True, remember=False)
    with pytest.raises(engine.NeedPassword):
        engine.set_password(folder, "pw-two-222", remember=False)
    with pytest.raises(crypto.WrongPassword):
        engine.set_password(folder, "pw-two-222", remember=False, current="nope")
    engine.set_password(folder, "pw-two-222", remember=False, current="pw-one-111")
    assert run(pc1, folder, "pw-two-222", encrypt=True, remember=False).failed == []
    assert engine.list_backups(folder, {engine.machine_id(): "pw-two-222"})[0].entries


@needs_crypto
def test_an_index_no_key_opens_is_kept_aside_not_overwritten(pc1, folder):
    from clai_reopen.backup import keys

    pc1.claude(str(pc1.home / "proj"))
    run(pc1, folder, "pw-one-111", encrypt=True, remember=False)
    engine.remove_password(folder, "pw-one-111")
    mdir = layout.machine_dir(folder, engine.machine_id())
    for info in engine.old_key_infos(engine.read_machine(mdir)):
        keys.forget(info.key_id)  # the old key is lost
    before = _archives(folder)
    run(pc1, folder, None, encrypt=False)
    assert list(mdir.glob("index-unreadable-*.json.enc"))
    assert all(p.exists() for p in before)  # its archives are still there


def test_tests_keep_backup_keys_in_their_own_state_folder():
    from clai_reopen import paths
    from clai_reopen.backup import keys

    assert keys.remember("k1", b"\x01" * 32) == "file"
    assert keys.load("k1") == b"\x01" * 32
    assert (paths.state_dir() / "backup-keys.json").is_file()
    keys.forget("k1")
    assert keys.load("k1") is None


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI is Windows only")
def test_windows_keeps_the_key_with_dpapi(monkeypatch):
    from clai_reopen.backup import keys

    monkeypatch.delenv("CLAI_REOPEN_KEY_STORE")
    assert keys.remember("k2", b"\x02" * 32) == "dpapi"
    assert keys.load("k2") == b"\x02" * 32
    import base64

    rec = keys._read_file()["k2"]
    assert "plain" not in rec and base64.b64decode(rec["dpapi"]) != b"\x02" * 32  # stored protected
    keys.forget("k2")


@needs_crypto
def test_a_cryptography_that_doesnt_load_says_so_not_install_it(monkeypatch):
    from clai_reopen.backup import crypto

    monkeypatch.setitem(sys.modules, "cryptography.hazmat.primitives.ciphers.aead", None)  # import fails
    with pytest.raises(crypto.CryptoError, match="didn't load"):
        crypto._aesgcm(b"\0" * 32)


def test_a_backup_says_how_many_bytes_it_has_read_and_saved(pc1, folder):
    """A Claude Code session can hold gigabytes: the window shows how far its copy is, not a count stuck at 0."""
    s = pc1.claude("/p/a")
    side = pc1.home / ".claude" / "file-history" / s
    side.mkdir(parents=True, exist_ok=True)  # the fake home made it with a snapshot
    (side / "big.bin").write_bytes(os.urandom(3 << 20))  # three 1 MiB blocks: three reports at least
    calls: list[tuple[str, int, int]] = []
    res = engine.run_backup(cfg_for(folder), sources=[pc1.src], on_bytes=lambda *a: calls.append(a))
    assert res.backed_up == 1
    read = [c for c in calls if c[0] == "read"]
    save = [c for c in calls if c[0] == "save"]
    assert len(read) >= 3 and save
    assert calls.index(save[0]) > calls.index(read[-1])  # read first, then saved
    for part in (read, save):
        done = [c[1] for c in part]
        assert done == sorted(done) and all(c[1] <= c[2] for c in part)
    assert read[-1][1] >= 3 << 20
    (e,) = entries(folder)
    v = e["versions"][0]
    assert save[-1][1] == save[-1][2] == v["size"]
    stored = layout.machine_dir(folder, e["machine_id"]) / v["file"]
    assert archive.file_sha256(stored) == v["sha256"]  # hashed while written, not read back from the cloud


def test_backing_up_picked_sessions_takes_just_those_a_scripted_one_too(pc1, folder):
    a = pc1.claude("/p/a")
    pc1.codex("/p/b")
    scripted = sid()
    pc1.fake.transcript(scripted, "/p/c", NOW, entrypoint="sdk-cli")  # claude -p: left out of full backups
    env = pc1.src.env.env_id
    only = {engine.entry_key(env, "claude", a), engine.entry_key(env, "claude", scripted)}
    res = engine.run_backup(cfg_for(folder), sources=[pc1.src], only=only)
    assert res.backed_up == 2
    assert {e["session_id"] for e in entries(folder)} == {a, scripted}
    assert not engine.last_result()  # not the last full backup: automatic backups still wait for that one
    again = engine.run_backup(cfg_for(folder), sources=[pc1.src], only=only)
    assert (again.backed_up, again.unchanged) == (0, 2)
