"""The Linux tray icon against a real D-Bus daemon: a stand-in panel (StatusNotifierWatcher) and gdbus,
GLib's own D-Bus client, as an independent check of what we put on the bus."""

import queue
import shutil
import subprocess
import sys
import time

import pytest

from clai_reopen import tray as tray_mod

if not sys.platform.startswith("linux") or not (shutil.which("dbus-daemon") and shutil.which("gdbus")):
    pytest.skip("needs Linux with dbus-daemon and gdbus", allow_module_level=True)

from clai_reopen.tray import dbus  # noqa: E402


@pytest.fixture
def session_bus(monkeypatch):
    p = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"], stdout=subprocess.PIPE,
                         text=True)
    try:
        assert p.stdout is not None
        addr = p.stdout.readline().strip()
        monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", addr)
        yield addr
    finally:
        p.terminate()
        p.wait(5)


# D-Bus round trips are quick, but a busy CI runner can stall one for seconds: wait long enough that only
# a real failure fails (a passing test doesn't wait any longer)
WAIT = 10


class Panel:
    """What a desktop's tray host does: own the watcher name and accept registrations."""

    def __init__(self):
        self.bus = dbus.Bus()
        self.items: queue.Queue = queue.Queue()
        self.bus.export("/StatusNotifierWatcher", self._handle)
        self.bus.call(dbus.BUS_NAME, dbus.BUS_PATH, dbus.BUS_IFACE, "RequestName", "su",
                      ("org.kde.StatusNotifierWatcher", 4))

    def _handle(self, msg):
        if msg.member == "RegisterStatusNotifierItem":
            self.items.put(msg.body[0])
            return None
        raise dbus.DBusError("org.freedesktop.DBus.Error.UnknownMethod", msg.member)


def gdbus(*args: str) -> str:
    r = subprocess.run(["gdbus", *args], capture_output=True, text=True, timeout=15)
    assert r.returncode == 0, r.stderr
    return r.stdout


def _tray(events):
    t = tray_mod.create("clai-reopen", events.put)
    assert t is not None and type(t).__name__ == "SniTray"
    return t


def test_icon_registers_with_the_panel_and_gdbus_reads_it(session_bus):
    panel = Panel()
    events: queue.Queue = queue.Queue()
    t = _tray(events)
    try:
        assert t.visible
        assert panel.items.get(timeout=WAIT) == t.name
        props = gdbus("call", "--session", "--dest", t.name, "--object-path", "/StatusNotifierItem", "--method",
                      "org.freedesktop.DBus.Properties.GetAll", "org.kde.StatusNotifierItem")
        assert "'Title': <'clai-reopen'>" in props and "'Status': <'Active'>" in props
        assert "'Menu': <objectpath '/MenuBar'>" in props and "'ItemIsMenu': <false>" in props
        for size in (16, 24, 32, 64):  # the app icon at every small size
            assert f"({size}, {size}, " in props
        intro = gdbus("introspect", "--session", "--dest", t.name, "--object-path", "/StatusNotifierItem")
        assert "interface org.kde.StatusNotifierItem" in intro and "Activate(" in intro
        intro = gdbus("introspect", "--session", "--dest", t.name, "--object-path", "/MenuBar")
        assert "interface com.canonical.dbusmenu" in intro and "GetLayout(" in intro
    finally:
        t.stop()


def test_click_and_menu_send_events(session_bus):
    Panel()
    events: queue.Queue = queue.Queue()
    t = _tray(events)
    item = ["call", "--session", "--dest", t.name, "--object-path"]
    try:
        gdbus(*item, "/StatusNotifierItem", "--method", "org.kde.StatusNotifierItem.Activate", "10", "10")
        assert events.get(timeout=WAIT) == tray_mod.OPEN
        layout = gdbus(*item, "/MenuBar", "--method", "com.canonical.dbusmenu.GetLayout", "--", "0", "-1", "[]")
        assert "'Open clai-reopen'" in layout and "'separator'" in layout and "'Quit clai-reopen'" in layout
        assert "'children-display': <'submenu'>" in layout
        assert gdbus(*item, "/MenuBar", "--method", "com.canonical.dbusmenu.AboutToShow", "0").strip() == "(false,)"
        gdbus(*item, "/MenuBar", "--method", "com.canonical.dbusmenu.Event", "3", "clicked", "<int32 0>", "0")
        assert events.get(timeout=WAIT) == tray_mod.QUIT
        gdbus(*item, "/MenuBar", "--method", "com.canonical.dbusmenu.Event", "1", "hovered", "<int32 0>", "0")
        gdbus(*item, "/MenuBar", "--method", "com.canonical.dbusmenu.EventGroup",
              "[(1, 'clicked', <int32 0>, uint32 0)]")
        assert events.get(timeout=WAIT) == tray_mod.OPEN
        assert events.empty()  # hovering does nothing
        r = subprocess.run(["gdbus", *item, "/StatusNotifierItem", "--method", "org.kde.StatusNotifierItem.Nope"],
                           capture_output=True, text=True, timeout=15)
        assert r.returncode != 0 and "UnknownMethod" in r.stderr  # an error reply, and the icon lives on
        gdbus(*item, "/StatusNotifierItem", "--method", "org.kde.StatusNotifierItem.SecondaryActivate", "0", "0")
        assert events.get(timeout=WAIT) == tray_mod.OPEN
    finally:
        t.stop()


