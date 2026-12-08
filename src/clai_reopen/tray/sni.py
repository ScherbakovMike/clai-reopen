"""Linux: the tray icon as a StatusNotifierItem, with its menu over com.canonical.dbusmenu.

That is what KDE Plasma, GNOME with the AppIndicator extension (Ubuntu ships it), XFCE, Cinnamon, MATE,
LXQt, Budgie and waybar show. The icon is registered with org.kde.StatusNotifierWatcher; if there is none
yet (the panel starts after us at sign-in), it is registered as soon as one appears. Closing the bus
connection removes the icon.
"""

from __future__ import annotations

import itertools
import logging
import os
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from clai_reopen.i18n import _
from clai_reopen.tray import MenuItem
from clai_reopen.tray.dbus import BUS_IFACE, BUS_NAME, BUS_PATH, Bus, DBusError, Message, Variant
from clai_reopen.tray.icon import argb32, ico_pngs, png_rgba

assert sys.platform != "win32"  # tells type checkers too

log = logging.getLogger(__name__)

WATCHER, WATCHER_PATH = "org.kde.StatusNotifierWatcher", "/StatusNotifierWatcher"
ITEM_IFACE, ITEM_PATH = "org.kde.StatusNotifierItem", "/StatusNotifierItem"
MENU_IFACE, MENU_PATH = "com.canonical.dbusmenu", "/MenuBar"
PROPS, INTROSPECT = "org.freedesktop.DBus.Properties", "org.freedesktop.DBus.Introspectable"
NOTIFY = "org.freedesktop.Notifications"
PIXMAP_SIZES = (16, 20, 24, 32, 48, 64)
MENU_REVISION = 1


def _xml(iface: str, members: str) -> str:
    return (f'<!DOCTYPE node PUBLIC "-//freedesktop//DTD D-BUS Object Introspection 1.0//EN" '
            f'"http://www.freedesktop.org/standards/dbus/1.0/introspect.dtd">\n<node>'
            f'<interface name="{iface}">{members}</interface>'
            f'<interface name="{PROPS}"><method name="Get"><arg type="s" direction="in"/><arg type="s" '
            f'direction="in"/><arg type="v" direction="out"/></method><method name="GetAll"><arg type="s" '
            f'direction="in"/><arg type="a{{sv}}" direction="out"/></method></interface>'
            f'<interface name="{INTROSPECT}"><method name="Introspect"><arg type="s" direction="out"/>'
            f'</method></interface></node>')


def _args(*types: str) -> str:
    return "".join(f'<arg type="{t}" direction="in"/>' for t in types)


ITEM_XML = _xml(ITEM_IFACE, "".join(
    [f'<property name="{n}" type="{t}" access="read"/>' for n, t in [
        ("Category", "s"), ("Id", "s"), ("Title", "s"), ("Status", "s"), ("WindowId", "i"),
        ("IconThemePath", "s"), ("IconName", "s"), ("IconPixmap", "a(iiay)"), ("OverlayIconName", "s"),
        ("OverlayIconPixmap", "a(iiay)"), ("AttentionIconName", "s"), ("AttentionIconPixmap", "a(iiay)"),
        ("AttentionMovieName", "s"), ("ToolTip", "(sa(iiay)ss)"), ("ItemIsMenu", "b"), ("Menu", "o")]]
    + [f'<method name="{m}">{_args("i", "i")}</method>' for m in ("ContextMenu", "Activate", "SecondaryActivate")]
    + [f'<method name="Scroll">{_args("i", "s")}</method>']
    + [f'<signal name="{s}"/>' for s in ("NewTitle", "NewIcon", "NewAttentionIcon", "NewOverlayIcon",
                                         "NewToolTip")]
    + ['<signal name="NewStatus"><arg type="s"/></signal>']))

MENU_XML = _xml(MENU_IFACE, "".join(
    [f'<property name="{n}" type="{t}" access="read"/>' for n, t in [
        ("Version", "u"), ("TextDirection", "s"), ("Status", "s"), ("IconThemePath", "as")]]
    + ['<method name="GetLayout">' + _args("i", "i", "as")
       + '<arg type="u" direction="out"/><arg type="(ia{sv}av)" direction="out"/></method>',
       '<method name="GetGroupProperties">' + _args("ai", "as")
       + '<arg type="a(ia{sv})" direction="out"/></method>',
       '<method name="GetProperty">' + _args("i", "s") + '<arg type="v" direction="out"/></method>',
       '<method name="Event">' + _args("i", "s", "v", "u") + '</method>',
       '<method name="EventGroup">' + _args("a(isvu)") + '<arg type="ai" direction="out"/></method>',
       '<method name="AboutToShow">' + _args("i") + '<arg type="b" direction="out"/></method>',
       '<method name="AboutToShowGroup">' + _args("ai")
       + '<arg type="ai" direction="out"/><arg type="ai" direction="out"/></method>',
       '<signal name="ItemsPropertiesUpdated"><arg type="a(ia{sv})"/><arg type="a(ias)"/></signal>',
       '<signal name="LayoutUpdated"><arg type="u"/><arg type="i"/></signal>']))


