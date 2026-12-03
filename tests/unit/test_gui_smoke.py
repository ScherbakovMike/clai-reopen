"""The window builds, scans (fake source), groups, pre-checks and reopens; demo mode renders all views."""

import time

import pytest
from conftest import HOUR, FakeSource, sid

tk = pytest.importorskip("tkinter")

B = 1_796_200_000_000


@pytest.fixture
def root():
    try:
        r = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    r.withdraw()
    yield r
    try:
        r.destroy()
    except tk.TclError:
        pass


def _wait(root, app):
    for _ in range(300):
        root.update()
        if not app.scanning and app.scans:
            return
        time.sleep(0.01)


def _settle(root, app):
    """Wait for a launch / dismiss running on a worker thread to report back."""
    for _ in range(500):
        root.update()
        if not app.busy and app.q.empty():
            return
        time.sleep(0.01)
    raise AssertionError("the worker never reported back")


def test_window_lists_and_preselects(root, fake_home, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAI_REOPEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CLAI_REOPEN_CONFIG_DIR", str(tmp_path / "cfg"))
    a, b = sid(), sid()
    end = B - 60_000
    fake_home.registry(11, a, "/proj/a", B - 3 * HOUR, end, status="busy")
    fake_home.transcript(a, "/proj/a", end, title="Session A", last_prompt="do the thing")
    fake_home.transcript(b, "/proj/b", end - HOUR, title="Session B")

    import clai_reopen.sources as sources_mod
    from clai_reopen.gui import app as app_mod

    monkeypatch.setattr(sources_mod, "discover", lambda cfg, store=None, **kw: [FakeSource(fake_home, epoch=B)])
    opened = []
    monkeypatch.setattr("clai_reopen.launch.open_sessions",
                        lambda cands, cfg, cmds=None, **kw: opened.extend(cands) or ["ok"])

    app = app_mod.App(root, autostart=False, theme="light")
    _wait(root, app)
    rows = {r.cand.session_id: r for r in app.list.rows()}
    assert set(rows) == {a, b}
    assert rows[a].key in app.list.checked  # tier A pre-checked
    assert rows[b].key not in app.list.checked  # tier C not
    assert rows[a].pill_text == "Was working"  # it was busy when the PC went down
    assert rows[a].cand.last_prompt == "do the thing"
    assert app.open_btn.text == "Reopen 1 session"
    app.open_selected()
    assert app.busy and not app.open_btn.enabled  # launching on a worker thread: no second click meanwhile
    _settle(root, app)
    assert [c.session_id for c in opened] == [a]
    assert rows[a].pill_kind == "reopened" and not rows[a].selectable
    assert app.status.cget("text") == "Opened 1 session."


@pytest.mark.parametrize("view,width", [(0, 1120), (0, 560), (1, 1120), (1, 900), (1, 560)])
def test_demo_renders_every_layout(root, tmp_path, monkeypatch, view, width):
    monkeypatch.setenv("CLAI_REOPEN_CONFIG_DIR", str(tmp_path / "cfg"))
    from clai_reopen.gui import app as app_mod

    app = app_mod.App(root, demo=True, theme="dark", view=view)
    _wait(root, app)
    root.deiconify()
    root.geometry(f"{int(width * app.t.scale)}x700")
    for _ in range(5):
        root.update()
    assert app.list.rows()
    assert app.compact == (width < 760)
    app.search._focus_in(None)
    app.search.var.set("fix failing")
    root.update()
    titles = {r.cand.title for r in app.list.rows()}
    assert titles == {"Fix failing CI"}
