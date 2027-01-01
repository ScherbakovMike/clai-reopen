"""Backups in the window, the automatic backups and the command line: the Backups view (demo data and a real
backup folder), restoring from it, Settings > Backup, the backup loop and `clai-reopen backup/backups/restore`.
Every environment is a fake one: nothing of this PC's own sessions is read."""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from pathlib import Path

import pytest
from conftest import FakeClaudeHome, FakeSource, sid
from test_backup import NOW, Fx, cfg_for

from clai_reopen import agent, config
from clai_reopen.backup import crypto, engine
from clai_reopen.model import Candidate, Env, now_ms

tk = pytest.importorskip("tkinter")

from clai_reopen.gui import app as app_mod  # noqa: E402
from clai_reopen.gui import backupui, backupview  # noqa: E402
from clai_reopen.gui.backupview import B_HERE, B_NEWER, B_ONLY, BACKUPS  # noqa: E402

needs_crypto = pytest.mark.skipif(not crypto.available(), reason="the cryptography package is not installed")


@pytest.fixture(autouse=True)
def _not_temporary(monkeypatch):
    monkeypatch.setattr("clai_reopen.tools.agy.looks_temporary", lambda path: False)


@pytest.fixture
def pc1(tmp_path):
    return Fx(tmp_path / "pc1")


@pytest.fixture
def folder(tmp_path):
    f = tmp_path / "cloud"
    f.mkdir()
    return f


def _wait(root, cond, what="condition"):
    for _ in range(1500):
        root.update()
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")


def _use(folder, monkeypatch, sources, **kw):
    """The backup settings in config.json, and these fake environments as 'this PC'."""
    config.save(cfg_for(folder, **kw))
    monkeypatch.setattr(engine, "local_sources", lambda cfg, **k: list(sources))


# -- the Backups view ----------------------------------------------------------------------------------------
def test_demo_backups_view_groups_by_computer_and_compares_with_this_pc(root):
    app = app_mod.App(root, demo=True, theme="light", view=BACKUPS)
    _wait(root, lambda: app.backups is not None and not app.scanning, "the demo backups")
    rows = app.list.rows()
    assert len(rows) == 7
    states = {r.cand.title: r.cand.state for r in rows}
    assert states["Fix flaky retry logic in payment webhooks"] == B_HERE
    assert states["Add cursor pagination to the invoices API"] == B_NEWER
    assert states["Redesign the onboarding screens"] == B_ONLY
    groups = [it.label for it in app.list.items if not hasattr(it, "cand")]
    assert groups[0].startswith("This PC") and any("MacBook" in g for g in groups)
    assert app.seg.labels[2].endswith("7")
    # the footer: Restore and Back up now; no Fork in, Back up (selected) or Don't offer again
    assert app.open_btn.text == "Restore" and not app.open_btn.enabled
    assert app.backup_btn.winfo_manager() == "pack"
    assert app.fork_btn.winfo_manager() == "" and app.dismiss_btn.winfo_manager() == ""
    assert app.backup_sel_btn.winfo_manager() == ""
    app.list._toggle(next(i for i, it in enumerate(app.list.items) if hasattr(it, "cand")))
    root.update()
    assert app.open_btn.text == "Restore 1 session" and app.open_btn.enabled
    # back in the other views the usual buttons return
    app.set_view(0)
    root.update()
    assert app.fork_btn.winfo_manager() == "pack" and app.backup_btn.winfo_manager() == ""
    assert app.backup_sel_btn.winfo_manager() == "pack"
    assert app.open_btn.text.startswith("Reopen")
    app.close()


def test_status_filter_in_the_backups_view(root):
    app = app_mod.App(root, demo=True, theme="light", view=BACKUPS)
    _wait(root, lambda: app.backups is not None, "the demo backups")
    keys = [k for k, _label, n, _c in app._filter_options()["status"] if n]
    assert set(keys) == {"only", "here", "newer"}
    app.hidden["status"] = {"here", "newer"}
    app.render()
    assert {r.cand.state for r in app.list.rows()} == {B_ONLY}
    app.close()


