"""Windows: a notification-area icon (Shell_NotifyIconW) owned by a hidden window on its own thread.

The thread runs a plain Win32 message loop, so the icon answers even while Tk is busy. Clicks become
events through `on_event`; nothing here touches Tk. If the taskbar is not up yet (sign-in) or Explorer
restarts, the icon is added again when the shell broadcasts "TaskbarCreated".
"""

from __future__ import annotations

import ctypes
import itertools
import logging
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes as w
from pathlib import Path

from clai_reopen.tray import MenuItem

assert sys.platform == "win32"  # Windows only (tells type checkers too)

log = logging.getLogger(__name__)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

WM_NULL, WM_DESTROY, WM_CLOSE, WM_TIMER, WM_CONTEXTMENU = 0x0000, 0x0002, 0x0010, 0x0113, 0x007B
WM_USER, WM_APP = 0x0400, 0x8000
WM_TRAY = WM_APP + 1          # the icon's callback message
WM_BALLOON = WM_APP + 2       # notify() from another thread
NIN_SELECT, NIN_KEYSELECT, NIN_BALLOONUSERCLICK = WM_USER, WM_USER + 1, WM_USER + 5
NIM_ADD, NIM_MODIFY, NIM_DELETE, NIM_SETVERSION = 0, 1, 2, 4
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO, NIF_SHOWTIP = 0x01, 0x02, 0x04, 0x10, 0x80
NIIF_USER, NIIF_LARGE_ICON = 0x04, 0x20
NOTIFYICON_VERSION_4 = 4
IMAGE_ICON, LR_LOADFROMFILE = 1, 0x10
SM_CXICON, SM_CYICON, SM_CXSMICON, SM_CYSMICON, SM_MENUDROPALIGNMENT = 11, 12, 49, 50, 40
MF_STRING, MF_SEPARATOR = 0x0000, 0x0800
TPM_RIGHTALIGN, TPM_BOTTOMALIGN, TPM_RIGHTBUTTON, TPM_NONOTIFY, TPM_RETURNCMD = 0x08, 0x20, 0x02, 0x80, 0x100
MSGFLT_ALLOW = 1
RETRY_TIMER, RETRY_MS, RETRIES = 1, 2000, 30  # add the icon again for a minute if the shell refused it


class GUID(ctypes.Structure):
    _fields_ = [("Data1", w.DWORD), ("Data2", w.WORD), ("Data3", w.WORD), ("Data4", w.BYTE * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", w.DWORD), ("hWnd", w.HWND), ("uID", w.UINT), ("uFlags", w.UINT),
                ("uCallbackMessage", w.UINT), ("hIcon", w.HICON), ("szTip", w.WCHAR * 128),
                ("dwState", w.DWORD), ("dwStateMask", w.DWORD), ("szInfo", w.WCHAR * 256),
                ("uVersion", w.UINT), ("szInfoTitle", w.WCHAR * 64), ("dwInfoFlags", w.DWORD),
                ("guidItem", GUID), ("hBalloonIcon", w.HICON)]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", w.UINT), ("style", w.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", w.HINSTANCE), ("hIcon", w.HICON),
                ("hCursor", w.HANDLE), ("hbrBackground", w.HANDLE), ("lpszMenuName", w.LPCWSTR),
                ("lpszClassName", w.LPCWSTR), ("hIconSm", w.HICON)]


