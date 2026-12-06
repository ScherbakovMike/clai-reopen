"""macOS: a menu bar icon (NSStatusItem) through the Objective-C runtime, with ctypes (no PyObjC).

Everything here runs on the main thread, where Tk runs the Cocoa event loop. A click on the icon opens
its menu (the macOS convention for menu bar icons); the menu's actions only queue events, never call
into Tk from inside Cocoa. While the window is hidden in the menu bar, the Dock icon goes away too
(NSApplicationActivationPolicyAccessory) and comes back with the window.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from clai_reopen.tray import MenuItem

assert sys.platform == "darwin"  # tells type checkers too

log = logging.getLogger(__name__)

_objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc") or "/usr/lib/libobjc.A.dylib")
ctypes.cdll.LoadLibrary("/System/Library/Frameworks/AppKit.framework/AppKit")  # NSStatusBar & co.
_objc.objc_getClass.restype, _objc.objc_getClass.argtypes = ctypes.c_void_p, [ctypes.c_char_p]
_objc.sel_registerName.restype, _objc.sel_registerName.argtypes = ctypes.c_void_p, [ctypes.c_char_p]
_objc.objc_allocateClassPair.restype = ctypes.c_void_p
_objc.objc_allocateClassPair.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_size_t]
_objc.objc_registerClassPair.restype, _objc.objc_registerClassPair.argtypes = None, [ctypes.c_void_p]
_objc.class_addMethod.restype = ctypes.c_bool
_objc.class_addMethod.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p]
_MSGSEND: int = ctypes.cast(_objc.objc_msgSend, ctypes.c_void_p).value or 0
_protos: dict[tuple, Callable] = {}

NSVariableStatusItemLength = -1.0
ActivationPolicyRegular, ActivationPolicyAccessory = 0, 1
ICON_POINTS = 18.0  # the usual menu bar icon size


class NSSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


def cls(name: str) -> int:
    return _objc.objc_getClass(name.encode())


def sel(name: str) -> int:
    return _objc.sel_registerName(name.encode())


def send(obj, selector: str, *args, restype: Any = ctypes.c_void_p, argtypes: tuple = ()) -> Any:
    """[obj selector:args...], called through objc_msgSend cast to the exact prototype (required on arm64)."""
    key = (restype, argtypes)
    fn = _protos.get(key)
    if fn is None:
        fn = _protos[key] = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *argtypes)(_MSGSEND)
    return fn(obj, sel(selector), *args)


def nsstring(s: str) -> int:
    """An NSString we own (+1): never autoreleased under us, outside of any pool."""
    return send(send(cls("NSString"), "alloc"), "initWithUTF8String:", s.encode(), argtypes=(ctypes.c_char_p,))


# the menu items' target: one Objective-C class with one action, made once per process
_ACTION = "claiReopenTrayItem:"
_IMP = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
_targets: dict[int, MacTray] = {}
_target_class: int | None = None


def _action(target, _cmd, sender):
    tray = _targets.get(target or 0)
    if tray is not None:
        try:
            tray._fire(int(send(sender, "tag", restype=ctypes.c_long)))
        except Exception:  # an exception must never unwind through Cocoa
            log.exception("menu bar action failed")


_action_imp = _IMP(_action)


def _target_cls() -> int:
    global _target_class
    if _target_class is not None:
        return _target_class
    c = _objc.objc_allocateClassPair(cls("NSObject"), b"ClaiReopenTrayTarget", 0)
    if not c:  # already registered (e.g. by an earlier copy of this module)
        c = cls("ClaiReopenTrayTarget")
    else:
        _objc.class_addMethod(c, sel(_ACTION), ctypes.cast(_action_imp, ctypes.c_void_p), b"v@:@")
        _objc.objc_registerClassPair(c)
    _target_class = c
    return c


class MacTray:
    def __init__(self, icon: Path, title: str, items: list[MenuItem], on_event: Callable[[str], None]):
        self.items, self.on_event = items, on_event
        self.app = send(cls("NSApplication"), "sharedApplication")
        self.bar = send(cls("NSStatusBar"), "systemStatusBar")
        item = send(self.bar, "statusItemWithLength:", NSVariableStatusItemLength, argtypes=(ctypes.c_double,))
        if not item:
            raise OSError("the menu bar refused a status item")
        self.item = send(item, "retain")
        button = send(self.item, "button")
        img = send(send(cls("NSImage"), "alloc"), "initWithContentsOfFile:", nsstring(str(icon)),
                   argtypes=(ctypes.c_void_p,))
        if img:  # the .ico holds 16-256 px: AppKit draws the best one at 18 pt (36 px on Retina)
            send(img, "setSize:", NSSize(ICON_POINTS, ICON_POINTS), restype=None, argtypes=(NSSize,))
            send(button, "setImage:", img, restype=None, argtypes=(ctypes.c_void_p,))
        else:
            send(button, "setTitle:", nsstring(title), restype=None, argtypes=(ctypes.c_void_p,))
        send(button, "setToolTip:", nsstring(title), restype=None, argtypes=(ctypes.c_void_p,))

        self.target = send(send(_target_cls(), "alloc"), "init")
        _targets[self.target] = self
        self.menu = self._build_menu(items)
        send(self.item, "setMenu:", self.menu, restype=None, argtypes=(ctypes.c_void_p,))
        self._accessory = False

    def _build_menu(self, items: list[MenuItem]) -> int:
        menu = send(send(cls("NSMenu"), "alloc"), "init")
        for i, it in enumerate(items):
            if it is None:
                mi = send(cls("NSMenuItem"), "separatorItem")
            else:
                mi = send(send(cls("NSMenuItem"), "alloc"), "initWithTitle:action:keyEquivalent:", nsstring(it[1]),
                          sel(_ACTION), nsstring(""), argtypes=(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p))
                send(mi, "setTarget:", self.target, restype=None, argtypes=(ctypes.c_void_p,))
                send(mi, "setTag:", i, restype=None, argtypes=(ctypes.c_long,))
            send(menu, "addItem:", mi, restype=None, argtypes=(ctypes.c_void_p,))
        return menu

    # -- Tray ---------------------------------------------------------------------------------------
    @property
    def visible(self) -> bool:
        return self.item is not None

    def notify(self, title: str, text: str) -> None:
        pass  # the icon itself is the hint on macOS: it sits in the menu bar, next to the clock

    def set_items(self, items: list[MenuItem]) -> None:
        """On the main (Tk) thread, like everything here."""
        if self.item is None:
            return
        old, self.items = self.menu, items
        self.menu = self._build_menu(items)
        send(self.item, "setMenu:", self.menu, restype=None, argtypes=(ctypes.c_void_p,))
        send(old, "release", restype=None)

    def _policy(self, accessory: bool) -> None:
        self._accessory = accessory
        send(self.app, "setActivationPolicy:", ActivationPolicyAccessory if accessory else ActivationPolicyRegular,
             restype=ctypes.c_bool, argtypes=(ctypes.c_long,))

    def before_show(self) -> None:
        if self._accessory:
            self._policy(False)
        send(self.app, "activateIgnoringOtherApps:", True, restype=None, argtypes=(ctypes.c_bool,))

    def after_hide(self) -> None:
        self._policy(True)

    def stop(self) -> None:
        if self.item is None:
            return
        send(self.bar, "removeStatusItem:", self.item, restype=None, argtypes=(ctypes.c_void_p,))
        send(self.item, "release", restype=None)
        self.item = None
        _targets.pop(self.target, None)
        if self._accessory:  # never leave the app with neither a Dock icon nor a menu bar icon
            self._policy(False)

    def _fire(self, index: int) -> None:
        if 0 <= index < len(self.items):
            it = self.items[index]
            if it:
                self.on_event(it[0])

    # for tests: what a click on a menu item does
    def click(self, index: int) -> None:
        send(self.menu, "performActionForItemAtIndex:", index, restype=None, argtypes=(ctypes.c_long,))