def test_no_folder_shows_how_to_start(root, monkeypatch):
    monkeypatch.setattr(engine, "local_sources", lambda cfg, **k: [])
    app = app_mod.App(root, theme="light", scanner=lambda p: [], view=BACKUPS)
    _wait(root, lambda: app.backups is not None, "the backups")
    assert app.empty.winfo_manager() == "pack"
    assert app.empty_title.cget("text") == "Keep a copy of every session"
    opened = []
    monkeypatch.setattr(app, "open_settings", lambda page=None: opened.append(page))
    app.empty_btn.command()
    assert opened == ["backup"]
    app.close()


def test_restore_from_the_view_puts_the_session_back(root, pc1, folder, monkeypatch):
    cwd = str(pc1.home / "proj")
    s = pc1.claude(cwd)
    _use(folder, monkeypatch, [pc1.src])
    assert engine.run_backup(config.load(), sources=[pc1.src]).backed_up == 1
    transcript = next(pc1.fake.claude.glob(f"projects/*/{s}.jsonl"))
    original = transcript.read_bytes()
    transcript.unlink()
    asked = []
    monkeypatch.setattr(backupview.messagebox, "askyesno", lambda *a, **k: asked.append(a[1]) or False)
    app = app_mod.App(root, theme="light", scanner=lambda p: [], view=BACKUPS)
    _wait(root, lambda: app.backups is not None and app._backup_cands, "the backups")
    (c,) = app._backup_cands
    assert c.state == B_ONLY and c.session_id == s
    app._restore([c])
    _wait(root, lambda: asked, "the question after the restore")
    assert transcript.read_bytes() == original
    assert "Open the restored session now?" in asked[-1]
    _wait(root, lambda: not app.backups_loading and app._backup_cands and app._backup_cands[0].state == B_HERE,
          "the view to see the restored session")
    app.close()


def test_after_a_restore_the_list_is_current_while_it_asks_and_the_rescan_follows_the_answer(root, pc1, folder,
                                                                                            monkeypatch):
    s = pc1.claude(str(pc1.home / "proj"))
    _use(folder, monkeypatch, [pc1.src])
    engine.run_backup(config.load(), sources=[pc1.src])
    next(pc1.fake.claude.glob(f"projects/*/{s}.jsonl")).unlink()
    app = app_mod.App(root, theme="light", scanner=lambda p: [], view=BACKUPS)
    _wait(root, lambda: app.backups is not None and app._backup_cands, "the backups")
    order, seen = [], []

    def ask(*a, **k):  # the question is open: the row must already say Also on this PC
        _wait(root, lambda: not app.backups_loading and app._backup_cands[0].state == B_HERE,
              "the list while the question is open")
        seen.append(app._backup_cands[0].state)
        order.append("ask")
        return True

    monkeypatch.setattr(backupview.messagebox, "askyesno", ask)
    monkeypatch.setattr(app, "refresh", lambda: order.append("rescan"))
    app._restore(list(app._backup_cands))
    _wait(root, lambda: "rescan" in order, "the rescan after the answer")
    assert seen == [B_HERE]
    assert order == ["ask", "rescan"]  # opening waits for this rescan, so it must come after the answer
    assert app._open_after_scan == {("claude", s.lower())}
    app.close()


def test_double_click_in_backups_restores_not_reopens(root, monkeypatch):
    app = app_mod.App(root, demo=True, theme="light", view=BACKUPS)
    _wait(root, lambda: app.backups is not None, "the demo backups")
    restored, opened = [], []
    monkeypatch.setattr(app, "_restore", lambda cands, as_copy=False: restored.append(cands))
    monkeypatch.setattr(app, "_open", lambda cands: opened.append(cands))
    app.open_one(app.list.rows()[0].cand)
    assert restored and not opened
    app.close()


@needs_crypto
def test_a_locked_computer_asks_for_its_password(root, pc1, folder, monkeypatch):
    pc1.claude(str(pc1.home / "proj"))
    _use(folder, monkeypatch, [pc1.src], encrypt=True, remember=False)
    engine.run_backup(config.load(), "pw-12345678", sources=[pc1.src])
    app = app_mod.App(root, theme="light", scanner=lambda p: [], view=BACKUPS)
    _wait(root, lambda: app.backups is not None, "the backups")
    assert app.backups[0].locked and not app._backup_cands
    assert app.backup_bar is not None
    monkeypatch.setattr(backupview, "ask_password", lambda *a, **k: ("pw-12345678", False))
    app._unlock([m for m in app.backups if m.locked])
    _wait(root, lambda: bool(app._backup_cands), "the unlocked backups")
    assert app.backup_bar is None
    app.close()


