"""Whether the window manager has minimized a window, on X11 (and XWayland, where Tk runs on Wayland).

GNOME's window manager keeps a minimized window mapped, for its live previews: Tk then gets no <Unmap>,
and `wm state` still says "normal". So the window would neither go into the tray when minimized, nor come
back when asked to: `deiconify` of a window Tk thinks is normal does nothing. The window manager does
say it, in the EWMH state of the window's frame: _NET_WM_STATE_HIDDEN. Tk has no command to read a
window property, so this reads it through libX11 (which Tk itself is linked against) on a connection of
its own.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import sys

log = logging.getLogger(__name__)

XA_ATOM = 4
_ERROR_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)


class WindowState:
    """One X connection, used on the Tk thread only."""

    def __init__(self):
        lib = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
        lib.XOpenDisplay.restype = ctypes.c_void_p
        lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        lib.XInternAtom.restype = ctypes.c_ulong
        lib.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
        lib.XGetWindowProperty.restype = ctypes.c_int
        lib.XGetWindowProperty.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_long, ctypes.c_long, ctypes.c_int,
            ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte))]
        lib.XFree.argtypes = [ctypes.c_void_p]
        lib.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.XSetErrorHandler.restype = ctypes.c_void_p
        lib.XSetErrorHandler.argtypes = [ctypes.c_void_p]
        lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
        lib.XQueryTree.restype = ctypes.c_int
        lib.XQueryTree.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)), ctypes.POINTER(ctypes.c_uint)]
        self.lib = lib
        self.dpy = lib.XOpenDisplay(None)
        if not self.dpy:
            raise OSError("cannot open the X display")
        self.net_wm_state = lib.XInternAtom(self.dpy, b"_NET_WM_STATE", 0)
        self.hidden_atom = lib.XInternAtom(self.dpy, b"_NET_WM_STATE_HIDDEN", 0)
        self._failed = False
        # Xlib's default error handler ends the process; Tk's passes errors on other connections to it
        self._on_error = _ERROR_HANDLER(self._error)

    def _error(self, _dpy, _event) -> int:
        self._failed = True
        return 0

    def hidden(self, window: int) -> bool:
        """The window manager shows the top-level window that contains this X window as minimized. The
        state is on the window the window manager manages: Tk's wrapper, under any decoration frame, so
        this looks from `window` up to the root."""
        lib = self.lib
        self._failed = False
        # only around these calls: an error (a window that is already gone) arrives within them, as they
        # wait for their replies, and the Tk thread makes no other X calls meanwhile
        previous = lib.XSetErrorHandler(ctypes.cast(self._on_error, ctypes.c_void_p))
        try:
            for _ in range(6):
                if not window or self._failed:
                    return False
                if self._has_hidden(window):
                    return True
                window = self._parent(window)
            return False
        finally:
            lib.XSync(self.dpy, 0)
            lib.XSetErrorHandler(previous)

    def _has_hidden(self, window: int) -> bool:
        lib = self.lib
        typ, fmt = ctypes.c_ulong(), ctypes.c_int()
        count, after = ctypes.c_ulong(), ctypes.c_ulong()
        data = ctypes.POINTER(ctypes.c_ubyte)()
        rc = lib.XGetWindowProperty(self.dpy, window, self.net_wm_state, 0, 32, 0, XA_ATOM, ctypes.byref(typ),
                                    ctypes.byref(fmt), ctypes.byref(count), ctypes.byref(after),
                                    ctypes.byref(data))
        if not data:
            return False
        try:
            if rc != 0 or self._failed or fmt.value != 32:
                return False
            atoms = ctypes.cast(data, ctypes.POINTER(ctypes.c_ulong))  # Xlib returns format 32 as longs
            return any(atoms[i] == self.hidden_atom for i in range(count.value))
        finally:
            lib.XFree(data)

    def _parent(self, window: int) -> int:
        """0 at the root."""
        lib = self.lib
        root, parent = ctypes.c_ulong(), ctypes.c_ulong()
        children, n = ctypes.POINTER(ctypes.c_ulong)(), ctypes.c_uint()
        if not lib.XQueryTree(self.dpy, window, ctypes.byref(root), ctypes.byref(parent), ctypes.byref(children),
                              ctypes.byref(n)) or self._failed:
            return 0
        if children:
            lib.XFree(children)
        return 0 if parent.value == root.value else parent.value

    def close(self) -> None:
        if self.dpy:
            self.lib.XCloseDisplay(self.dpy)
            self.dpy = None


def open_state() -> WindowState | None:
    """None where there is nothing to ask: Windows, macOS, or no libX11."""
    if sys.platform in ("win32", "darwin"):
        return None
    try:
        return WindowState()
    except (OSError, AttributeError) as exc:
        log.info("cannot read window states from X (%s): minimizing relies on Tk's own events", exc)
        return None