# own DLL objects with full prototypes: 64-bit handles must not be truncated, and other code's
# ctypes.windll.user32 settings stay untouched
user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
P = ctypes.POINTER
for dll, name, res, args in [
    (user32, "RegisterClassExW", w.ATOM, [P(WNDCLASSEXW)]),
    (user32, "UnregisterClassW", w.BOOL, [w.LPCWSTR, w.HINSTANCE]),
    (user32, "CreateWindowExW", w.HWND, [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int,
                                         ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]),
    (user32, "DestroyWindow", w.BOOL, [w.HWND]),
    (user32, "DefWindowProcW", LRESULT, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]),
    (user32, "GetMessageW", w.BOOL, [P(w.MSG), w.HWND, w.UINT, w.UINT]),
    (user32, "TranslateMessage", w.BOOL, [P(w.MSG)]),
    (user32, "DispatchMessageW", LRESULT, [P(w.MSG)]),
    (user32, "PostMessageW", w.BOOL, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]),
    (user32, "PostQuitMessage", None, [ctypes.c_int]),
    (user32, "RegisterWindowMessageW", w.UINT, [w.LPCWSTR]),
    (user32, "ChangeWindowMessageFilterEx", w.BOOL, [w.HWND, w.UINT, w.DWORD, w.LPVOID]),
    (user32, "LoadImageW", w.HANDLE, [w.HINSTANCE, w.LPCWSTR, w.UINT, ctypes.c_int, ctypes.c_int, w.UINT]),
    (user32, "DestroyIcon", w.BOOL, [w.HICON]),
    (user32, "GetSystemMetrics", ctypes.c_int, [ctypes.c_int]),
    (user32, "CreatePopupMenu", w.HMENU, []),
    (user32, "AppendMenuW", w.BOOL, [w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR]),
    (user32, "SetMenuDefaultItem", w.BOOL, [w.HMENU, w.UINT, w.UINT]),
    (user32, "TrackPopupMenuEx", w.BOOL, [w.HMENU, w.UINT, ctypes.c_int, ctypes.c_int, w.HWND, w.LPVOID]),
    (user32, "DestroyMenu", w.BOOL, [w.HMENU]),
    (user32, "SetForegroundWindow", w.BOOL, [w.HWND]),
    (user32, "GetCursorPos", w.BOOL, [P(w.POINT)]),
    (user32, "SetTimer", ctypes.c_size_t, [w.HWND, ctypes.c_size_t, w.UINT, w.LPVOID]),
    (user32, "KillTimer", w.BOOL, [w.HWND, ctypes.c_size_t]),
    (shell32, "Shell_NotifyIconW", w.BOOL, [w.DWORD, P(NOTIFYICONDATAW)]),
    (kernel32, "GetModuleHandleW", w.HMODULE, [w.LPCWSTR]),
]:
    fn = getattr(dll, name)
    fn.restype, fn.argtypes = res, args


def _signed16(v: int) -> int:
    return ctypes.c_short(v & 0xFFFF).value