# -- Settings > Backup -----------------------------------------------------------------------------------
def _settings(root, monkeypatch):
    from clai_reopen.gui.settings import SettingsDialog

    monkeypatch.setattr(engine, "local_sources", lambda cfg, **k: [])
    app = app_mod.App(root, theme="light", scanner=lambda p: [])
    dlg = SettingsDialog(root, app.t, [], start_page="backup")
    root.update()
    assert dlg.tabs.selected == dlg.page_index("backup")
    return app, dlg


def test_settings_backup_tab_saves_its_block(root, folder, monkeypatch):
    app, dlg = _settings(root, monkeypatch)
    p = dlg.backup_panel
    p._set_folder(str(folder))
    p.c_auto.value = True
    p.seg.set(index=1)  # every 6 hours
    p.c_tools["agy"].value = False
    p.v_keep.set("5")
    dlg.save()
    b = config.load()["backup"]
    assert (b["folder"], b["auto"], b["every_hours"], b["keep_older"]) == (str(folder), True, 6, 5)
    assert b["tools"] == ["claude", "codex"]
    app.close()


def test_settings_backup_needs_a_folder_for_automatic_backups(root, monkeypatch):
    app, dlg = _settings(root, monkeypatch)
    errors = []
    monkeypatch.setattr("clai_reopen.gui.settings.messagebox.showerror", lambda *a, **k: errors.append(a[1]))
    dlg.backup_panel.c_auto.value = True
    dlg.save()
    assert errors and "folder" in errors[0]
    assert dlg.winfo_exists()  # stays open to fix it
    assert config.load()["backup"]["auto"] is False
    dlg.destroy()
    app.close()


@needs_crypto
def test_settings_turns_on_the_password(root, folder, monkeypatch):
    app, dlg = _settings(root, monkeypatch)
    p = dlg.backup_panel
    p._set_folder(str(folder))
    monkeypatch.setattr(backupui, "ask_password", lambda *a, **k: ("pw-12345678", True))
    p.c_encrypt.value = True
    p._encrypt_changed(True)
    dlg.save()
    assert config.load()["backup"]["encrypt"] is True
    assert engine.remembered(folder)
    app.close()


def test_back_up_now_asks_before_the_first_backup(root, pc1, folder, monkeypatch):
    pc1.claude(str(pc1.home / "proj"))
    pc1.codex(str(pc1.home / "proj"))
    _use(folder, monkeypatch, [pc1.src])
    asked = []
    monkeypatch.setattr(backupui.messagebox, "askokcancel", lambda *a, **k: asked.append(a[1]) or True)
    frame = tk.Frame(root)
    done = []
    runner = backupui.BackupRunner(frame, None, lambda text: None, lambda res, err: done.append((res, err)))
    runner.start()
    _wait(root, lambda: bool(done), "the backup")
    res, err = done[0]
    assert err == "" and res.backed_up == 2
    assert asked and "Back up 2 sessions" in asked[0]
    # the next one doesn't ask again
    asked.clear()
    done.clear()
    runner.start()
    _wait(root, lambda: bool(done), "the second backup")
    assert not asked and done[0][0].unchanged == 2


def test_last_backup_text():
    assert backupui.last_backup_text({}) == "No backup yet."
    text = backupui.last_backup_text({"finished_ms": now_ms(), "backed_up": 3, "bytes_written": 5 * 1024 * 1024,
                                      "error": "the folder can't be reached"})
    assert "3 sessions saved" in text and "5 MB" in text and "failed" in text


@pytest.mark.parametrize("n, want", [(0, "0 KB"), (900, "1 KB"), (3 * 1024 * 1024, "3 MB"),
                                     (int(2.5 * 1024 ** 3), "2.5 GB")])
