"""Window behaviour: keyboard, selection across filters and rescans, worker results, the pre-launch
re-check, and the settings dialog (demo data or a fake source; nothing is launched for real)."""

import time
from pathlib import Path

import pytest
from conftest import HOUR, FakeSource, sid

tk = pytest.importorskip("tkinter")

from clai_reopen.gui import app as app_mod  # noqa: E402
from clai_reopen.gui.settings import parse_lookback  # noqa: E402
from clai_reopen.launch.resume import copy_command  # noqa: E402
from clai_reopen.model import ST_INTERRUPTED, ST_REOPENED, Candidate, Env  # noqa: E402

B = 1_796_200_000_000


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAI_REOPEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CLAI_REOPEN_CONFIG_DIR", str(tmp_path / "cfg"))
    return tmp_path


def _wait(root, app, cond=None, timeout: float = 30.0):
    cond = cond or (lambda: not app.scanning and app.scans)
    end = time.monotonic() + timeout  # a slow CI runner (Windows, Python 3.10) can take several seconds
    while time.monotonic() < end:
        if app.closed:
            return
        root.update()
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def _settle(root, app):
    _wait(root, app, lambda: not app.busy and app.q.empty())


def _demo(root, view=0):
    app = app_mod.App(root, demo=True, theme="light", view=view)
    _wait(root, app)
    return app


def test_escape_in_search_clears_it_without_closing(root, dirs):
    app = _demo(root)
    root.deiconify()
    app.search.entry.focus_force()
    root.update()
    if not app_mod.has_focus(app.search.entry):
        pytest.skip("no keyboard focus for the test window")
    app.search.entry.insert("end", "billing")
    root.update()
    assert app.query == "billing"
    app.search.entry.event_generate("<Escape>", when="now")
    root.update()
    assert not app.closed and root.winfo_exists()
    assert app.query == ""


def test_selection_hidden_by_search_survives_toggling(root, dirs):
    app = _demo(root)
    before = set(app.list.checked)
    assert len(before) > 2
    app._on_search("billing")
    shown = [i for i, it in enumerate(app.list.items) if getattr(it, "key", None) in app.list.checked]
    app.list._toggle(shown[0])
    app.list._toggle(shown[0])
    app._on_search("")
    assert set(app.list.checked) == before


def test_rescan_keeps_manual_choices_and_what_was_done(root, dirs):
    app = _demo(root)
    first = app.list.rows()[0]
    second = next(r for r in app.list.rows()[1:] if r.key in app.list.checked)
    app.open_one(first.cand)
    _settle(root, app)
    app.list._toggle(app.list.items.index(second))  # the user unticks one
    app.refresh()
    _wait(root, app)
    rows = {r.key: r for r in app.list.rows()}
    assert rows[first.key].cand.state == ST_REOPENED  # the rescan read nothing about it: still reopened
    assert first.key not in app.list.checked and second.key not in app.list.checked


def test_poll_survives_a_failing_handler(root, dirs):
    app = _demo(root)
    assert root.report_callback_exception == app._report_exception
    calls = []
    real = app.on_scanned

    def boom(scans):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("render failed")
        real(scans)

    app.on_scanned = boom
    app.refresh()
    _wait(root, app, lambda: len(calls) == 1 and not app.scanning)
    assert not app.scanning and app.rescan_btn.enabled
    app.refresh()
    _wait(root, app, lambda: len(calls) == 2)


def test_autostart_scan_error_closes_the_hidden_window(root, dirs):
    def failing(progress):
        raise OSError("no WSL")

    app = app_mod.App(root, autostart=True, theme="light", scanner=failing)
    app._retried = True  # the one retry is spent
    _wait(root, app, lambda: app.closed)
    assert app.closed


def test_ctrl_a_only_in_before_restart_view(root, dirs):
    app = _demo(root, view=1)
    app._select_all_shortcut()
    assert not app.list.checked


def test_many_sessions_need_confirmation(root, dirs, monkeypatch):
    app = _demo(root, view=1)
    asked = []
    monkeypatch.setattr(app_mod.messagebox, "askyesno", lambda *a, **k: asked.append(a) or False)
    many = [c for c in app._all_candidates() if c.state in app_mod.SELECTABLE]
    many = list({c.key: c for c in many}.values())
    assert len(many) > app_mod.CONFIRM_ABOVE
    app._open(many)
    assert asked and not app.busy


