"""The window builds, scans (fake source), groups, pre-checks and reopens; demo mode renders all views."""

import time

import pytest
from conftest import HOUR, FakeSource, sid

tk = pytest.importorskip("tkinter")

B = 1_796_200_000_000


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
    assert app.status.cget("text") == "Opened 1 session"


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


def test_fork_button_and_menu(root, tmp_path, monkeypatch):
    """Fork, next to Reopen: a plain button, on only for sessions of a CLI that can fork; it leaves the
    originals (and the selection) as they are; the context menu offers it for any session, running too."""
    monkeypatch.setenv("CLAI_REOPEN_CONFIG_DIR", str(tmp_path / "cfg"))
    from clai_reopen.gui import app as app_mod

    app = app_mod.App(root, demo=True, theme="light", view=1)
    _wait(root, app)
    assert app.fork_btn.kind != "primary" and app.open_btn.kind == "primary"
    rows = app.list.rows()
    by_tool = {t: [r for r in rows if r.cand.tool == t and r.selectable] for t in ("claude", "codex", "agy")}
    assert all(by_tool.values())

    def check(*picked):
        app.list.checked = {r.key for r in picked}
        app._on_list_change()

    check()
    assert not app.fork_btn.enabled
    check(by_tool["agy"][0])
    assert app.open_btn.enabled and not app.fork_btn.enabled  # Antigravity can't fork
    check(by_tool["claude"][0], by_tool["agy"][0])
    assert app.fork_btn.enabled
    states = {r.key: r.cand.state for r in rows}
    app.fork_selected()
    assert app.busy and not app.fork_btn.enabled
    _settle(root, app)
    assert app.status.cget("text") == "Demo mode: 1 session would be forked · skipped 1: Antigravity can't fork"
    assert {r.key: r.cand.state for r in app.list.rows()} == states  # nothing reopened or hidden
    assert len(app.list.checked) == 2

    popped = []
    monkeypatch.setattr(tk.Menu, "tk_popup", lambda self, x, y: popped.append(self))

    def menu_for(row):
        app._context_menu(row.cand, type("E", (), {"x_root": 0, "y_root": 0})())
        m = popped[-1]
        return {m.entrycget(i, "label"): m.entrycget(i, "state") for i in range(m.index("end") + 1)
                if m.type(i) == "command"}

    assert menu_for(by_tool["codex"][0])["Fork this session"] == "normal"
    assert menu_for(by_tool["agy"][0])["Fork this session (Antigravity can't fork)"] == "disabled"
    running = [r for r in rows if r.cand.state == "running" and r.cand.tool in ("claude", "codex")]
    assert running  # a running session can't be reopened, but it can be forked
    items = menu_for(running[0])
    assert items["Reopen this session"] == "disabled" and items["Fork this session"] == "normal"


def test_a_long_result_line_is_cut_to_its_room(root, tmp_path, monkeypatch):
    """A result line longer than the room between the selection count and the buttons ends in … (Tk
    would cut it on the left, over the count); its tooltip has all of it."""
    monkeypatch.setenv("CLAI_REOPEN_CONFIG_DIR", str(tmp_path / "cfg"))
    from clai_reopen.gui import app as app_mod

    app = app_mod.App(root, demo=True, theme="light", view=0)
    _wait(root, app)
    root.deiconify()
    root.geometry(f"{int(700 * app.t.scale)}x700")
    for _ in range(5):
        root.update()
    app.flash("Opened 3 sessions")
    assert app.status.cget("text") == "Opened 3 sessions"
    long = " · ".join(["Opened 3 sessions", "1 failed", "skipped 2 already running", "skipped 1 already reopened"] * 3)
    app.flash(long)
    root.update()
    shown = app.status.cget("text")
    assert shown.endswith("…") and long.startswith(shown[:-1]) and app._status_full == long
    assert app.status.winfo_x() >= app.sel_label.winfo_x() + app.sel_label.winfo_width()