def test_fmt_size(n, want):
    assert backupui.fmt_size(n) == want


def test_tray_menu_offers_back_up_now_only_with_a_folder():
    from clai_reopen import tray

    assert tray.BACKUP not in [i[0] for i in tray.menu("clai-reopen") if i]
    assert tray.BACKUP in [i[0] for i in tray.menu("clai-reopen", backup=True) if i]


# -- automatic backups -----------------------------------------------------------------------------------
def test_backup_due():
    cfg = {"backup": {**config.DEFAULTS["backup"], "folder": "X:/b", "auto": True, "every_hours": 6}}
    now = 1_800_000_000_000
    assert not agent.backup_due(cfg, {}, now)  # the first one is always started by hand
    assert not agent.backup_due(cfg, {"finished_ms": now - 5 * 3600_000}, now)
    assert agent.backup_due(cfg, {"finished_ms": now - 6 * 3600_000}, now)
    assert agent.backup_due(cfg, {"finished_ms": now - 30 * 24 * 3600_000}, now)  # slept through it
    off = {"backup": {**cfg["backup"], "auto": False}}
    assert not agent.backup_due(off, {"finished_ms": 0}, now)
    nofolder = {"backup": {**cfg["backup"], "folder": ""}}
    assert not agent.backup_due(nofolder, {"finished_ms": 1}, now)


def test_backup_loop_runs_when_due_and_records_a_failure(pc1, folder, monkeypatch):
    pc1.claude(str(pc1.home / "proj"))
    _use(folder, monkeypatch, [pc1.src], auto=True, every_hours=1)
    engine.run_backup(config.load(), sources=[pc1.src])
    first = engine.last_result()["finished_ms"]
    from clai_reopen.detect.store import Store

    # an hour later, with one new session
    Store().update(lambda d: d["backup"]["last"].update(finished_ms=first - 3600_000))
    pc1.claude(str(pc1.home / "proj2"))
    stop = threading.Event()
    loop = agent.BackupLoop(stop, tick=0.05)
    loop.start()
    for _ in range(400):
        if engine.last_result().get("finished_ms", 0) >= first:
            break
        time.sleep(0.01)
    stop.set()
    loop.join(5)
    last = engine.last_result()
    assert last["finished_ms"] >= first and last["backed_up"] == 1
    # the folder goes away: the failure is recorded, the last good time kept
    Store().update(lambda d: d["backup"]["last"].update(finished_ms=first - 3600_000))
    folder.rename(folder.with_name("gone"))
    stop = threading.Event()
    loop = agent.BackupLoop(stop, tick=0.05)
    loop.start()
    for _ in range(400):
        if engine.last_result().get("error"):
            break
        time.sleep(0.01)
    stop.set()
    loop.join(5)
    last = engine.last_result()
    assert last.get("error") and last["finished_ms"] == first - 3600_000