def test_filters_without_a_chip_are_forgotten(root, dirs):
    app = _demo(root)
    app.hidden["status"] = {"working"}
    app.hidden["env"] = {"gone:env"}
    for c in app._all_candidates():
        if c.state == ST_INTERRUPTED and c.status_at_end != "busy":
            c.state = ST_REOPENED  # only "Was working" left: the status chips disappear
    assert app._prune_filters()
    assert not app.hidden["status"] and not app.hidden["env"]


def test_wheel_keeps_small_touchpad_deltas(root, dirs, monkeypatch):
    if app_mod.sys.platform == "darwin":
        pytest.skip("macOS deltas are already in units")
    app = _demo(root)
    steps = []
    monkeypatch.setattr(app.list.canvas, "yview_scroll", lambda n, what: steps.append(n))

    class E:
        delta = -30

    for _ in range(4):
        app.list._wheel(E())
    assert sum(steps) == 3  # 4 x 30 = one notch (120) = 3 units, not 4 x 0


def test_recheck_skips_a_session_that_is_running_now(root, fake_home, dirs, monkeypatch):
    a = sid()
    end = B - 60_000
    fake_home.registry(11, a, "/proj/a", B - 3 * HOUR, end, status="busy")
    fake_home.transcript(a, "/proj/a", end, title="Session A")
    import clai_reopen.sources as sources_mod

    monkeypatch.setattr(sources_mod, "discover", lambda cfg, store=None, **kw: [FakeSource(fake_home, epoch=B)])
    opened = []
    monkeypatch.setattr("clai_reopen.launch.open_sessions",
                        lambda cands, cfg, cmds=None, **kw: opened.extend(cands) or ["ok"])
    app = app_mod.App(root, theme="light")
    _wait(root, app)
    assert [r.cand.session_id for r in app.list.rows()] == [a]
    # meanwhile the user resumed it by hand: the re-check before launch sees it alive
    monkeypatch.setattr(sources_mod, "discover",
                        lambda cfg, store=None, **kw: [FakeSource(fake_home, epoch=B, alive_pids={11})])
    app.open_selected()
    _settle(root, app)
    assert opened == []
    assert app.list.rows()[0].pill_kind == "running"
    assert "skipped 1 already running" in app.status.cget("text")


def test_a_reopened_session_whose_terminal_was_closed_can_be_reopened_again(root, fake_home, dirs, monkeypatch):
    """Reopen a session, close its terminal, Rescan: it is offered again (it used to stay "Reopened", and
    Reopen skipped it, until the next restart)."""
    from clai_reopen.model import now_ms

    boot = now_ms() - 2 * HOUR  # recent, so All sessions lists it too
    a = sid()
    end = boot - 60_000
    fake_home.registry(11, a, "/proj/a", boot - 3 * HOUR, end, status="busy")  # cut off by the restart
    fake_home.transcript(a, "/proj/a", end, title="Session A")
    import clai_reopen.launch as launch_mod
    import clai_reopen.sources as sources_mod

    alive: set[int] = set()
    monkeypatch.setattr(sources_mod, "discover",
                        lambda cfg, store=None, **kw: [FakeSource(fake_home, epoch=boot, alive_pids=set(alive))])
    launched = []
    monkeypatch.setattr(launch_mod, "launch_items", lambda items, cfg, dry_run=False: launched.extend(items) or [])
    app = app_mod.App(root, theme="light")
    _wait(root, app)

    def row():
        (r,) = [r for r in app.list.rows() if r.cand.session_id == a]
        return r

    app.open_selected()  # the real bookkeeping: the store records it as reopened
    _settle(root, app)
    assert len(launched) == 1 and row().pill_kind == "reopened"

    fake_home.registry(12, a, "/proj/a", now_ms(), now_ms())  # the CLI it started, running
    alive.add(12)
    app.refresh()
    _wait(root, app)
    assert row().pill_kind == "running"

    alive.clear()  # its terminal closed: the process is gone, its registry file left behind
    app.refresh()
    _wait(root, app)
    assert row().cand.state == ST_INTERRUPTED and row().selectable
    app.list.checked = {row().key}
    app.open_selected()
    _settle(root, app)
    assert len(launched) == 2  # not skipped as "reopened"
    assert row().pill_kind == "reopened"


