"""The tray: icon pixels, the single-instance handoff, the window's tray behaviour (with a fake tray), and
the real Windows icon where a taskbar is available."""

import json
import queue
import sys
import time
import tkinter as tk

import pytest

from clai_reopen import __version__, config, instance, update
from clai_reopen import tray as tray_mod
from clai_reopen.tray import icon


@pytest.fixture(autouse=True)
def _no_forced_focus_on_x11(monkeypatch):
    """Tk 8.6 on X11 crashes in `focus -force` once an earlier root in the same process was hidden and then
    destroyed (Ubuntu's Tk 8.6.12 under Xvfb). The app has one root per process and exits after Quit, and
    hide/show cycles on one root are fine, so only these tests (a new root each) meet it."""
    if sys.platform.startswith("linux"):
        try:
            from clai_reopen.gui import app as app_mod
        except ImportError:  # no tkinter: the window tests skip anyway
            return
        monkeypatch.setattr(app_mod.App, "_focus_when_mapped", lambda self, tries=40: None)


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAI_REOPEN_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("CLAI_REOPEN_CONFIG_DIR", str(tmp_path / "cfg"))
    return tmp_path


# -- the icon --------------------------------------------------------------------------------------
def test_tray_icon_is_the_app_icon_in_every_small_size():
    data = icon.ico_path().read_bytes()
    pngs = icon.ico_pngs(data)
    assert {16, 20, 24, 32, 48, 64, 256} <= set(pngs)
    from pathlib import Path

    shipped = Path(__file__).resolve().parents[2] / "packaging" / "icons" / "clai-reopen.ico"
    assert data == shipped.read_bytes()  # the very icon the executables carry