# -- command line ----------------------------------------------------------------------------------------
def test_cli_backup_list_and_restore(pc1, folder, monkeypatch, capsys):
    from clai_reopen import cli

    cwd = str(pc1.home / "proj")
    s = pc1.claude(cwd)
    _use(folder, monkeypatch, [pc1.src])
    assert cli.main(["backup"]) == 0
    assert "1" in capsys.readouterr().out
    assert cli.main(["backups", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert any(e["session_id"] == s for m in listed for e in m["sessions"])
    transcript = next(pc1.fake.claude.glob(f"projects/*/{s}.jsonl"))
    transcript.unlink()
    assert cli.main(["restore", s[:8], "--dry-run"]) == 0
    assert not transcript.exists()
    assert cli.main(["restore", s[:8]]) == 0
    out = capsys.readouterr().out
    assert transcript.exists() and f"clai-reopen open {s[:8]}" in out


def test_cli_backup_setup_writes_the_settings(folder, capsys):
    from clai_reopen import cli

    assert cli.main(["backup", "setup", "--folder", str(folder), "--auto", "--every", "6", "--keep", "2"]) == 0
    b = config.load()["backup"]
    assert (b["folder"], b["auto"], b["every_hours"], b["keep_older"]) == (str(folder), True, 6, 2)


def test_cli_backups_without_a_folder_says_how_to_set_one(capsys):
    from clai_reopen import cli

    assert cli.main(["backups"]) != 0
    assert "backup setup --folder" in capsys.readouterr().err


def test_backups_view_loader_compares_with_local_sessions(tmp_path, folder, monkeypatch):
    fake = FakeClaudeHome(tmp_path / "pc")
    src = FakeSource(fake, epoch=NOW - 3600_000)
    s1 = sid()
    fake.transcript(s1, str(tmp_path / "pc" / "p"), NOW - 60_000, title="One", last_prompt="go on please")
    _use(folder, monkeypatch, [src])
    engine.run_backup(config.load(), sources=[src])
    machines, local, error = backupview.load({})
    assert error == "" and len(machines) == 1 and machines[0].this_pc
    assert ("claude", s1.lower()) in local


def test_a_failing_automatic_backup_is_told_once(root, monkeypatch, folder):
    from clai_reopen.detect.store import Store

    config.save(cfg_for(folder, auto=True))
    monkeypatch.setattr(engine, "local_sources", lambda cfg, **k: [])
    app = app_mod.App(root, theme="light", scanner=lambda p: [])
    told = []
    monkeypatch.setattr(app, "flash", lambda text, error=False: told.append(text))
    Store().update(lambda d: d.setdefault("backup", {}).update(last={"finished_ms": 1, "error": "folder gone"}))
    app.watch_backups(every_ms=10_000_000)
    app.watch_backups(every_ms=10_000_000)
    assert told == ["Automatic backup failed: folder gone"]
    Store().update(lambda d: d["backup"].update(last={"finished_ms": 2}))  # a good run resets it
    app.watch_backups(every_ms=10_000_000)
    Store().update(lambda d: d["backup"].update(last={"finished_ms": 2, "error": "again"}))
    app.watch_backups(every_ms=10_000_000)
    assert len(told) == 2
    app.close()


@needs_crypto
def test_cli_restore_with_a_wrong_password_says_so(pc1, folder, monkeypatch, capsys):
    from clai_reopen import cli

    s = pc1.claude(str(pc1.home / "proj"))
    _use(folder, monkeypatch, [pc1.src], encrypt=True, remember=False)
    engine.run_backup(config.load(), "right-password", sources=[pc1.src])
    monkeypatch.setenv("CLAI_REOPEN_BACKUP_PASSWORD", "wrong")
    assert cli.main(["restore", s[:8]]) == 2
    assert "protected, and the password didn't open them" in capsys.readouterr().err


@needs_crypto
def test_settings_asks_for_the_current_password_to_change_or_remove_it(root, pc1, folder, monkeypatch):
    pc1.claude(str(pc1.home / "proj"))
    _use(folder, monkeypatch, [pc1.src], encrypt=True, remember=False)
    engine.run_backup(config.load(), "pw-one-111", sources=[pc1.src])
    old_id = engine.key_info(engine.read_machine(layout_dir(folder))).key_id
    app, dlg = _settings(root, monkeypatch)
    asked, answers = [], [("wrong", False), ("pw-one-111", False)]
    monkeypatch.setattr(backupui, "ask_password", lambda *a, **k: asked.append(a[3]) or answers.pop(0))
    p = dlg.backup_panel
    p.password = ("pw-two-222", False)  # what the New password dialog gave
    dlg.save()
    assert asked == ["Enter the current password to change it:", "Wrong password. Try again:"]
    assert engine.key_info(engine.read_machine(layout_dir(folder))).key_id != old_id
    # turning it off, and giving up at the question: it stays on
    from clai_reopen.gui.settings import SettingsDialog

    dlg = SettingsDialog(root, app.t, [], start_page="backup")
    errors = []
    monkeypatch.setattr(backupui, "ask_password", lambda *a, **k: None)
    monkeypatch.setattr("clai_reopen.gui.settings.messagebox.showerror", lambda *a, **k: errors.append(a[1]))
    dlg.backup_panel.c_encrypt.value = False
    dlg.save()
    assert config.load()["backup"]["encrypt"] is True
    assert any("stays on" in e for e in errors)
    app.close()


def layout_dir(folder):
    from clai_reopen.backup import layout

    return layout.machine_dir(folder, engine.machine_id())


def test_back_up_in_the_footer_backs_up_the_picked_sessions(root, pc1, folder, monkeypatch):
    a = pc1.claude(str(pc1.home / "proj"))
    pc1.claude(str(pc1.home / "other"), title="Other")
    _use(folder, monkeypatch, [pc1.src])
    app = app_mod.App(root, theme="light", scanner=lambda p: [], view=1)
    cand = Candidate(env=pc1.src.env, session_id=a, state="ended", tool="claude")
    app.back_up_selected([cand])
    _wait(root, lambda: app.backup_runner is not None and not app.backup_runner.running, "the backup")
    assert app.status.cget("text") == "Backed up 1 session"
    assert [e["session_id"] for m in engine.list_backups(folder) for e in m.entries] == [a]
    app.back_up_selected([cand])
    _wait(root, lambda: not app.backup_runner.running, "the second backup")
    assert app.status.cget("text") == "1 session was backed up already"
    app.close()


def test_backing_up_a_big_session_shows_how_far_its_copy_is(root, pc1, folder, monkeypatch):
    from clai_reopen.gui import backupui

    a = pc1.claude(str(pc1.home / "proj"))
    _use(folder, monkeypatch, [pc1.src])
    monkeypatch.setattr(backupui, "BIG_SESSION", 0)  # every session is a big one here
    app = app_mod.App(root, theme="light", scanner=lambda p: [], view=1)
    shown: list[str] = []
    real = app._backup_progress
    monkeypatch.setattr(app, "_backup_progress", lambda text: (shown.append(text), real(text)))
    app.back_up_selected([Candidate(env=pc1.src.env, session_id=a, state="ended", tool="claude")])
    _wait(root, lambda: app.backup_runner is not None and not app.backup_runner.running, "the backup")
    assert "Backing up 1 of 1…" in shown and "Backing up 0 of 1…" not in shown  # the one being backed up
    assert any(re.fullmatch(r"Copying .+: \d+ KB of \d+ KB…", t) for t in shown), shown
    assert re.fullmatch(r"Saving .+ to the backup folder: \d+ KB of \d+ KB…", shown[-1]), shown
    assert app.status.cget("text") == "Backed up 1 session"
    app.close()


def test_back_up_without_a_folder_opens_the_backup_settings(root, monkeypatch):
    monkeypatch.setattr(engine, "local_sources", lambda cfg, **k: [])
    app = app_mod.App(root, theme="light", scanner=lambda p: [], view=1)
    opened = []
    monkeypatch.setattr(app, "open_settings", lambda page=None: opened.append(page))
    env = Env(env_id="win:x", kind="windows", label="Windows", claude_dir=Path("c"), home=Path("h"))
    app.back_up_selected([Candidate(env=env, session_id=str(uuid.uuid4()), state="ended")])
    assert opened == ["backup"] and "Choose a backup folder first" in app.status.cget("text")
    app.close()


# -- each session's backup icon in the other views --------------------------------------------------------
def test_each_session_shows_whether_its_backup_is_up_to_date(root, pc1, folder, monkeypatch):
    from types import SimpleNamespace

    from clai_reopen.gui.backupview import BK_CURRENT, BK_NONE, BK_STALE

    a = pc1.claude(str(pc1.home / "proj"), mtime=NOW - 60_000)
    b = pc1.claude(str(pc1.home / "other"), title="Other")
    _use(folder, monkeypatch, [pc1.src], tools=["claude", "agy"])
    env = pc1.src.env
    engine.run_backup(config.load(), sources=[pc1.src], only={engine.entry_key(env.env_id, "claude", a)})
    app = app_mod.App(root, theme="light", scanner=lambda p: [], view=1)
    _wait(root, lambda: app.backup_marks is not None, "the backups")

    def cand(sid, tool="claude", ms=NOW - 60_000, e=env):
        return Candidate(env=e, session_id=sid, state="ended", tool=tool, last_active_ms=ms)

    assert app.backup_mark(cand(a))[0] == BK_CURRENT  # the same time as the one backed up
    assert app.backup_mark(cand(a.upper()))[0] == BK_CURRENT
    assert app.backup_mark(cand(a, ms=NOW))[0] == BK_STALE  # used since
    assert app.backup_mark(cand(b))[:1] == (BK_NONE,)
    state, _at, why = app.backup_mark(cand(sid(), tool="codex"))
    assert state == BK_NONE and why.startswith("Codex sessions aren't included")
    row = app._row(cand(a), SimpleNamespace(prev_epoch_end_ms=0), 1, {})
    assert row.backup == BK_CURRENT and row.backup_tip.startswith("Backed up: ")
    assert row.backup_tip.split("\n")[0] in row.why  # the focused row's line tells it too, for the keyboard
    stale = app._row(cand(a, ms=NOW), SimpleNamespace(prev_epoch_end_ms=0), 1, {})
    assert stale.backup_tip.startswith("Changed since its last backup (")
    none = app._row(cand(sid(), tool="codex"), SimpleNamespace(prev_epoch_end_ms=0), 1, {})
    assert none.backup_tip.startswith("Not backed up\nCodex sessions aren't included")
    app.close()


def test_no_folder_or_a_locked_list_shows_no_backup_icons(root, pc1, folder, monkeypatch):
    """Without a folder there is nothing to tell; with this PC's list locked by a password not entered yet,
    'not backed up' would be wrong: no icons until the password is entered."""
    monkeypatch.setattr(engine, "local_sources", lambda cfg, **k: [])
    app = app_mod.App(root, theme="light", scanner=lambda p: [], view=1)
    _wait(root, lambda: app.backups is not None, "reading no folder")
    assert app.backup_marks is None
    assert app.backup_mark(Candidate(env=pc1.src.env, session_id=sid(), state="ended")) is None
    app.close()


@needs_crypto
def test_a_locked_list_shows_no_backup_icons(root, pc1, folder, monkeypatch):
    a = pc1.claude(str(pc1.home / "proj"))
    _use(folder, monkeypatch, [pc1.src], encrypt=True, remember=False)
    engine.run_backup(config.load(), "pw-12345678", sources=[pc1.src])
    app = app_mod.App(root, theme="light", scanner=lambda p: [], view=1)
    _wait(root, lambda: app.backups is not None, "the backups")
    assert app.backups[0].locked and app.backup_marks is None
    assert app.backup_mark(Candidate(env=pc1.src.env, session_id=a, state="ended")) is None
    app.close()


def test_the_demo_rows_show_all_three_backup_icons_with_a_tooltip(root, monkeypatch):
    from clai_reopen.gui.backupview import BK_CURRENT, BK_NONE, BK_STALE

    app = app_mod.App(root, demo=True, theme="light", view=1)
    _wait(root, lambda: app.backup_marks is not None and not app.scanning, "the demo")
    rows = {r.cand.title: r for r in app.list.rows()}
    assert rows["Fix flaky retry logic in payment webhooks"].backup == BK_CURRENT
    assert rows["Add cursor pagination to the invoices API"].backup == BK_STALE
    assert rows["Write the onboarding guide for new hires"].backup == BK_NONE
    # hovering the icon shows its tooltip
    app.root.geometry(f"{int(1120 * app.t.scale)}x{int(780 * app.t.scale)}")
    for _ in range(10):
        root.update()
    i, meta = next((i, m) for i, m in app.list.row_meta.items() if m.get("backup_box"))
    x0, y0, x1, y1 = meta["backup_box"]
    shown = []
    monkeypatch.setattr(app.list.tooltip, "show", lambda text, x, y: shown.append(text))
    cv = app.list.canvas
    ev = type("E", (), {"x": int((x0 + x1) / 2 - cv.canvasx(0)), "y": int((y0 + y1) / 2 - cv.canvasy(0)),
                        "x_root": 0, "y_root": 0})()
    app.list._motion(ev)
    _wait(root, lambda: bool(shown), "the tooltip")
    assert shown[0] == app.list.items[i].backup_tip
    # no icons in the Backups view itself
    app.set_view(BACKUPS)
    root.update()
    assert all(not r.backup for r in app.list.rows())
    app.close()