def test_the_check_before_launch_skips_a_session_reopened_a_moment_ago_only(fake_home, dirs, monkeypatch):
    from clai_reopen.detect.recheck import recheck_before_launch
    from clai_reopen.detect.store import Store
    from clai_reopen.model import now_ms

    boot = now_ms() - 2 * HOUR
    a = sid()
    fake_home.registry(11, a, "/proj/a", boot - 3 * HOUR, boot - 60_000)
    import clai_reopen.sources as sources_mod

    src = FakeSource(fake_home, epoch=boot)
    monkeypatch.setattr(sources_mod, "discover", lambda cfg, store=None, **kw: [src])
    cand = Candidate(env=src.env, session_id=a, state=ST_INTERRUPTED)
    Store().mark_reopened([cand.key], now_ms() - 10_000)  # its CLI may still be starting
    assert recheck_before_launch([cand], {src.env.env_id: boot}) == {cand.key: "reopened"}
    Store().mark_reopened([cand.key], now_ms() - 5 * 60_000)  # long enough ago: it isn't running, so it ended
    assert recheck_before_launch([cand], {src.env.env_id: boot}) == {}
    Store().mark_reopened([cand.key], now_ms() - 10_000)
    Store().mark_seen_live([cand.key], now_ms() - 5_000)  # it ran since, and isn't running now: closed
    assert recheck_before_launch([cand], {src.env.env_id: boot}) == {}
    Store().mark_reopened([cand.key], now_ms() - 2_000)  # reopened again: that sighting was of the run before
    assert recheck_before_launch([cand], {src.env.env_id: boot}) == {cand.key: "reopened"}
    assert recheck_before_launch([cand], {src.env.env_id: boot}, again={cand.key}) == {}  # asked to, again
    src.alive_pids.add(11)  # running after all: never a second copy, and it's noted as seen running
    assert recheck_before_launch([cand], {src.env.env_id: boot}, again={cand.key}) == {cand.key: "running"}
    assert Store().load()["seen_live"][src.env.env_id][a] >= now_ms() - 5_000


def test_watching_a_reopened_session_notes_when_its_cli_runs(fake_home, dirs):
    import threading

    from clai_reopen.detect.recheck import watch_reopened
    from clai_reopen.detect.store import Store
    from clai_reopen.model import ST_REOPENED, now_ms

    a = sid()
    fake_home.registry(12, a, "/proj/a", now_ms(), now_ms())
    src = FakeSource(fake_home, epoch=now_ms() - 2 * HOUR)
    cand = Candidate(env=src.env, session_id=a, state=ST_REOPENED)
    threading.Timer(0.3, lambda: src.alive_pids.add(12)).start()  # the CLI comes up a moment later
    got = []
    assert watch_reopened([cand], now_ms() + 10_000, on_seen=got.append, every_s=0.05, store=Store(),
                          find=lambda: [src]) == {cand.key}
    assert got == [{cand.key}] and Store().load()["seen_live"][src.env.env_id][a] > 0
    other = Candidate(env=src.env, session_id=sid(), state=ST_REOPENED)  # never comes up: gives up in time
    assert watch_reopened([other], now_ms() + 400, every_s=0.05, find=lambda: [src]) == set()




