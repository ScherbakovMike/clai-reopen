"""An icon in the system tray (Windows notification area, macOS menu bar, Linux StatusNotifierItem).

Click it (or its first menu item) to open the window; its menu also has Quit, and "Update to X" while a
new version is waiting. Every backend talks to the
operating system directly (ctypes, or the D-Bus wire protocol on Linux): the app has no dependencies.

`create()` returns None when this system has no tray. A tray whose `visible` is False (the taskbar or panel
is not up yet, or the desktop shows no tray icons) may still become visible later; until then the window
is not hidden into it, so it can never become unreachable.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from typing import Protocol

from clai_reopen.i18n import _

log = logging.getLogger(__name__)

OPEN, QUIT, UPDATE, BACKUP = "open", "quit", "update", "backup"
MenuItem = tuple[str, str] | None  # (event, label), or None for a separator


class Tray(Protocol):
    @property
    def visible(self) -> bool: ...

    def notify(self, title: str, text: str) -> None:
        """A one-off notification from the icon (where the platform has them). Clicking it opens the window."""

    def set_items(self, items: list[MenuItem]) -> None:
        """Replace the menu (the first item stays what a click on the icon does)."""

    def before_show(self) -> None:
        """Called before the window is shown again (macOS: bring back the Dock icon)."""

    def after_hide(self) -> None:
        """Called after the window was hidden into the tray (macOS: hide the Dock icon)."""

    def stop(self) -> None:
        """Remove the icon. Safe to call twice."""


def menu(title: str, update: str | None = None, backup: bool = False) -> list[MenuItem]:
    """`update`: the label of the "install the new version" item, if one is waiting. `backup`: offer
    "Back up now" (a backup folder is set)."""
    # i18n: tray menu items; {app} is "clai-reopen"
    items: list[MenuItem] = [(OPEN, _("Open {app}").format(app=title))]
    if update:
        items.append((UPDATE, update))
    if backup:
        items.append((BACKUP, _("Back up now")))
    return [*items, None, (QUIT, _("Quit {app}").format(app=title))]


def create(title: str, on_event: Callable[[str], None]) -> Tray | None:
    """Show the icon. `on_event(OPEN | QUIT)` may be called on any thread: it must only queue the event.
    macOS: call this on the Tk (main) thread."""
    from clai_reopen.tray.icon import ico_path

    items = menu(title)
    try:
        if sys.platform == "win32":
            from clai_reopen.tray.win import WinTray

            return WinTray(ico_path(), title, items, on_event)
        if sys.platform == "darwin":
            from clai_reopen.tray.mac import MacTray

            return MacTray(ico_path(), title, items, on_event)
        if sys.platform.startswith("linux"):
            from clai_reopen.tray.sni import SniTray

            return SniTray(ico_path(), title, items, on_event)
    except Exception as exc:  # a tray is a convenience: never let it stop the window from opening
        log.warning("no tray icon: %s", exc, exc_info=log.isEnabledFor(logging.DEBUG))
    return None
