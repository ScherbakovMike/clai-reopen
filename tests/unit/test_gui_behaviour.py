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


def _wait(root, app, cond=None):
    cond = cond or (lambda: not app.scanning and app.scans)
    for _ in range(500):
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