def test_png_decoding_gives_the_icon_pixels():
    pngs = icon.ico_pngs(icon.ico_path().read_bytes())
    for size in (16, 32, 64):
        w, h, rgba = icon.png_rgba(pngs[size])
        assert (w, h) == (size, size) and len(rgba) == size * size * 4
        assert rgba[3] < 16  # the rounded corner is transparent (give or take antialiasing)
        mid = (size // 2 * size + 3) * 4  # left part of the middle row: the blue background
        r, g, b, a = rgba[mid:mid + 4]
        assert a > 200 and b > 150 and b > r and b > g
    w, h, argb = icon.argb32(pngs[16])
    _, _, rgba = icon.png_rgba(pngs[16])
    assert argb[0::4] == rgba[3::4] and argb[1::4] == rgba[0::4]


def test_png_decoding_matches_tk(root):
    """Every PNG filter type decodes like Tk decodes it (the icons use several)."""
    tk = pytest.importorskip("tkinter")
    import base64

    for png in icon.ico_pngs(icon.ico_path().read_bytes()).values():
        w, h, rgba = icon.png_rgba(png)
        img = tk.PhotoImage(master=root, data=base64.b64encode(png), format="png")
        for y in range(0, h, max(1, h // 16)):
            for x in range(0, w, max(1, w // 16)):
                i = (y * w + x) * 4
                if rgba[i + 3] == 255:
                    got = img.get(x, y)
                    if isinstance(got, str):  # older tkinter: "r g b"
                        got = tuple(int(v) for v in got.split())
                    assert tuple(got) == tuple(rgba[i:i + 3]), (w, x, y)


def test_unsupported_png_is_an_error():
    with pytest.raises(ValueError):
        icon.png_rgba(b"not a png")


# -- one window per user ---------------------------------------------------------------------------
def test_second_launch_asks_the_running_window_to_show(dirs):
    shown = queue.Queue()
    srv = instance.Server(lambda: shown.put(True))
    try:
        info = json.loads(instance.info_file().read_text(encoding="utf-8"))
        assert info["port"] == srv.port and len(info["token"]) == 32
        info["pid"] = 1  # pretend the request comes from another process
        instance.info_file().write_text(json.dumps(info), encoding="utf-8")
        assert instance.ask_running_window_to_show()
        assert shown.get(timeout=2)
    finally:
        srv.close()
    assert not instance.info_file().exists()
    assert not instance.ask_running_window_to_show()  # nobody listening: open a window yourself


def test_show_request_needs_the_token(dirs):
    shown = queue.Queue()
    srv = instance.Server(lambda: shown.put(True))
    try:
        instance.info_file().write_text(json.dumps({"pid": 1, "port": srv.port, "token": "0" * 32}),
                                        encoding="utf-8")
        assert not instance.ask_running_window_to_show()
        assert shown.empty()
    finally:
        srv.close()


def test_installer_can_ask_the_window_to_quit(dirs):
    shown, quit_ = queue.Queue(), queue.Queue()
    srv = instance.Server(lambda: shown.put(True), on_quit=lambda: quit_.put(True), agent=True)
    try:
        info = instance.running_window()
        assert info is not None and info["agent"] and info["port"] == srv.port
        info["pid"] = 1  # from another process
        assert instance.ask_running_window_to_quit(info)
        assert quit_.get(timeout=2) and shown.empty()
        assert not instance.ask_running_window_to_quit(dict(info, token="0" * 32))  # the token is needed
    finally:
        srv.close()


def test_a_window_without_a_quit_handler_refuses_quit(dirs):
    srv = instance.Server(lambda: None)
    try:
        info = instance.running_window()
        assert info is not None and not info["agent"]
        info["pid"] = 1
        assert not instance.ask_running_window_to_quit(info)
    finally:
        srv.close()


def test_stale_or_broken_info_file_means_no_running_window(dirs):
    p = instance.info_file()
    p.parent.mkdir(parents=True)
    p.write_text("{broken", encoding="utf-8")
    assert not instance.ask_running_window_to_show()
    p.write_text(json.dumps({"pid": 1, "port": 1, "token": "x"}), encoding="utf-8")
    assert not instance.ask_running_window_to_show(timeout=0.5)


# -- the window with a tray ------------------------------------------------------------------------
class FakeTray:
    def __init__(self, visible=True):
        self.visible = visible
        self.calls: list[str] = []
        self.notes: list[tuple[str, str]] = []

    def notify(self, title, text):
        self.notes.append((title, text))

    def set_items(self, items):
        self.items = items

    def before_show(self):
        self.calls.append("before_show")

    def after_hide(self):
        self.calls.append("after_hide")

    def stop(self):
        self.calls.append("stop")


def _app(root, *, resident=False, visible=True, autostart=False, scans=None, offer=True):
    from clai_reopen.gui import app as app_mod

    trays: list[FakeTray] = []

    def factory(title, on_event):
        t = FakeTray(visible)
        t.on_event = on_event
        trays.append(t)
        return t

    from clai_reopen.gui.demo import demo_scans

    def scanner(progress):
        return demo_scans() if scans is None else scans

    # offline: Install asks GitHub again first (_recheck_thread), and a real request outlasts _wait on a
    # slow runner; tests that want a newer version set their own checker
    a = app_mod.App(root, theme="light", resident=resident, tray_factory=factory, autostart=autostart,
                    scanner=scanner, offer=offer, update_checker=lambda force, max_age=None: None)
    _wait(root, lambda: not a.scanning and (a.scans or scans == [] or a.closed))
    return a, trays


def _wait(root, cond):
    end = time.monotonic() + 30  # a slow CI runner can take several seconds
    while time.monotonic() < end:
        root.update()
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def _shown(root):
    """X11 maps windows asynchronously: until the window manager has, the state still reads "iconic"."""
    _wait(root, lambda: root.state() == "normal" and root.winfo_viewable())


def _minimize(root, app):
    root.deiconify()
    _shown(root)  # iconifying a window that is not mapped yet only changes its initial state
    root.iconify()
    for _ in range(50):
        root.update()
        if app.hidden_to_tray or root.state() == "iconic":
            break
        time.sleep(0.01)
    if root.state() == "normal":
        pytest.skip("no window manager here to minimize the window")


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS: minimizing goes to the Dock (next test)")
def test_minimize_hides_into_the_tray_and_the_icon_brings_it_back(root, dirs):
    app, (tray,) = _app(root)
    _minimize(root, app)
    _wait(root, lambda: app.hidden_to_tray)
    assert root.state() == "withdrawn" and tray.calls == ["after_hide"]
    assert tray.notes and "click the icon" in tray.notes[0][1]
    assert config.load()["tray_hint_shown"]  # said once, not at every minimize
    tray.on_event(tray_mod.OPEN)
    _wait(root, lambda: not app.hidden_to_tray)
    _shown(root)
    assert "before_show" in tray.calls
    _wait(root, lambda: not app.scanning)
    _minimize(root, app)
    _wait(root, lambda: app.hidden_to_tray)
    assert len(tray.notes) == 1


@pytest.mark.skipif(sys.platform != "darwin", reason="the macOS convention")
def test_macos_minimize_still_goes_to_the_dock(root, dirs):
    app, (tray,) = _app(root, resident=True)
    _minimize(root, app)
    time.sleep(0.2)
    root.update()
    assert not app.hidden_to_tray and root.state() == "iconic" and tray.calls == []


def test_without_a_visible_icon_minimize_is_a_plain_minimize(root, dirs):
    app, (tray,) = _app(root, resident=True, visible=False)
    _minimize(root, app)
    time.sleep(0.05)
    root.update()
    assert not app.hidden_to_tray and root.state() == "iconic"
    app.close()  # and closing quits, even in the agent: the window must stay reachable
    assert app.closed and tray.calls == ["stop"]


class FakeWindowManager:
    """GNOME minimizes a window without unmapping it: Tk sees no <Unmap>, only _NET_WM_STATE_HIDDEN says so."""

    def __init__(self):
        self.minimized = False

    def hidden(self, window):
        return self.minimized

    def close(self):
        pass


def test_a_window_minimized_without_unmapping_goes_into_the_tray_and_comes_back(root, dirs):
    app, (tray,) = _app(root)
    wm = app._x11 = FakeWindowManager()
    root.deiconify()
    _shown(root)
    wm.minimized = True  # and `wm state` still says "normal"
    app._check_minimized()
    assert app.hidden_to_tray and root.state() == "withdrawn" and tray.calls == ["after_hide"]
    wm.minimized = False  # a withdrawn window has no window manager state
    tray.on_event(tray_mod.OPEN)
    _wait(root, lambda: not app.hidden_to_tray)
    _shown(root)


def test_showing_a_window_that_the_window_manager_minimized_maps_it_again(root, dirs):
    """Without a tray it stays an ordinary minimized window; a second launch must still bring it back, and
    `deiconify` of a window that is still mapped does nothing."""
    app, (tray,) = _app(root, visible=False)
    wm = app._x11 = FakeWindowManager()
    root.deiconify()
    _shown(root)
    wm.minimized = True
    app._check_minimized()
    assert not app.hidden_to_tray  # no icon to bring it back from
    calls = []
    withdraw = root.withdraw
    root.withdraw = lambda: (calls.append("withdraw"), withdraw())[1]
    try:
        app.show()
    finally:
        del root.withdraw
    assert calls == ["withdraw"]
    _shown(root)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="X11")
def test_the_minimized_state_is_read_from_the_x_server(root):
    """The real reader against the X server: the state is on the window the window manager manages (Tk's
    wrapper), and a window that doesn't exist is no crash."""
    import ctypes

    from clai_reopen.gui import x11

    st = x11.open_state()
    if st is None:
        pytest.skip("no libX11")
    try:
        root.deiconify()
        _shown(root)
        lib = st.lib
        lib.XChangeProperty.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong,
                                        ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
        wrapper = int(root.wm_frame(), 16)  # no window manager here: no decoration frame around it
        assert wrapper

        def set_state(*atoms):
            data = (ctypes.c_ulong * max(1, len(atoms)))(*atoms)
            lib.XChangeProperty(st.dpy, wrapper, st.net_wm_state, x11.XA_ATOM, 32, 0, data, len(atoms))
            lib.XSync(st.dpy, 0)

        assert not st.hidden(root.winfo_id())
        set_state(st.hidden_atom)
        assert st.hidden(root.winfo_id())
        set_state(lib.XInternAtom(st.dpy, b"_NET_WM_STATE_FOCUSED", 0))
        assert not st.hidden(root.winfo_id())
        assert not st.hidden(0x7FFFFFFF)  # no such window: an X error, handled
        assert not st.hidden(root.winfo_id())  # and the connection still works
    finally:
        st.close()


@pytest.mark.parametrize("resident", [True, False], ids=["the agent's window", "a window started by hand"])
def test_close_hides_the_window_in_the_tray_until_quit(root, dirs, resident):
    """0.3.0 quit a window that wasn't the sign-in agent's instead (every system)."""
    app, (tray,) = _app(root, resident=resident)
    root.deiconify()
    _shown(root)
    app.close()
    assert not app.closed and app.hidden_to_tray and root.state() == "withdrawn"
    assert any("Quit is in its menu" in n[1] for n in tray.notes)  # the first time, says where it went
    tray.on_event(tray_mod.OPEN)
    _wait(root, lambda: root.state() == "normal")
    app._escape(None)  # Escape is the close button too
    assert not app.closed and root.state() == "withdrawn"
    tray.on_event(tray_mod.QUIT)
    _wait(root, lambda: app.closed)
    assert app.stop_agent and tray.calls[-1] == "stop"


def test_close_quits_when_there_is_no_tray_icon(root, dirs):
    app, (tray,) = _app(root, resident=False, visible=False)  # e.g. GNOME without the AppIndicator extension
    app.close()
    assert app.closed and tray.calls == ["stop"]


# -- started by hand: the window is the background watcher too -----------------------------------
class _FakeLoop:
    started: list = []

    def __init__(self, interval, stop):
        self.stop = stop

    def start(self):
        _FakeLoop.started.append(self)

    def is_alive(self):  # only asked by a watcher that outlives its window
        pytest.fail("a window started by hand never outlives it")


@pytest.fixture
def hand_started(dirs, monkeypatch):
    """run_gui with the window and the snapshot loop faked: what it was given, and the loops it started."""
    from clai_reopen import agent
    from clai_reopen.gui import app as app_mod

    calls: list[dict] = []
    result = {"app": type("A", (), {"stop_agent": True})()}

    def fake_run_window(**kw):
        calls.append(kw)
        assert agent._lock_handle is not None or not kw.get("resident")  # the watcher holds the lock meanwhile
        return result["app"]

    _FakeLoop.started = []
    monkeypatch.setattr(agent, "SnapshotLoop", _FakeLoop)
    monkeypatch.setattr(app_mod, "run_window", fake_run_window)
    return app_mod, agent, calls, result


def test_started_by_hand_the_window_is_the_watcher_until_quit(hand_started):
    app_mod, agent, calls, _ = hand_started
    assert app_mod.run_gui(theme="dark", view="all") == 0
    assert calls == [{"autostart": False, "resident": True, "offer": True, "theme": "dark", "view": "all"}]
    assert len(_FakeLoop.started) == 1 and _FakeLoop.started[0].stop.is_set()  # watched, and stopped after
    assert agent._lock_handle is None and agent.acquire_single_instance()  # the lock is free again
    agent.release_single_instance()


def test_started_by_hand_ends_with_its_window_where_there_is_no_tray(hand_started):
    app_mod, _, calls, result = hand_started
    result["app"] = type("A", (), {"stop_agent": False})()  # closed for real: no icon to hide into
    assert app_mod.run_gui() == 0 and len(calls) == 1  # returns instead of watching on invisibly


def test_started_by_hand_without_background_watching_takes_no_snapshots(hand_started):
    app_mod, _, calls, _ = hand_started
    cfg = config.load()
    cfg["agent_resident"] = False
    config.save(cfg)
    assert app_mod.run_gui() == 0
    assert calls[0]["resident"] is False and _FakeLoop.started == []


def test_started_by_hand_while_the_watcher_runs_shows_its_window(hand_started, monkeypatch):
    app_mod, agent, calls, _ = hand_started
    assert agent.acquire_single_instance()  # the sign-in agent
    try:
        monkeypatch.setattr(instance, "ask_running_window_to_show", lambda timeout=2.0: True)
        assert app_mod.run_gui() == 0 and calls == []  # brought forward, nothing new opened
        monkeypatch.setattr(instance, "ask_running_window_to_show", lambda timeout=2.0: False)
        assert app_mod.run_gui() == 0  # the watcher has no window: a plain one, not a second watcher
        assert calls == [{"theme": None, "view": "before"}] and _FakeLoop.started == []
    finally:
        agent.release_single_instance()


def test_started_by_hand_with_a_window_open_brings_it_forward(hand_started, monkeypatch):
    app_mod, agent, calls, _ = hand_started
    monkeypatch.setattr(instance, "ask_running_window_to_show", lambda timeout=2.0: True)
    assert app_mod.run_gui() == 0 and calls == []
    assert agent._lock_handle is None  # and doesn't stay behind as an invisible watcher


def test_no_window_possible_is_an_error_not_a_watcher(hand_started):
    app_mod, agent, _, result = hand_started
    result["app"] = None
    assert app_mod.run_gui() == 2 and agent._lock_handle is None


def test_agent_with_nothing_to_offer_waits_in_the_tray(root, dirs):
    app, (tray,) = _app(root, resident=True, autostart=True, scans=[])
    assert not app.closed and app.hidden_to_tray and not app.autostart
    assert root.state() == "withdrawn" and "after_hide" in tray.calls
    tray.on_event(tray_mod.OPEN)
    _wait(root, lambda: not app.hidden_to_tray)
    _shown(root)


@pytest.mark.parametrize("offer", [True, False])
def test_agent_started_again_after_an_update_stays_in_the_tray(root, dirs, offer):
    """`agent --background` (the installer, after an update) never opens the window by itself, even with
    sessions to offer; a sign-in start (offer=True) does."""
    app, (tray,) = _app(root, resident=True, autostart=True, offer=offer)  # the demo has sessions to offer
    assert not app.closed
    if offer:
        assert app.revealed and not app.hidden_to_tray
    else:
        assert not app.revealed and app.hidden_to_tray and root.state() == "withdrawn"
        tray.on_event(tray_mod.OPEN)
        _wait(root, lambda: not app.hidden_to_tray)
        _shown(root)


def test_agent_waits_for_a_taskbar_that_comes_up_late(root, dirs, monkeypatch):
    from clai_reopen.gui import app as app_mod

    monkeypatch.setattr(app_mod, "TRAY_POLL_MS", 20)
    app, (tray,) = _app(root, resident=True, autostart=True, scans=[], visible=False)
    assert not app.closed and not app.hidden_to_tray  # waiting: no icon to hide into yet
    tray.visible = True
    _wait(root, lambda: app.hidden_to_tray)
    assert not app.closed and root.state() == "withdrawn"


def test_agent_without_a_tray_closes_its_window_as_before(root, dirs, monkeypatch):
    from clai_reopen.gui import app as app_mod

    monkeypatch.setattr(app_mod, "TRAY_POLL_MS", 20)
    monkeypatch.setattr(app_mod, "TRAY_WAIT_MS", 100)
    app, (tray,) = _app(root, resident=True, autostart=True, scans=[], visible=False)
    _wait(root, lambda: app.closed)  # the agent keeps snapshotting without a window
    assert not app.stop_agent and tray.calls == ["stop"]


def test_switching_the_tray_off_brings_the_window_back(root, dirs):
    app, (tray,) = _app(root, resident=True)
    app.hide()
    assert app.hidden_to_tray
    cfg = config.load()
    cfg["tray"] = False
    config.save(cfg)
    app._settings_saved()
    assert app.tray is None and not app.hidden_to_tray
    _shown(root)
    assert tray.calls[-1] == "stop"
    cfg["tray"] = True
    config.save(cfg)
    app._settings_saved()
    assert app.tray is not None


# -- the real icon ---------------------------------------------------------------------------------
@pytest.mark.skipif(sys.platform != "win32", reason="Windows notification area")
def test_windows_icon_click_and_removal():
    from clai_reopen.tray import win

    events = queue.Queue()
    t = tray_mod.create("clai-reopen-test", events.put)
    assert isinstance(t, win.WinTray)
    try:
        if not t.visible:
            pytest.skip("no taskbar in this session")
        win.user32.PostMessageW(t.hwnd, win.WM_TRAY, 0, win.NIN_SELECT | (1 << 16))
        assert events.get(timeout=3) == tray_mod.OPEN
        win.user32.PostMessageW(t.hwnd, win.WM_TRAY, 0, win.NIN_KEYSELECT | (1 << 16))
        assert events.get(timeout=3) == tray_mod.OPEN
        t.set_items(tray_mod.menu("clai-reopen-test", "Update to 9.0.0…"))
        assert (tray_mod.UPDATE, "Update to 9.0.0…") in t.items
        # a click on the notification ("clai-reopen 9.0.0 is available") opens the window
        win.user32.PostMessageW(t.hwnd, win.WM_TRAY, 0, win.NIN_BALLOONUSERCLICK | (1 << 16))
        assert events.get(timeout=3) == tray_mod.OPEN
    finally:
        t.stop()
    assert not t.visible and not t._thread.is_alive()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS menu bar")
def test_macos_menu_bar_icon_menu_and_dock():
    import ctypes

    from clai_reopen.tray import mac

    events = queue.Queue()
    t = tray_mod.create("clai-reopen-test", events.put)
    assert isinstance(t, mac.MacTray) and t.visible
    try:
        assert mac.send(mac.send(t.item, "button"), "image")  # the app icon, not a text title
        assert mac.send(t.menu, "numberOfItems", restype=ctypes.c_long) == 3
        t.click(0)
        assert events.get_nowait() == tray_mod.OPEN
        t.click(2)
        assert events.get_nowait() == tray_mod.QUIT
        t.set_items(tray_mod.menu("clai-reopen-test", "Update to 9.0.0…"))
        assert mac.send(t.menu, "numberOfItems", restype=ctypes.c_long) == 4
        t.click(1)
        assert events.get_nowait() == tray_mod.UPDATE
        t.click(3)
        assert events.get_nowait() == tray_mod.QUIT
        t.after_hide()  # hidden into the menu bar: no Dock icon
        assert mac.send(t.app, "activationPolicy", restype=ctypes.c_long) == mac.ActivationPolicyAccessory
        t.before_show()
        assert mac.send(t.app, "activationPolicy", restype=ctypes.c_long) == mac.ActivationPolicyRegular
        t.after_hide()
    finally:
        t.stop()
    assert not t.visible  # and the Dock icon is back, so the app is never unreachable
    assert mac.send(t.app, "activationPolicy", restype=ctypes.c_long) == mac.ActivationPolicyRegular


# -- a new version, in the window and the tray --------------------------------------------------------
def _release(version="9.0.0"):
    from clai_reopen.update import Asset, Release

    return Release(version=version, tag="v" + version, page="https://example.invalid/releases/tag/v" + version,
                   assets=[Asset(f"clai-reopen-{version}-windows-x64.zip", "http://127.0.0.1:9/x", 2_000_000,
                                 "0" * 64)])


def _portable_plan(monkeypatch):
    from clai_reopen import update

    monkeypatch.setattr(update, "plan_for", lambda rel, kind=None: update.Plan("portable", rel.assets[0]))


def _bar_text(app) -> str:
    out = []

    def walk(w):
        if isinstance(w, tk.Label):
            out.append(w.cget("text"))
        for ch in w.winfo_children():
            walk(ch)

    if app.update_bar is not None and app.update_bar.winfo_exists():
        walk(app.update_bar)
    return " ".join(out)


def test_a_new_version_is_offered_in_the_window_the_menu_and_once_as_a_notification(root, dirs):
    a, trays = _app(root, resident=True)
    a.hide()
    a.on_update_found(_release())
    assert "clai-reopen 9.0.0 is available" in _bar_text(a) and "You have" in _bar_text(a)
    assert (tray_mod.UPDATE, "Update to 9.0.0…") in trays[0].items
    update_notes = [n for n in trays[0].notes if "9.0.0" in n[0]]  # (after the one-time "still running" hint)
    assert update_notes == [("clai-reopen 9.0.0 is available",
                             f"You have {__version__}. Click to see what's new and install it.")]
    a.on_update_found(_release())  # the hourly check finds it again: no second notification, no second bar
    assert len([n for n in trays[0].notes if "9.0.0" in n[0]]) == 1
    assert len([w for w in a.root.winfo_children() if w is a.update_bar]) == 1
    a.quit()


def test_later_hides_the_bar_and_skip_forgets_the_version(root, dirs):
    from clai_reopen import update

    a, trays = _app(root)
    a.on_update_found(_release())
    a._update_dismiss()
    assert a.update_bar is None
    a.on_update_found(_release())  # "Later": not again in this window, but still in the tray menu
    assert a.update_bar is None and (tray_mod.UPDATE, "Update to 9.0.0…") in trays[0].items
    a.on_update_found(_release(), force=True)  # Settings > Check now shows it again
    assert a.update_bar is not None
    a._update_skip()
    assert update.is_skipped("9.0.0") and a.update_bar is None
    assert all(it is None or it[0] != tray_mod.UPDATE for it in trays[0].items)
    a.on_update_found(_release())
    assert a.update_bar is None
    a.on_update_found(_release("9.1.0"))  # a newer one is offered again
    assert "9.1.0" in _bar_text(a)
    a.quit()


def test_install_downloads_installs_and_restarts_into_the_new_version(root, dirs, monkeypatch, tmp_path):
    from clai_reopen import update

    _portable_plan(monkeypatch)
    restarts = []
    monkeypatch.setattr(update, "restart", lambda agent, show=False: restarts.append((agent, show)))
    a, trays = _app(root, resident=True)
    a.on_update_found(_release())
    asked = []
    a._ask = lambda title, msg, parent=None: asked.append(msg) or True
    def download(rel, asset, progress):  # on the worker thread: only reports progress, as the real one does
        progress(1, 2)
        f = tmp_path / asset.name
        f.write_bytes(b"x")
        return f

    installed = []
    a._update_download = download
    a._update_install = lambda plan, file, version: installed.append((plan.kind, file.name, version)) or "installed"
    a.install_update()
    _wait(root, lambda: asked)  # after asking GitHub once more (it fails at once in tests: the offer stands)
    assert "Install clai-reopen 9.0.0?" in asked[0] and "(2 MB)" in asked[0]
    _wait(root, lambda: a.closed)
    assert installed == [("portable", "clai-reopen-9.0.0-windows-x64.zip", "9.0.0")]
    assert restarts == [(True, False)]  # the agent, hidden in the tray as before
    assert a.stop_agent  # this process ends; the new one takes over


def test_install_takes_a_version_released_since_the_offer(root, dirs, monkeypatch, tmp_path):
    """The offer comes from the last check, which can be hours old: Install asks GitHub again and installs the
    newest version (0.3.0 offered 0.6.0 when 0.6.2 was out, and 0.6.0 then offered 0.6.2)."""
    from clai_reopen import update

    _portable_plan(monkeypatch)
    monkeypatch.setattr(update, "restart", lambda agent, show=False: None)
    a, trays = _app(root, resident=True)
    a.on_update_found(_release("9.0.0"))
    rechecks = []
    a._update_checker = lambda force, max_age=None: rechecks.append(force) or _release("9.1.0")
    asked, installed, shown = [], [], []
    # what the window shows while it asks (the install then finishes and the window closes)
    a._ask = lambda title, msg, parent=None: (asked.append(msg), shown.append((_bar_text(a), list(trays[0].items))))
    a._update_download = lambda rel, asset, progress: tmp_path / asset.name
    a._update_install = lambda plan, file, version: installed.append((file.name, version)) or "installed"
    a.install_update()
    _wait(root, lambda: a.closed)
    assert rechecks == [True]  # a real check, not the remembered answer
    assert "Install clai-reopen 9.1.0?" in asked[0]
    bar, items = shown[0]
    assert "9.1.0" in bar and (tray_mod.UPDATE, "Update to 9.1.0…") in items
    assert installed == [("clai-reopen-9.1.0-windows-x64.zip", "9.1.0")]


def test_install_keeps_the_offer_when_github_has_nothing_newer(root, dirs, monkeypatch, tmp_path):
    _portable_plan(monkeypatch)
    a, _ = _app(root)
    a.on_update_found(_release("9.0.0"))
    a._update_checker = lambda force, max_age=None: _release("9.0.0")
    asked = []
    a._ask = lambda title, msg, parent=None: asked.append(msg) or False
    a.install_update()
    assert "Checking…" in _bar_text(a) and not a.update_install_btn.enabled
    _wait(root, lambda: asked)
    assert "Install clai-reopen 9.0.0?" in asked[0]
    assert not a._updating and a.update_install_btn.enabled and "You have" in _bar_text(a)
    a.quit()


def test_the_windows_installer_takes_over_from_the_app(root, dirs, monkeypatch, tmp_path):
    _portable_plan(monkeypatch)
    a, _ = _app(root)
    a.on_update_found(_release())
    a._ask = lambda *args, **kw: True
    a._update_download = lambda rel, asset, progress: tmp_path / "x.msi"
    a._update_install = lambda plan, file, version: "started"
    a.install_update()
    _wait(root, lambda: "installer is running" in _bar_text(a))
    assert not a.closed  # the installer closes it when it replaces the files
    assert not a.update_install_btn.enabled
    a.quit()


def test_a_failed_install_says_why_and_keeps_the_current_version(root, dirs, monkeypatch, tmp_path):
    from tkinter import messagebox

    from clai_reopen import update

    _portable_plan(monkeypatch)
    errors = []
    monkeypatch.setattr(messagebox, "showerror", lambda title, msg, parent=None: errors.append(msg))
    a, _ = _app(root)
    a.on_update_found(_release())
    a._ask = lambda *args, **kw: True

    def fail(rel, asset, progress):
        raise update.UpdateError("The download doesn't match its published SHA-256 checksum")

    a._update_download = fail
    a.install_update()
    _wait(root, lambda: errors)
    assert "checksum" in errors[0] and not a.closed and a.update_install_btn.enabled
    declined = []
    a._ask = lambda *args, **kw: declined.append(1) and False  # declined: nothing happens
    a.install_update()
    _wait(root, lambda: declined)
    assert not a._updating
    a.quit()


def test_update_from_the_tray_menu_opens_the_window_and_asks(root, dirs, monkeypatch):
    a, trays = _app(root, resident=True)
    a.hide()
    a.on_update_found(_release())
    calls = []
    a.install_update = lambda: calls.append("install")
    trays[0].on_event(tray_mod.UPDATE)
    _wait(root, lambda: calls)
    assert not a.hidden_to_tray
    a.quit()


def test_the_background_check_runs_only_when_switched_on(root, dirs):
    from clai_reopen.gui import app as app_mod
    from clai_reopen.gui.demo import demo_scans

    asked = []

    def checker(force, max_age=None):
        asked.append((force, max_age))
        return _release()

    a = app_mod.App(root, theme="light", scanner=lambda p: demo_scans(), update_checker=checker)
    a._update_tick()
    _wait(root, lambda: a.update_bar is not None)
    a._update_tick()
    _wait(root, lambda: len(asked) == 2)
    # not forced; the first since the start asks GitHub if the last check is over an hour old, later ones
    # if it is older than update.CHECK_INTERVAL_S
    assert asked == [(False, update.START_CHECK_AGE_S), (False, None)]
    a.quit()
    config.save({**config.load(), "update_check": False})
    root2 = tk.Tk()
    root2.withdraw()
    try:
        b = app_mod.App(root2, theme="light", scanner=lambda p: demo_scans(), update_checker=checker)
        b._update_tick()
        root2.update()
        assert len(asked) == 2 and b.update_bar is None
        b.quit()
    finally:
        try:
            root2.destroy()
        except tk.TclError:
            pass


def test_settings_check_now(root, dirs):
    from clai_reopen import update
    from clai_reopen.gui.settings import SettingsDialog

    a, _ = _app(root)
    found = []
    d = SettingsDialog(root, a.t, [], checker=lambda force: _release(), on_update=found.append)
    about = d.pages[[name for name, _build in d.PAGES].index("About")]
    for w in (d.c_update, d.check_btn, d.check_label):  # on the About tab, next to the version
        while w.master is not None and w.master is not about:
            w = w.master
        assert w.master is about
    d.check_now()
    _wait(root, lambda: "9.0.0" in d.check_label.cget("text"))
    assert found and found[0].version == "9.0.0"
    d.checker = lambda force: None
    d.check_now()
    _wait(root, lambda: "latest version" in d.check_label.cget("text"))

    def fail(force):
        raise update.UpdateError("Couldn't reach GitHub: offline")

    d.checker = fail
    d.check_now()
    _wait(root, lambda: "offline" in d.check_label.cget("text"))
    for i in range(len(d.pages)):  # every tab opens
        d.show_page(i)
        assert d.tabs.selected == i
    d.destroy()
    a.quit()