def test_icon_appears_when_the_panel_starts_later(session_bus):
    t = _tray(queue.Queue())
    try:
        assert not t.visible  # no panel yet: the window must not hide into a tray nobody shows
        panel = Panel()
        assert panel.items.get(timeout=WAIT) == t.name
        for _ in range(int(WAIT / 0.02)):
            if t.visible:
                break
            time.sleep(0.02)
        assert t.visible
    finally:
        t.stop()


def test_stopping_removes_the_icon(session_bus):
    Panel()
    t = _tray(queue.Queue())
    name = t.name
    t.stop()
    assert not t.visible
    names = gdbus("call", "--session", "--dest", "org.freedesktop.DBus", "--object-path", "/org/freedesktop/DBus",
                  "--method", "org.freedesktop.DBus.ListNames")
    assert name not in names


def test_no_session_bus_means_no_tray(monkeypatch, tmp_path):
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={tmp_path}/no-bus")
    assert tray_mod.create("clai-reopen", lambda e: None) is None


class Notifications:
    """A desktop's notification server: records Notify calls and can report a click on one."""

    def __init__(self):
        self.bus = dbus.Bus()
        self.calls: queue.Queue = queue.Queue()
        self.bus.export("/org/freedesktop/Notifications", self._handle)
        self.bus.call(dbus.BUS_NAME, dbus.BUS_PATH, dbus.BUS_IFACE, "RequestName", "su",
                      ("org.freedesktop.Notifications", 4))

    def _handle(self, msg):
        if msg.member == "Notify":
            self.calls.put(msg.body)
            return "u", (7,)
        raise dbus.DBusError("org.freedesktop.DBus.Error.UnknownMethod", msg.member)

    def click(self, note_id: int):
        self.bus.emit("/org/freedesktop/Notifications", "org.freedesktop.Notifications", "ActionInvoked", "us",
                      (note_id, "default"))


def test_a_click_on_the_notification_opens_the_window(session_bus):
    Panel()
    server = Notifications()
    events: queue.Queue = queue.Queue()
    t = _tray(events)
    try:
        t.notify("clai-reopen 9.0.0 is available", "Click to see what's new and install it.")
        body = server.calls.get(timeout=WAIT)
        assert body[3] == "clai-reopen 9.0.0 is available" and body[5][0] == "default"
        for _ in range(100):  # the reply (our id) arrives on the reader thread
            if 7 in t._notes:
                break
            time.sleep(0.02)
        server.click(99)  # someone else's notification: not ours
        server.click(7)
        assert events.get(timeout=WAIT) == tray_mod.OPEN
        assert events.empty()
    finally:
        t.stop()


def test_the_menu_offers_an_update_once_one_is_found(session_bus):
    Panel()
    events: queue.Queue = queue.Queue()
    t = _tray(events)
    item = ["call", "--session", "--dest", t.name, "--object-path", "/MenuBar", "--method"]
    try:
        before = gdbus(*item, "com.canonical.dbusmenu.GetLayout", "--", "0", "-1", "[]")
        t.set_items(tray_mod.menu("clai-reopen", "Update to 9.0.0…"))
        after = gdbus(*item, "com.canonical.dbusmenu.GetLayout", "--", "0", "-1", "[]")
        assert "Update to 9.0.0" not in before and "'Update to 9.0.0…'" in after
        assert after.split(",")[0] != before.split(",")[0]  # a new layout revision: panels fetch it again
        gdbus(*item, "com.canonical.dbusmenu.Event", "2", "clicked", "<int32 0>", "0")
        assert events.get(timeout=WAIT) == tray_mod.UPDATE
    finally:
        t.stop()