def _unknown(msg: Message) -> DBusError:
    return DBusError("org.freedesktop.DBus.Error.UnknownMethod", f"{msg.interface}.{msg.member}")


def _properties(msg: Message, iface: str, props: dict[str, Variant]) -> tuple[str, Any]:
    if msg.member == "Get":
        want_iface, name = msg.body
        if want_iface in (iface, "") and name in props:
            return "v", (props[name],)
        raise DBusError("org.freedesktop.DBus.Error.UnknownProperty", name)
    if msg.member == "GetAll":
        return "a{sv}", (props if msg.body[0] in (iface, "") else {},)
    if msg.member == "Set":
        raise DBusError("org.freedesktop.DBus.Error.PropertyReadOnly", "read-only")
    raise _unknown(msg)


class SniTray:
    _n = itertools.count(1)

    def __init__(self, icon: Path, title: str, items: list[MenuItem], on_event: Callable[[str], None],
                 bus: Bus | None = None):
        self.title, self.items, self.on_event = title, items, on_event
        pngs = ico_pngs(icon.read_bytes())
        self.pixmaps = [argb32(pngs[s]) for s in PIXMAP_SIZES if s in pngs]
        self._note_png = pngs.get(48) or pngs.get(64)
        self._revision = MENU_REVISION
        self._notes: set[int] = set()  # our notifications: clicking one opens the window
        self.bus = bus or Bus()
        self.name = f"org.kde.StatusNotifierItem-{os.getpid()}-{next(self._n)}"
        self._registered = False
        try:
            self.bus.call(BUS_NAME, BUS_PATH, BUS_IFACE, "RequestName", "su", (self.name, 4))
            self.bus.export(ITEM_PATH, self._item)
            self.bus.export(MENU_PATH, self._menu)
            self.bus.on_signal = self._signal
            self.bus.add_match(f"type='signal',sender='{BUS_NAME}',interface='{BUS_IFACE}',"
                               f"member='NameOwnerChanged',arg0='{WATCHER}'")
            self.bus.add_match(f"type='signal',interface='{NOTIFY}',member='ActionInvoked'")
        except Exception:
            self.bus.close()
            raise
        self._register()

    # -- Tray ---------------------------------------------------------------------------------------
    @property
    def visible(self) -> bool:
        return self._registered and not self.bus.closed

    def notify(self, title: str, text: str) -> None:
        threading.Thread(target=self._notify, args=(title, text), name="clai-reopen-notify", daemon=True).start()

    def set_items(self, items: list[MenuItem]) -> None:
        self.items = items
        self._revision += 1
        try:  # the panel asks for the new layout
            self.bus.emit(MENU_PATH, MENU_IFACE, "LayoutUpdated", "ui", (self._revision, 0))
        except OSError as exc:
            log.debug("menu update not sent: %s", exc)

    def before_show(self) -> None:
        pass

    def after_hide(self) -> None:
        pass

    def stop(self) -> None:
        self._registered = False
        if not self.bus.closed:
            self.bus.close()  # the watcher sees our name go and removes the icon

    # -- registration -------------------------------------------------------------------------------
    def _register(self) -> None:
        try:
            self.bus.call(WATCHER, WATCHER_PATH, WATCHER, "RegisterStatusNotifierItem", "s", (self.name,))
            self._registered = True
            log.debug("tray icon registered as %s", self.name)
        except DBusError as exc:
            self._registered = False
            log.info("no tray on this desktop yet (%s): the icon appears when one starts", exc.name)

    def _signal(self, msg: Message) -> None:
        if msg.member == "ActionInvoked" and msg.interface == NOTIFY and msg.body and msg.body[0] in self._notes:
            self._notes.discard(msg.body[0])
            self._fire(next((i for i, it in enumerate(self.items) if it), -1))
            return
        if msg.member == "NameOwnerChanged" and msg.body and msg.body[0] == WATCHER:
            if msg.body[2]:  # a (new) panel: register with it, off the reader thread
                threading.Thread(target=self._register, name="clai-reopen-tray-register", daemon=True).start()
            else:
                self._registered = False

    def _notify(self, title: str, text: str) -> None:
        hints: dict[str, Variant] = {}
        if self._note_png:
            w, h, rgba = png_rgba(self._note_png)
            hints["image-data"] = Variant("(iiibiiay)", (w, h, w * 4, True, 8, 4, rgba))
        try:
            # the "default" action is a click on the notification itself
            reply = self.bus.call(NOTIFY, "/org/freedesktop/Notifications", NOTIFY, "Notify", "susssasa{sv}i",
                                  (self.title, 0, "", title, text, ["default", _("Open {app}").format(app=self.title)],
                                   hints, -1))
            if reply:
                self._notes.add(int(reply[0]))
        except (DBusError, OSError) as exc:
            log.info("no notification: %s", exc)

    def _fire(self, index: int) -> None:
        if 0 <= index < len(self.items):
            item = self.items[index]
            if item:
                self.on_event(item[0])

    # -- org.kde.StatusNotifierItem -----------------------------------------------------------------
    def _item_props(self) -> dict[str, Variant]:
        none: list = []
        return {
            "Category": Variant("s", "ApplicationStatus"), "Id": Variant("s", self.title),
            "Title": Variant("s", self.title), "Status": Variant("s", "Active"), "WindowId": Variant("i", 0),
            "IconThemePath": Variant("s", ""), "IconName": Variant("s", ""),
            "IconPixmap": Variant("a(iiay)", self.pixmaps),
            "OverlayIconName": Variant("s", ""), "OverlayIconPixmap": Variant("a(iiay)", none),
            "AttentionIconName": Variant("s", ""), "AttentionIconPixmap": Variant("a(iiay)", none),
            "AttentionMovieName": Variant("s", ""),
            "ToolTip": Variant("(sa(iiay)ss)", ("", none, self.title, "")),
            "ItemIsMenu": Variant("b", False), "Menu": Variant("o", MENU_PATH),
        }

    def _item(self, msg: Message) -> tuple[str, Any] | None:
        if msg.interface == PROPS:
            return _properties(msg, ITEM_IFACE, self._item_props())
        if msg.interface == INTROSPECT and msg.member == "Introspect":
            return "s", (ITEM_XML,)
        if msg.interface in (ITEM_IFACE, ""):
            if msg.member in ("Activate", "SecondaryActivate"):
                self._fire(next((i for i, it in enumerate(self.items) if it), -1))
                return None
            if msg.member in ("ContextMenu", "Scroll", "ProvideXdgActivationToken"):
                return None  # the panel shows the dbusmenu itself
        raise _unknown(msg)

    # -- com.canonical.dbusmenu ---------------------------------------------------------------------
    def _menu_item_props(self, mid: int) -> dict[str, Variant]:
        if mid == 0:
            return {"children-display": Variant("s", "submenu")}
        item = self.items[mid - 1]
        if item is None:
            return {"type": Variant("s", "separator")}
        return {"label": Variant("s", item[1]), "enabled": Variant("b", True), "visible": Variant("b", True)}

    def _layout(self, mid: int, depth: int) -> tuple:
        kids = []
        if mid == 0 and depth != 0:
            kids = [Variant("(ia{sv}av)", self._layout(i, depth - 1)) for i in range(1, len(self.items) + 1)]
        return mid, self._menu_item_props(mid), kids

    def _menu(self, msg: Message) -> tuple[str, Any] | None:
        if msg.interface == PROPS:
            return _properties(msg, MENU_IFACE, {
                "Version": Variant("u", 3), "TextDirection": Variant("s", "ltr"),
                "Status": Variant("s", "normal"), "IconThemePath": Variant("as", [])})
        if msg.interface == INTROSPECT and msg.member == "Introspect":
            return "s", (MENU_XML,)
        if msg.interface not in (MENU_IFACE, ""):
            raise _unknown(msg)
        ids = range(len(self.items) + 1)
        m, body = msg.member, msg.body
        if m == "GetLayout":
            parent, depth = body[0], body[1]
            if parent not in ids:
                raise DBusError("org.freedesktop.DBus.Error.InvalidArgs", f"no menu item {parent}")
            return "u(ia{sv}av)", (self._revision, self._layout(parent, depth))
        if m == "GetGroupProperties":
            wanted = [i for i in body[0] if i in ids] if body[0] else list(ids)
            return "a(ia{sv})", ([(i, self._menu_item_props(i)) for i in wanted],)
        if m == "GetProperty":
            props = self._menu_item_props(body[0]) if body[0] in ids else {}
            if body[1] not in props:
                raise DBusError("org.freedesktop.DBus.Error.InvalidArgs", f"no property {body[1]}")
            return "v", (props[body[1]],)
        if m == "Event":
            if body[1] == "clicked":
                self._fire(body[0] - 1)
            return None
        if m == "EventGroup":
            for mid, event, _data, _ts in body[0]:
                if event == "clicked":
                    self._fire(mid - 1)
            return "ai", ([],)
        if m == "AboutToShow":
            return "b", (False,)
        if m == "AboutToShowGroup":
            return "aiai", ([], [])
        raise _unknown(msg)
