"""Colors, fonts and scaling for the window (light + dark), following the design canvas."""

from __future__ import annotations

import subprocess
import sys
import tkinter as tk
from dataclasses import dataclass
from tkinter import font as tkfont

LIGHT = {
    "window": "#FFFFFF", "chrome": "#F7F8FA", "border": "#E4E7EC", "divider": "#EEF0F3",
    "text": "#1B1F24", "text2": "#2A313B", "muted": "#5B6470", "faint": "#6B7480", "group": "#3D4550",
    "accent": "#2457D6", "accent_hover": "#1D47B3", "accent_press": "#173E9E", "on_accent": "#FFFFFF",
    "link": "#2457D6", "row_hover": "#F7F9FC", "row_focus": "#EEF3FF",
    "seg_bg": "#EEF0F3", "seg_on": "#FFFFFF", "seg_text": "#4A5260",
    "input_bg": "#FFFFFF", "input_border": "#D5DAE1",
    "btn_bg": "#FFFFFF", "btn_border": "#D5DAE1", "btn_hover": "#F3F5F8", "btn_text": "#2A313B",
    "disabled_bg": "#EEF0F3", "disabled_text": "#8A929D",
    "chip_bg": "#F1F3F5", "chip_fg": "#3D4550", "check_border": "#B8C0CB",
    "success": "#15803D", "warning": "#9A5B00", "error": "#B42318", "scroll": "#C9CFD7",
}
DARK = {
    "window": "#1A1D22", "chrome": "#15171B", "border": "#2C3138", "divider": "#252A30",
    "text": "#F2F4F7", "text2": "#DCE0E5", "muted": "#9BA3AE", "faint": "#8A929D", "group": "#AEB5BF",
    "accent": "#4C7DF0", "accent_hover": "#6A93F5", "accent_press": "#3A6AE0", "on_accent": "#FFFFFF",
    "link": "#8FB0FF", "row_hover": "#20242A", "row_focus": "#232A38",
    "seg_bg": "#121418", "seg_on": "#2A2F36", "seg_text": "#AEB5BF",
    "input_bg": "#121418", "input_border": "#343A42",
    "btn_bg": "#20242A", "btn_border": "#343A42", "btn_hover": "#272B32", "btn_text": "#E7EAEE",
    "disabled_bg": "#2A2F36", "disabled_text": "#8A929D",
    "chip_bg": "#252A30", "chip_fg": "#AEB5BF", "check_border": "#4A515B",
    "success": "#6EE7A0", "warning": "#FFC877", "error": "#FDA29B", "scroll": "#3A4048",
}
# status pill: (background, text, dot) per theme
PILLS = {
    "light": {
        "working": ("#FFF1DB", "#7A4300", "#D97706"),
        "open": ("#E8EFFF", "#1D3F99", "#2457D6"),
        "likely": ("#EEF0F3", "#3D4550", "#7C8592"),
        "recent": ("#F3F4F6", "#4A5260", "#A3ABB6"),
        "running": ("#E3F6EA", "#14532D", "#16A34A"),
        "reopened": ("#E3F6EA", "#14532D", "#16A34A"),
        "ended": ("#F3F4F6", "#4A5260", "#A3ABB6"),
    },
    "dark": {
        "working": ("#3A2A12", "#FFC877", "#F59E0B"),
        "open": ("#1B2A4D", "#B4C9FF", "#6E9BFF"),
        "likely": ("#262A30", "#C3C9D1", "#8A929D"),
        "recent": ("#23272D", "#AEB5BF", "#6B7480"),
        "running": ("#12321F", "#86E5A8", "#34C46B"),
        "reopened": ("#12321F", "#86E5A8", "#34C46B"),
        "ended": ("#262A30", "#B9C0C9", "#7B848F"),
    },
}
# agent tile: (monogram, background) per theme; white text. Letter monograms, not vendor logos.
AGENT_TILES = {
    "light": {"claude": ("CC", "#B4532F"), "codex": ("CX", "#2B3137"), "agy": ("AG", "#4F46E5")},
    "dark": {"claude": ("CC", "#C2603A"), "codex": ("CX", "#5B6573"), "agy": ("AG", "#6366F1")},
}
# environment badge: (background, text)
ENV_BADGES = {
    "light": {"windows": ("#E6EEFB", "#1E4FA8"), "wsl": ("#F4E9F8", "#6B2C83"),
              "linux": ("#E8F5EC", "#1E6B3A"), "macos": ("#EFEFF1", "#3D4550")},
    "dark": {"windows": ("#1F2A3A", "#A9C4F5"), "wsl": ("#2E2433", "#E0B8F0"),
             "linux": ("#1E3326", "#9FDDB4"), "macos": ("#2A2D33", "#C9CDD3")},
}

UI_FAMILIES = ["Segoe UI Variable Text", "Segoe UI", "SF Pro Text", "Helvetica Neue", "Inter", "Ubuntu",
               "Cantarell", "Noto Sans", "DejaVu Sans"]
SEMIBOLD_FAMILIES = ["Segoe UI Variable Text Semibold", "Segoe UI Semibold"]
MONO_FAMILIES = ["Cascadia Mono", "Consolas", "SF Mono", "Menlo", "Ubuntu Mono", "DejaVu Sans Mono", "Courier New"]


