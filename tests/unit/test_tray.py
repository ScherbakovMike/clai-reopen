"""The tray: icon pixels, the single-instance handoff, the window's tray behaviour (with a fake tray), and
the real Windows icon where a taskbar is available."""

import json
import queue
import sys
import time

import pytest

from clai_reopen import config, instance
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

    a = app_mod.App(root, theme="light", resident=resident, tray_factory=factory, autostart=autostart,
                    scanner=scanner, offer=offer)
    _wait(root, lambda: not a.scanning and (a.scans or scans == [] or a.closed))
    return a, trays


def _wait(root, cond):
    for _ in range(500):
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


def test_close_hides_the_agent_window_but_quits_a_plain_one(root, dirs):
    app, (tray,) = _app(root, resident=True)
    root.deiconify()
    _shown(root)
    app.close()
    assert not app.closed and app.hidden_to_tray and root.state() == "withdrawn"
    tray.on_event(tray_mod.QUIT)
    _wait(root, lambda: app.closed)
    assert app.stop_agent and tray.calls[-1] == "stop"


def test_close_quits_a_window_that_is_not_the_agent(root, dirs):
    app, (tray,) = _app(root, resident=False)
    app.close()
    assert app.closed and not app.stop_agent and tray.calls == ["stop"]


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
        t.after_hide()  # hidden into the menu bar: no Dock icon
        assert mac.send(t.app, "activationPolicy", restype=ctypes.c_long) == mac.ActivationPolicyAccessory
        t.before_show()
        assert mac.send(t.app, "activationPolicy", restype=ctypes.c_long) == mac.ActivationPolicyRegular
        t.after_hide()
    finally:
        t.stop()
    assert not t.visible  # and the Dock icon is back, so the app is never unreachable
    assert mac.send(t.app, "activationPolicy", restype=ctypes.c_long) == mac.ActivationPolicyRegular