def test_a_session_closed_right_after_its_reopen_can_be_opened_again(root, fake_home, dirs, monkeypatch):
    """Reopened, then closed before anything saw it running: it still says "Reopened", but Reopen stays in
    the right-click menu (and on double-click) and asks first, since its terminal might still be opening.
    Seen running by the watch after a reopen, it shows "Running now"."""
    from clai_reopen.detect.store import Store
    from clai_reopen.model import now_ms

    boot = now_ms() - 2 * HOUR
    a = sid()
    fake_home.registry(11, a, "/proj/a", boot - 3 * HOUR, boot - 60_000, status="busy")
    fake_home.transcript(a, "/proj/a", boot - 60_000, title="Session A")
    import clai_reopen.launch as launch_mod
    import clai_reopen.sources as sources_mod

    src = FakeSource(fake_home, epoch=boot)
    monkeypatch.setattr(sources_mod, "discover", lambda cfg, store=None, **kw: [src])
    launched = []
    monkeypatch.setattr(launch_mod, "launch_items", lambda items, cfg, dry_run=False: launched.extend(items) or [])
    popped = []
    monkeypatch.setattr(tk.Menu, "tk_popup", lambda self, x, y: popped.append(self))
    app = app_mod.App(root, theme="light")
    _wait(root, app)

    def row():
        (r,) = [r for r in app.list.rows() if r.cand.session_id == a]
        return r

    def reopen_item():
        app._context_menu(row().cand, type("E", (), {"x_root": 0, "y_root": 0})())
        m = popped[-1]
        return next(m.entrycget(i, "state") for i in range(m.index("end") + 1)
                    if m.type(i) == "command" and m.entrycget(i, "label") == "Reopen this session")

    app.open_selected()
    _settle(root, app)
    assert len(launched) == 1 and row().pill_kind == "reopened"
    assert reopen_item() == "normal"
    asked = []
    monkeypatch.setattr(app_mod.messagebox, "askyesno", lambda *a, **k: asked.append(a[1]) or False)
    app.open_one(row().cand)  # the terminal was closed at once: open it again, but say no this time
    _settle(root, app)
    assert len(asked) == 1 and "a moment ago" in asked[0] and len(launched) == 1
    monkeypatch.setattr(app_mod.messagebox, "askyesno", lambda *a, **k: asked.append(a[1]) or True)
    app.open_one(row().cand)
    _settle(root, app)
    assert len(asked) == 2 and len(launched) == 2 and row().pill_kind == "reopened"

    app.refresh()  # the rescan the user did: still within the minute, nothing seen, so still "Reopened"
    _wait(root, app)
    assert row().pill_kind == "reopened" and reopen_item() == "normal"
    app._on_seen_running({row().key})  # what the watch reports once the CLI runs
    assert row().pill_kind == "running" and reopen_item() == "disabled"
    Store().mark_seen_live([row().key], now_ms())  # ... and records; then its terminal is closed
    app.refresh()
    _wait(root, app)
    assert row().selectable and row().cand.state == ST_INTERRUPTED  # offered again, no waiting


def test_settings_demo_never_writes_and_validates_lookback(root, dirs, monkeypatch):
    from clai_reopen.gui import settings as settings_mod

    app = _demo(root)
    shown = []
    monkeypatch.setattr(settings_mod.messagebox, "showerror", lambda *a, **k: shown.append(("error", a)))
    monkeypatch.setattr(settings_mod.messagebox, "showinfo", lambda *a, **k: shown.append(("info", a)))
    monkeypatch.setattr(settings_mod.autostart, "enable", lambda: pytest.fail("demo must not touch autostart"))
    monkeypatch.setattr(settings_mod.autostart, "disable", lambda: pytest.fail("demo must not touch autostart"))
    dlg = settings_mod.SettingsDialog(root, app.t, app.scans, demo=True)
    dlg.v_lookback.set("inf")
    dlg.save()
    assert shown[-1][0] == "error" and dlg.winfo_exists()
    dlg.v_lookback.set("24")
    dlg.theme_seg._step(1)
    dlg.save()
    assert shown[-1][0] == "info"
    assert not (dirs / "cfg" / "config.json").exists()


def _saving_settings(monkeypatch):
    """Settings saved for real (into the test's own config), with what they show collected; autostart and
    the CLIs' own settings files are never touched."""
    from clai_reopen.gui import settings as settings_mod

    shown = []
    monkeypatch.setattr(settings_mod.messagebox, "showerror", lambda *a, **k: shown.append(("error", a[1])))
    monkeypatch.setattr(settings_mod.messagebox, "showinfo", lambda *a, **k: shown.append(("info", a[1])))
    monkeypatch.setattr(settings_mod.autostart, "is_enabled", lambda: False)
    monkeypatch.setattr(settings_mod.autostart, "enable", lambda: pytest.fail("not asked for"))
    monkeypatch.setattr(settings_mod.autostart, "disable", lambda: pytest.fail("not asked for"))

    def dialog(root, app):
        dlg = settings_mod.SettingsDialog(root, app.t, app.scans, on_saved=app._settings_saved)
        dlg.panels = []  # Claude Code's and Codex's settings files: not this test's business
        return dlg

    return dialog, shown