class WinTray:
    _classes = itertools.count(1)

    def __init__(self, icon: Path, title: str, items: list[MenuItem], on_event: Callable[[str], None]):
        self.icon_file, self.title, self.items, self.on_event = str(icon), title, items, on_event
        self.hwnd = None
        self._added = False
        self._retries = 0
        self._balloon: tuple[str, str] | None = None
        self._ready = threading.Event()
        self._error: str | None = None
        self._small = self._large = None
        # registered before the window exists: its first messages already go through _proc
        self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
        self._thread = threading.Thread(target=self._run, name="clai-reopen-tray", daemon=True)
        self._thread.start()
        self._ready.wait(10)
        if not self.hwnd:
            raise OSError(self._error or "the tray window did not start")

    # -- Tray -----------------------------------------------------------------------------------------
    @property
    def visible(self) -> bool:
        return self._added

    def notify(self, title: str, text: str) -> None:
        self._balloon = (title, text)
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_BALLOON, 0, 0)

    def set_items(self, items: list[MenuItem]) -> None:
        self.items = items  # the menu is built when it opens

    def before_show(self) -> None:
        pass

    def after_hide(self) -> None:
        pass

    def stop(self) -> None:
        hwnd, self.hwnd = self.hwnd, None
        if hwnd:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            if threading.current_thread() is not self._thread:
                self._thread.join(5)

    # -- the tray thread ------------------------------------------------------------------------------
    def _run(self):
        hinst = kernel32.GetModuleHandleW(None)
        cls = f"clai-reopen-tray-{next(self._classes)}"
        self._proc_ref = WNDPROC(self._proc)  # kept alive for as long as the window exists
        wc = WNDCLASSEXW(cbSize=ctypes.sizeof(WNDCLASSEXW), lpfnWndProc=self._proc_ref, hInstance=hinst,
                         lpszClassName=cls)
        try:
            if not user32.RegisterClassExW(ctypes.byref(wc)):
                raise ctypes.WinError(ctypes.get_last_error())
            # a hidden top-level window, not a message-only one: those miss the TaskbarCreated broadcast
            hwnd = user32.CreateWindowExW(0, cls, self.title, 0, 0, 0, 0, 0, None, None, hinst, None)
            if not hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            user32.ChangeWindowMessageFilterEx(hwnd, self._taskbar_created, MSGFLT_ALLOW, None)
            self._small = self._load_icon(SM_CXSMICON, SM_CYSMICON)
            self._large = self._load_icon(SM_CXICON, SM_CYICON)
            self.hwnd = hwnd
            self._add(hwnd)
        except OSError as exc:
            self._error = str(exc)
            self._ready.set()
            return
        self._ready.set()
        msg = w.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        for h in (self._small, self._large):
            if h:
                user32.DestroyIcon(h)
        user32.UnregisterClassW(cls, hinst)

    def _load_icon(self, mx: int, my: int):
        """The app icon at this display's size for small (tray) or large (notification) icons; the .ico
        holds 16-256 px, so Windows picks a drawn size instead of scaling."""
        return user32.LoadImageW(None, self.icon_file, IMAGE_ICON, user32.GetSystemMetrics(mx),
                                 user32.GetSystemMetrics(my), LR_LOADFROMFILE)

    def _nid(self, hwnd, flags: int) -> NOTIFYICONDATAW:
        return NOTIFYICONDATAW(cbSize=ctypes.sizeof(NOTIFYICONDATAW), hWnd=hwnd, uID=1, uFlags=flags)

    def _add(self, hwnd) -> None:
        nid = self._nid(hwnd, NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP)
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self._small
        nid.szTip = self.title[:127]
        if shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
            nid.uVersion = NOTIFYICON_VERSION_4
            shell32.Shell_NotifyIconW(NIM_SETVERSION, ctypes.byref(nid))
            self._added = True
            self._retries = 0
            user32.KillTimer(hwnd, RETRY_TIMER)
            log.debug("tray icon added")
        elif self._retries < RETRIES:  # no taskbar yet (early at sign-in): try again shortly
            self._retries += 1
            user32.SetTimer(hwnd, RETRY_TIMER, RETRY_MS, None)

    def _show_balloon(self, hwnd) -> None:
        if not (self._balloon and self._added):
            return
        title, text = self._balloon
        self._balloon = None
        nid = self._nid(hwnd, NIF_INFO)
        nid.szInfoTitle, nid.szInfo = title[:63], text[:255]
        nid.dwInfoFlags = NIIF_USER | (NIIF_LARGE_ICON if self._large else 0)
        nid.hBalloonIcon = self._large or self._small
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    def _menu(self, hwnd, x: int, y: int) -> None:
        menu = user32.CreatePopupMenu()
        events: dict[int, str] = {}
        for i, item in enumerate(self.items, 1):
            if item is None:
                user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            else:
                events[i] = item[0]
                user32.AppendMenuW(menu, MF_STRING, i, item[1])
        if events:
            user32.SetMenuDefaultItem(menu, min(events), 0)  # bold: what a click on the icon does
        if not (x or y):
            pt = w.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            x, y = pt.x, pt.y
        align = TPM_RIGHTALIGN if user32.GetSystemMetrics(SM_MENUDROPALIGNMENT) else 0
        user32.SetForegroundWindow(hwnd)  # else the menu does not close when clicking elsewhere
        cmd = user32.TrackPopupMenuEx(menu, align | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON | TPM_NONOTIFY |
                                      TPM_RETURNCMD, x, y, hwnd, None)
        user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(menu)
        if cmd in events:
            self.on_event(events[cmd])

    def _proc(self, hwnd, msg, wp, lp):
        try:
            if msg == WM_TRAY:
                ev = lp & 0xFFFF
                if ev in (NIN_SELECT, NIN_KEYSELECT, NIN_BALLOONUSERCLICK):
                    first = next((it for it in self.items if it), None)
                    if first:
                        self.on_event(first[0])
                elif ev == WM_CONTEXTMENU:
                    self._menu(hwnd, _signed16(wp), _signed16(wp >> 16))
                return 0
            if msg == self._taskbar_created:  # Explorer (re)started: the old icon is gone
                self._added = False
                self._retries = 0
                self._add(hwnd)
                return 0
            if msg == WM_TIMER and wp == RETRY_TIMER:
                user32.KillTimer(hwnd, RETRY_TIMER)
                if not self._added:
                    self._add(hwnd)
                return 0
            if msg == WM_BALLOON:
                self._show_balloon(hwnd)
                return 0
            if msg == WM_CLOSE:
                if self._added:
                    shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid(hwnd, 0)))
                    self._added = False
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            log.exception("tray message %#x failed", msg)
        return user32.DefWindowProcW(hwnd, msg, wp, lp)