def os_prefers_dark() -> bool:
    try:
        if sys.platform == "win32":
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
                return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
        if sys.platform == "darwin":
            out = subprocess.run(["defaults", "read", "-g", "AppleInterfaceStyle"], capture_output=True, text=True,
                                 timeout=3).stdout
            return "dark" in out.lower()
        out = subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
                             capture_output=True, text=True, timeout=3).stdout
        return "dark" in out.lower()
    except (OSError, subprocess.SubprocessError, ImportError):
        return False


@dataclass
class Theme:
    name: str  # "light" | "dark"
    c: dict
    pills: dict
    envs: dict
    scale: float
    fonts: dict

    def px(self, v: float) -> int:
        return max(1, int(round(v * self.scale)))

    def pill(self, kind: str) -> tuple[str, str, str]:
        return self.pills.get(kind, self.pills["ended"])

    def env_badge(self, kind: str) -> tuple[str, str]:
        return self.envs.get(kind, self.envs["macos"])

    def agent_tile(self, tool: str) -> tuple[str, str]:
        return AGENT_TILES[self.name].get(tool, (tool[:2].upper(), "#5B6470"))


def _pick(available: set[str], candidates: list[str], fallback: str) -> str:
    for f in candidates:
        if f in available:
            return f
    return fallback


def build_theme(root: tk.Misc, preference: str = "auto") -> Theme:
    name = preference if preference in ("light", "dark") else ("dark" if os_prefers_dark() else "light")
    if sys.platform == "darwin":
        scale = 1.0  # Tk on macOS works in points; Retina is handled by the OS
    else:
        scale = max(1.0, root.winfo_fpixels("1i") / 96.0)
    available = set(tkfont.families(root))
    default_family = tkfont.nametofont("TkDefaultFont").actual("family")
    ui = _pick(available, UI_FAMILIES, default_family)
    semibold_family = _pick(available, SEMIBOLD_FAMILIES, "")
    mono = _pick(available, MONO_FAMILIES, "TkFixedFont")

    def f(size_px: float, weight: str = "normal", family: str | None = None) -> tkfont.Font:
        fam = family or ui
        if weight == "semibold":
            if semibold_family:
                fam, weight = semibold_family, "normal"
            else:
                weight = "bold"
        return tkfont.Font(root=root, family=fam, size=-int(round(size_px * scale)), weight=weight)

    fonts = {
        "h1": f(24, "bold"), "h1_compact": f(20, "bold"), "sub": f(14), "sub_compact": f(13),
        "title": f(15, "semibold"), "title_compact": f(14, "semibold"),
        "body": f(13), "body_bold": f(13, "semibold"), "small": f(12), "small_bold": f(12, "semibold"),
        "group": f(12, "bold"), "pill": f(12, "semibold"), "mono": f(12, family=mono),
        "mono_small": f(11.5, family=mono), "button": f(14, "semibold"), "button2": f(14),
        "button_small": f(13), "tab": f(13, "semibold"), "tab_off": f(13), "empty": f(18, "semibold"),
        "tile": f(10, "bold"), "tile_small": f(8.5, "bold"), "chip": f(12), "chip_on": f(12, "semibold"),
    }
    return Theme(name=name, c=dict(DARK if name == "dark" else LIGHT), pills=PILLS[name], envs=ENV_BADGES[name],
                 scale=scale, fonts=fonts)


def apply_window_chrome(root: tk.Tk, theme: Theme) -> None:
    """Window background, default fonts, and a dark title bar on Windows 10/11 when dark."""
    root.configure(bg=theme.c["window"])
    root.option_add("*Font", theme.fonts["body"])
    root.option_add("*Menu.background", theme.c["window"])
    root.option_add("*Menu.foreground", theme.c["text"])
    root.option_add("*Menu.activeBackground", theme.c["accent"])
    root.option_add("*Menu.activeForeground", theme.c["on_accent"])
    title_bar(root, theme)


def title_bar(window: tk.Misc, theme: Theme) -> None:
    """Dark title bar on Windows 10/11 when the theme is dark (no-op elsewhere)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        value = ctypes.c_int(1 if theme.name == "dark" else 0)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (new, old)
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value),
                                                          ctypes.sizeof(value)) == 0:
                break
    except (AttributeError, OSError):
        pass


def make_icon(root: tk.Misc, accent: str, size: int = 64) -> tk.PhotoImage:
    """App icon drawn in code: an accent rounded square with a white terminal prompt (>_)."""
    img = tk.PhotoImage(master=root, width=size, height=size)
    r = size * 0.22
    white = "#FFFFFF"

    def inside(x, y):
        cx = min(max(x, r), size - 1 - r)
        cy = min(max(y, r), size - 1 - r)
        return (x - cx) ** 2 + (y - cy) ** 2 <= r * r

    def seg_dist(px, py, ax, ay, bx, by):
        dx, dy = bx - ax, by - ay
        t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
        qx, qy = ax + t * dx, ay + t * dy
        return ((px - qx) ** 2 + (py - qy) ** 2) ** 0.5

    s = size / 24.0
    segs = [(5 * s, 7 * s, 11 * s, 12 * s), (11 * s, 12 * s, 5 * s, 17 * s), (13 * s, 18 * s, 19 * s, 18 * s)]
    w = 1.6 * s
    rows = []
    for y in range(size):
        row = []
        for x in range(size):
            if not inside(x, y):
                row.append("")
                continue
            on = any(seg_dist(x + 0.5, y + 0.5, *sg) <= w for sg in segs)
            row.append(white if on else accent)
        rows.append(row)
    for y, row in enumerate(rows):
        for x, col in enumerate(row):
            if col:
                img.put(col, (x, y))
    return img