def test_a_theme_picked_in_settings_applies_as_soon_as_it_is_saved(root, dirs, monkeypatch):
    from clai_reopen import config
    from clai_reopen.gui.theme import DARK, LIGHT

    dialog, shown = _saving_settings(monkeypatch)
    config.save({**config.load(), "theme": "dark"})
    app = app_mod.App(root, demo=True)
    _wait(root, app)
    checked = set(app.list.checked)
    assert checked and app.t.name == "dark" and app.h1.cget("fg") == DARK["text"]
    dlg = dialog(root, app)
    dlg.theme_seg.set(index=dlg.theme_values.index("light"))
    dlg.save()
    assert config.load()["theme"] == "light" and not shown
    assert app.t.name == "light" and root.cget("bg") == LIGHT["window"]
    assert app.h1.cget("fg") == LIGHT["text"] and app.h1.cget("bg") == LIGHT["window"]  # drawn again in it
    assert set(app.list.checked) == checked and app.list.rows()  # the same sessions, still selected
    app.open_settings()  # and Settings opens in it too
    opened = [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)][-1]
    assert opened.cget("bg") in (LIGHT["window"], LIGHT["chrome"])
    opened.destroy()


def test_saving_settings_does_not_complain_about_backups_it_did_not_change(root, dirs, monkeypatch):
    from clai_reopen import config

    dialog, shown = _saving_settings(monkeypatch)
    folder = dirs / "backups"
    folder.mkdir()
    # automatic backups on, nothing watching in the background: said once, when a Save makes it so
    config.save({**config.load(), "agent_resident": True, "backup": {"auto": True, "folder": str(folder)}})
    app = _demo(root)
    dlg = dialog(root, app)
    dlg.c_resident.toggle()  # Keep watching in the background: off
    dlg.save()
    assert [kind for kind, _text in shown] == ["info"] and "keeps watching" in shown[0][1]
    shown.clear()
    dialog(root, app).save()  # the same again, something else changed or nothing: no message
    assert shown == [] and config.load()["agent_resident"] is False


def test_parse_lookback():
    assert parse_lookback("12") == 12 and parse_lookback("1.5") == 1.5
    assert parse_lookback("0") == 1 and parse_lookback("500") == 168
    assert parse_lookback("inf") is None and parse_lookback("nan") is None and parse_lookback("x") is None


ID = "0f5b9d6e-1111-4c4c-9a9a-123456789abc"


def test_copy_command_quoting():
    win = Env("win:x", "windows", "Windows", Path("."), Path("."))
    c = Candidate(env=win, session_id=ID, state=ST_INTERRUPTED, cwd="C:\\My Code\\it's")
    assert copy_command(c, "claude") == f"cd 'C:\\My Code\\it''s'; & claude --resume {ID}"
    assert copy_command(c, "C:\\Program Files\\x\\claude.exe") == (
        f"cd 'C:\\My Code\\it''s'; & 'C:\\Program Files\\x\\claude.exe' --resume {ID}")
    assert copy_command(c, "C:\\Users\\JOHNSM~1\\.local\\bin\\claude.exe").endswith(
        f"& C:\\Users\\JOHNSM~1\\.local\\bin\\claude.exe --resume {ID}")
    lin = Env("linux:x", "linux", "Linux", Path("."), Path("."))
    c = Candidate(env=lin, session_id=ID, state=ST_INTERRUPTED, cwd="/home/u/it's here", tool="codex")
    assert copy_command(c, "codex") == f"cd '/home/u/it'\"'\"'s here' && codex resume {ID}"


@pytest.mark.parametrize("error", [tk.TclError("no display name"),
                                   RuntimeError("tk.h version (8.5) doesn't match libtk.a version (8.6)")])
def test_no_usable_tk_is_a_message_not_a_traceback(monkeypatch, capsys, error):
    def broken(*a, **kw):
        raise error

    from clai_reopen import agent

    monkeypatch.setattr(agent.SnapshotLoop, "start", lambda self: None)  # started by hand, it would watch
    monkeypatch.setattr(app_mod.tk, "Tk", broken)
    monkeypatch.setattr(app_mod.tk, "TkVersion", 8.6)
    assert app_mod.run_gui() == 2
    assert "cannot open a window" in capsys.readouterr().err
