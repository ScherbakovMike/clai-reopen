"""The window builds, scans (fake source), groups, pre-checks and reopens; demo mode renders all views."""

import time

import pytest
from conftest import HOUR, FakeSource, sid

tk = pytest.importorskip("tkinter")

B = 1_796_200_000_000


def _wait(root, app, timeout: float = 30.0):
    """Until the scan is in: a slow CI runner (Windows, Python 3.10) can take several seconds."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        root.update()
        if not app.scanning and app.scans:
            return
        time.sleep(0.01)
    raise AssertionError(f"the scan didn't finish in {timeout:.0f} s")


def _settle(root, app):
    """Wait for a launch / dismiss running on a worker thread to report back."""
    end = time.monotonic() + 30
    while time.monotonic() < end:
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


def test_settings_pages_are_listed_down_the_left_and_follow_clicks_and_arrow_keys(root, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAI_REOPEN_CONFIG_DIR", str(tmp_path / "cfg"))
    from types import SimpleNamespace

    from clai_reopen.gui.settings import SettingsDialog
    from clai_reopen.gui.theme import build_theme
    from clai_reopen.gui.widgets import SideNav

    d = SettingsDialog(root, build_theme(root, "light"), [], demo=True, start_page="backup")
    root.update()
    nav = d.tabs
    assert isinstance(nav, SideNav)
    assert nav.labels == ["General", "Reopening", "Backup", "Claude Code", "Codex", "Antigravity", "About"]
    assert nav.selected == 2
    # a column on the left of the pages, taller than wide
    assert nav.master.pack_info()["side"] == "left" and nav.winfo_reqheight() > nav.winfo_reqwidth()
    shown: list[int] = []
    nav.on_change = lambda i: (shown.append(i), d.show_page(i))
    # a hidden test window gets no keyboard or mouse events: their handlers are called as the bindings do
    assert all(nav.bind(k) for k in ("<Up>", "<Down>", "<Home>", "<End>"))
    for delta, want in ((1, 3), (99, 6), (1, 6), (-1, 5), (-99, 0), (-1, 0)):  # Down, End, Down, Up, Home, Up
        assert nav._step(delta) == "break"
        assert nav.selected == want, delta
    assert shown == [3, 6, 5, 0]  # a page is shown once per change, not again at either end
    row = nav.row_h + nav.gap
    assert nav.bind("<Button-1>")
    nav._click(SimpleNamespace(x=10, y=int(row * 4 + row / 2)))  # Codex
    assert nav.selected == 4 and shown[-1] == 4
    nav._click(SimpleNamespace(x=10, y=int(row * 5 - nav.gap / 2)))  # the gap between two rows: nothing
    assert nav.selected == 4 and len(shown) == 5
    d.destroy()


def test_fork_in_and_back_up_buttons_and_menus(root, tmp_path, monkeypatch):
    """Fork in, next to Reopen: a plain button whose menu lists the CLIs installed where the sessions are (any
    session can go to any of them: its own CLI forks it, the others get a copy); it leaves the originals (and
    the selection) as they are. Back up sits next to it. The context menu has Fork in ▸ and Back up."""
    monkeypatch.setenv("CLAI_REOPEN_CONFIG_DIR", str(tmp_path / "cfg"))
    from clai_reopen.gui import app as app_mod

    app = app_mod.App(root, demo=True, theme="light", view=1)
    _wait(root, app)
    assert app.fork_btn.kind != "primary" and app.fork_btn.dropdown and app.open_btn.kind == "primary"
    rows = app.list.rows()
    by_tool = {t: [r for r in rows if r.cand.tool == t and r.selectable] for t in ("claude", "codex", "agy")}
    assert all(by_tool.values())

    def check(*picked):
        app.list.checked = {r.key for r in picked}
        app._on_list_change()

    check()
    assert not app.fork_btn.enabled and not app.backup_sel_btn.enabled
    check(by_tool["agy"][0])
    assert app.fork_btn.enabled and app.backup_sel_btn.enabled  # Antigravity can't fork itself, but it can go elsewhere
    assert [lbl for lbl, _t in app._fork_entries([by_tool["agy"][0].cand])] == ["Claude Code", "Codex", "Antigravity"]
    assert [lbl for lbl, _t in app._fork_entries([by_tool["claude"][0].cand])] == [
        "Claude Code (its own fork)", "Codex", "Antigravity"]

    popped = []
    monkeypatch.setattr(tk.Menu, "tk_popup", lambda self, x, y: popped.append(self))
    check(by_tool["claude"][0], by_tool["agy"][0])
    app.fork_menu()
    m = popped[-1]
    assert [m.entrycget(i, "label") for i in range(m.index("end") + 1)] == ["Claude Code", "Codex", "Antigravity"]
    states = {r.key: r.cand.state for r in rows}
    app.fork_in(app.list.selected(), "codex")
    assert app.busy and not app.fork_btn.enabled
    _settle(root, app)
    assert app.status.cget("text") == "Demo mode: 2 sessions would be forked"
    assert {r.key: r.cand.state for r in app.list.rows()} == states  # nothing reopened or hidden
    assert len(app.list.checked) == 2

    def menu_for(row):
        app._context_menu(row.cand, type("E", (), {"x_root": 0, "y_root": 0})())
        m = popped[-1]
        return {m.entrycget(i, "label"): m.entrycget(i, "state") for i in range(m.index("end") + 1)
                if m.type(i) in ("command", "cascade")}

    items = menu_for(by_tool["agy"][0])
    assert items["Fork in"] == "normal" and items["Back up this session"] == "normal"
    assert [app._fork_sub.entrycget(i, "label") for i in range(app._fork_sub.index("end") + 1)] == [
        "Claude Code", "Codex", "Antigravity"]
    running = [r for r in rows if r.cand.state == "running"]
    assert running  # a running session can't be reopened, but it can be forked and backed up
    items = menu_for(running[0])
    assert items["Reopen this session"] == "disabled" and items["Fork in"] == "normal"


def test_a_long_result_line_is_cut_to_its_room(root, tmp_path, monkeypatch):
    """A result line longer than the room between the selection count and the buttons ends in … (Tk
    would cut it on the left, over the count); its tooltip has all of it."""
    monkeypatch.setenv("CLAI_REOPEN_CONFIG_DIR", str(tmp_path / "cfg"))
    from clai_reopen.gui import app as app_mod

    app = app_mod.App(root, demo=True, theme="light", view=0)
    _wait(root, app)
    root.deiconify()
    for width in (700, 600):  # narrow: Back up and Fork in drop their names for it (wider fonts on Linux)
        root.geometry(f"{int(width * app.t.scale)}x700")
        for _ in range(5):
            root.update()
        app.flash("Opened 3 sessions")
        assert app.status.cget("text") == "Opened 3 sessions"
    assert app.fork_btn.slim and app.backup_sel_btn.slim
    long = " · ".join(["Opened 3 sessions", "1 failed", "skipped 2 already running", "skipped 1 already reopened"] * 3)
    app.flash(long)
    root.update()
    shown = app.status.cget("text")
    assert shown.endswith("…") and long.startswith(shown[:-1]) and app._status_full == long
    assert app.status.winfo_x() >= app.sel_label.winfo_x() + app.sel_label.winfo_width()


def test_back_up_and_fork_in_show_just_their_icons_when_the_footer_is_short_of_room(root, tmp_path, monkeypatch):
    """Four buttons and the selection count don't fit a narrow window in every language: Back up and Fork in
    drop their names first (the tooltip has them); a wide window shows every name. Fork in keeps its chevron."""
    monkeypatch.setenv("CLAI_REOPEN_CONFIG_DIR", str(tmp_path / "cfg"))
    from clai_reopen.gui import app as app_mod

    app = app_mod.App(root, demo=True, theme="light", view=0)
    _wait(root, app)
    s = app.t.scale

    def at(width):
        root.geometry(f"{int(width * s)}x{int(760 * s)}")
        for _ in range(5):
            root.update()
        app._apply_compact(force=True)
        root.update()

    at(1120)
    assert not app.fork_btn.slim and not app.backup_sel_btn.slim
    app._fit_footer(int(420 * s))  # narrower than the window gets: the room the long languages leave
    assert app.fork_btn.slim and app.backup_sel_btn.slim
    assert app.backup_sel_btn.winfo_reqwidth() == app.backup_sel_btn.h  # a square
    assert app.fork_btn.winfo_reqwidth() > app.fork_btn.h  # room for the chevron next to the icon
    assert app.fork_btn.natural_width() > app.fork_btn.winfo_reqwidth()
    at(1120)
    assert not app.fork_btn.slim
    app.close()
