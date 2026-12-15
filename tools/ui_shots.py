"""Dev tool (Windows): render the window in demo mode in several states and save PNG screenshots.

    python tools/ui_shots.py OUT_DIR [scenario ...]

Each scenario: theme, view, size (logical px), optional focused row, search text, banners. The window's
language follows $CLAI_REOPEN_LANGUAGE (e.g. ru, ja), like the app.
"""

from __future__ import annotations

import ctypes
import sys
import time
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from capture_window import capture  # noqa: E402

from clai_reopen.gui.app import App, _dpi_aware  # noqa: E402

SCENARIOS = {
    # the README hero: tall enough for both the Windows and the WSL group
    "hero-light": dict(theme="light", view=0, size=(1120, 1010)),
    "hero-dark": dict(theme="dark", view=0, size=(1120, 1010)),
    "before-light-wide": dict(theme="light", view=0, size=(1120, 780), focus=0),
    "before-light-medium": dict(theme="light", view=0, size=(860, 700)),
    "before-light-narrow": dict(theme="light", view=0, size=(560, 760), focus=1),
    "before-dark-wide": dict(theme="dark", view=0, size=(1120, 780)),
    "all-dark-wide": dict(theme="dark", view=1, size=(1120, 780)),
    "all-light-medium": dict(theme="light", view=1, size=(900, 720), query="ci"),
    "all-dark-narrow": dict(theme="dark", view=1, size=(560, 760)),
    "settings-light": dict(theme="light", view=0, size=(1120, 780), settings=True),
    "settings-dark": dict(theme="dark", view=0, size=(1120, 780), settings=True),
    "backups-light": dict(theme="light", view=2, size=(1120, 780)),
    "backups-dark-narrow": dict(theme="dark", view=2, size=(560, 760)),
    "settings-backup-light": dict(theme="light", view=0, size=(1120, 780), settings=True, settings_page="backup"),
    "settings-backup-dark": dict(theme="dark", view=0, size=(1120, 780), settings=True, settings_page="backup"),
    "offer-light": dict(theme="light", view=0, size=(1120, 780), offer=True),
    "offer-dark-narrow": dict(theme="dark", view=0, size=(560, 760), offer=True),
    # every banner at once: the longest texts of the window (other languages need the room most)
    "bars-light": dict(theme="light", view=0, size=(1120, 900), offer=True, bars=True),
    "bars-light-medium": dict(theme="light", view=0, size=(860, 900), offer=True, bars=True),
}


def show_startup_offer(app: App) -> None:
    """Demo mode never offers startup at sign-in (it must not touch the real settings): show it anyway."""
    from clai_reopen import autostart

    real = autostart.is_enabled
    autostart.is_enabled = lambda: False
    app.demo = False
    app.cfg.pop("startup_offer_dismissed", None)
    try:
        app._offer_startup()
    finally:
        app.demo = True
        autostart.is_enabled = real


def show_bars(app: App) -> None:
    """The update offer (this copy can't update itself, so its longest hint) and the retention question."""
    from types import SimpleNamespace

    from clai_reopen import update

    app.update_release = update.Release(version="9.9.9", tag="v9.9.9", page="https://example.invalid/")
    app._show_update_bar()
    app.on_retention([SimpleNamespace(days=30)])


def shoot(name: str, spec: dict, out: Path) -> Path:
    root = tk.Tk(className="clai-reopen")
    app = App(root, demo=True, theme=spec["theme"], view=spec["view"])
    for _ in range(200):
        root.update()
        if not app.scanning and app.scans:
            break
        time.sleep(0.02)
    if spec.get("offer"):
        show_startup_offer(app)
    if spec.get("bars"):
        show_bars(app)
    w, h = (int(v * app.t.scale) for v in spec["size"])
    root.geometry(f"{w}x{h}+40+40")
    for _ in range(10):
        root.update()
        time.sleep(0.03)
    if spec.get("query"):
        app.search._focus_in(None)
        app.search.var.set(spec["query"])
    if spec.get("focus") is not None:
        rows = app.list.rows()
        if rows:
            app.list.focused = rows[min(spec["focus"], len(rows) - 1)].key
            app.list.redraw()
    for _ in range(10):
        root.update()
        time.sleep(0.03)
    target = root
    if spec.get("settings"):
        app.open_settings(page=spec.get("settings_page"))
        for _ in range(15):
            root.update()
            time.sleep(0.03)
        target = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
    hwnd = ctypes.windll.user32.GetParent(target.winfo_id())
    path = out / f"{name}.png"
    capture(hwnd, str(path))
    app.close()
    return path


def main() -> int:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    names = sys.argv[2:] or list(SCENARIOS)
    _dpi_aware()
    for n in names:
        print(shoot(n, SCENARIOS[n], out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
