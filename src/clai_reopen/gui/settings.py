"""Settings dialog: startup, reopening, appearance, the per-environment tracking hook, and About."""

from __future__ import annotations

import math
import sys
import tkinter as tk
from tkinter import messagebox, ttk

from clai_reopen import (
    AUTHOR,
    AUTHOR_EMAIL,
    AUTHOR_LINKEDIN,
    AUTHOR_WEBSITE,
    ISSUES_URL,
    REPO_URL,
    __version__,
    autostart,
    config,
    hook,
    paths,
    tray,
)
from clai_reopen.gui.theme import Theme, title_bar
from clai_reopen.gui.widgets import LinkLabel, RoundButton, Segmented, has_focus, icon, round_rect
from clai_reopen.model import EnvScan

TERMINALS = {
    "win32": ("windows", [("auto", "Automatic"), ("wt", "Windows Terminal"), ("console", "Console window")]),
    "darwin": ("macos", [("auto", "Automatic"), ("terminal", "Terminal"), ("iterm", "iTerm2")]),
}
LINUX_TERMINALS = ["auto", "gnome-terminal", "ptyxis", "konsole", "xfce4-terminal", "kitty", "wezterm",
                   "alacritty", "foot", "tilix", "ghostty", "x-terminal-emulator", "tmux"]
THEMES = [("auto", "Match system"), ("light", "Light"), ("dark", "Dark")]
LOOKBACK_MIN, LOOKBACK_MAX = 1, 168  # hours
AUTOSTART_HINT = ("After each restart it checks for interrupted sessions and shows this window only if there "
                  "is something to reopen. Just for your account: no administrator rights needed.")
AUTOSTART_HINT_WSL = ("Linux under WSL has no sign-in startup: turn this on in clai-reopen on Windows, which "
                      "also covers your WSL distros.")


def tray_hint(missing: bool) -> str:
    """What the tray switch does, and why no icon may be showing."""
    if sys.platform == "darwin":  # minimizing goes to the Dock, as on every Mac
        text = ("Click the icon to open the window. While clai-reopen watches in the background, closing the "
                "window puts it there.")
    else:
        text = ("Minimize the window to put it there, and click the icon to bring it back. While clai-reopen "
                "watches in the background, closing the window puts it there too.")
    if sys.platform.startswith("linux"):
        text += " Needs a desktop with a tray (on GNOME, the AppIndicator extension)."
    if missing:
        text += " No tray icon is showing on this desktop right now."
    return text


def parse_lookback(text: str) -> float | None:
    """The lookback in hours, clamped to 1..168; None if `text` is not a finite number."""
    try:
        v = float(text.strip())
    except ValueError:
        return None
    if not math.isfinite(v):
        return None
    v = min(float(LOOKBACK_MAX), max(float(LOOKBACK_MIN), v))
    return int(v) if v.is_integer() else v


class CheckRow(tk.Frame):
    """A checkbox drawn like the ones in the session list, with a label and an optional hint.
    Keyboard: Tab to it, Space to toggle."""

    def __init__(self, master, theme: Theme, text: str, value: bool, hint: str = ""):
        c = theme.c
        super().__init__(master, bg=c["window"], cursor="hand2")
        self.t, self.value = theme, value
        self.box = tk.Canvas(self, width=theme.px(24), height=theme.px(24), bg=c["window"], highlightthickness=0,
                             takefocus=1)
        self.box.grid(row=0, column=0, sticky="n")
        tk.Label(self, text=text, font=theme.fonts["body"], fg=c["text"], bg=c["window"], anchor="w").grid(
            row=0, column=1, sticky="w", padx=(theme.px(8), 0))
        if hint:
            tk.Label(self, text=hint, font=theme.fonts["small"], fg=c["muted"], bg=c["window"], anchor="w",
                     justify="left", wraplength=theme.px(470)).grid(row=1, column=1, sticky="w", padx=(theme.px(8), 0))
        for w in (self, self.box, *self.winfo_children()):
            w.bind("<Button-1>", self._click)
        self.box.bind("<space>", self._key)
        self.box.bind("<FocusIn>", lambda e: self.draw())
        self.box.bind("<FocusOut>", lambda e: self.draw())
        self.draw()

    def _click(self, _e=None):
        self.box.focus_set()
        self.toggle()

    def _key(self, _e=None) -> str:
        self.toggle()
        return "break"

    def toggle(self):
        self.value = not self.value
        self.draw()

    def draw(self):
        cv, t = self.box, self.t
        cv.delete("all")
        o, s = t.px(3), t.px(18)
        on = self.value
        if has_focus(cv):
            round_rect(cv, 1, 1, o + s + t.px(2), o + s + t.px(2), t.px(6), fill="", outline=t.c["accent"], width=2)
        round_rect(cv, o, o, o + s, o + s, t.px(4), fill=t.c["accent"] if on else t.c["window"],
                   outline=t.c["accent"] if on else t.c["check_border"], width=max(1, t.px(1.3)))
        if on:
            icon(cv, "check", o + t.px(1), o + t.px(1), s - t.px(2), t.c["on_accent"], width=t.px(2.2))


class SettingsDialog(tk.Toplevel):
    def __init__(self, master, theme: Theme, scans: list[EnvScan], on_saved=None, demo: bool = False,
                 tray_missing: bool = False):
        super().__init__(master)
        self.t = theme
        self.demo = demo
        c, px, f = theme.c, theme.px, theme.fonts
        self.title("clai-reopen settings" + (" (demo: not saved)" if demo else ""))
        self.configure(bg=c["window"])
        title_bar(self, theme)
        self.transient(master)
        self.resizable(False, False)
        self.on_saved = on_saved
        self.cfg = config.load()

        # the footer first: if the screen is too short, pack shrinks the body (it scrolls), never Save/Cancel
        foot = tk.Frame(self, bg=c["chrome"])
        foot.pack(fill="x", side="bottom")
        tk.Frame(foot, bg=c["border"], height=1).pack(fill="x")
        fi = tk.Frame(foot, bg=c["chrome"])
        fi.pack(fill="x", padx=px(28), pady=px(12))
        RoundButton(fi, theme, "Save", self.save, kind="primary", bg=c["chrome"], height=38).pack(side="right")
        RoundButton(fi, theme, "Cancel", self.destroy, bg=c["chrome"], height=38, font=f["button2"]).pack(
            side="right", padx=(0, px(10)))

        holder = tk.Frame(self, bg=c["window"])
        holder.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(holder, bg=c["window"], highlightthickness=0, bd=0)
        self.canvas.pack(side="left", fill="both", expand=True)
        inner = tk.Frame(self.canvas, bg=c["window"])
        self.canvas.create_window(0, 0, window=inner, anchor="nw")
        body = tk.Frame(inner, bg=c["window"])
        body.pack(fill="both", expand=True, padx=px(28), pady=(px(22), px(8)))
        tk.Label(body, text="Settings", font=f["h1_compact"], fg=c["text"], bg=c["window"]).pack(anchor="w")

        self._section(body, "Startup")
        self.c_autostart = CheckRow(body, theme, "Start clai-reopen when I sign in", autostart.is_enabled(),
                                    AUTOSTART_HINT_WSL if paths.is_wsl() else AUTOSTART_HINT)
        self.c_autostart.pack(anchor="w", fill="x")
        self.c_resident = CheckRow(body, theme, "Keep watching in the background",
                                   bool(self.cfg.get("agent_resident", True)),
                                   "Remembers which sessions are open once a minute, so they can be found even "
                                   "after Claude tidies up its own records. Recommended.")
        self.c_resident.pack(anchor="w", fill="x", pady=(px(10), 0))
        self.c_tray = CheckRow(body, theme, f"Show an icon in the {tray.place()}", bool(self.cfg.get("tray", True)),
                               tray_hint(tray_missing))
        self.c_tray.pack(anchor="w", fill="x", pady=(px(10), 0))

        self._section(body, "Reopening")
        self.c_keep = CheckRow(body, theme, "Keep the terminal tab open after the session ends",
                               bool(self.cfg.get("keep_shell_open", True)))
        self.c_keep.pack(anchor="w", fill="x")
        row = tk.Frame(body, bg=c["window"])
        row.pack(anchor="w", fill="x", pady=(px(12), 0))
        tk.Label(row, text="Also list sessions active up to", font=f["body"], fg=c["text"], bg=c["window"]).pack(
            side="left")
        self.v_lookback = tk.StringVar(value=str(self.cfg.get("lookback_hours", 12)))
        self.spin = tk.Spinbox(row, from_=LOOKBACK_MIN, to=LOOKBACK_MAX, width=4, textvariable=self.v_lookback,
                               font=f["body"], relief="flat", bg=c["input_bg"], fg=c["text"],
                               buttonbackground=c["btn_bg"], insertbackground=c["text"], highlightthickness=1,
                               highlightbackground=c["input_border"], highlightcolor=c["accent"])
        self.spin.pack(side="left", padx=px(8))
        tk.Label(row, text="hours before the restart", font=f["body"], fg=c["text"], bg=c["window"]).pack(side="left")

        key, choices = TERMINALS.get(sys.platform, ("linux", [(x, x) for x in LINUX_TERMINALS]))
        self.term_key = key
        current = str(self.cfg.get("terminal", {}).get(key, "auto"))
        tk.Label(body, text="Open sessions in", font=f["body"], fg=c["text"], bg=c["window"]).pack(
            anchor="w", pady=(px(14), px(6)))
        self.term_values = [k for k, _ in choices]
        self.term_seg: Segmented | None = None
        self.v_term: tk.StringVar | None = None
        if len(choices) <= 3:
            idx = self.term_values.index(current) if current in self.term_values else 0
            self.term_seg = Segmented(body, theme, [lbl for _, lbl in choices], lambda i: None)
            self.term_seg.set(index=idx)
            self.term_seg.pack(anchor="w")
        else:
            self.v_term = tk.StringVar(value=current)
            om = tk.OptionMenu(body, self.v_term, *self.term_values)
            om.configure(font=f["body"], bg=c["btn_bg"], fg=c["text"], activebackground=c["btn_hover"],
                         activeforeground=c["text"], relief="flat", highlightthickness=1,
                         highlightbackground=c["btn_border"])
            om["menu"].configure(font=f["body"], bg=c["window"], fg=c["text"])
            om.pack(anchor="w")

        self._section(body, "Appearance")
        self.theme_values = [k for k, _ in THEMES]
        cur_theme = self.cfg.get("theme", "auto")
        self.theme_seg = Segmented(body, theme, [lbl for _, lbl in THEMES], lambda i: None)
        self.theme_seg.set(index=self.theme_values.index(cur_theme) if cur_theme in self.theme_values else 0)
        self.theme_seg.pack(anchor="w")
        tk.Label(body, text="Applies the next time the window opens.", font=f["small"], fg=c["muted"],
                 bg=c["window"]).pack(anchor="w", pady=(px(4), 0))

        self._section(body, "Tracking hook (optional)")
        tk.Label(body, text="Adds a small SessionStart/SessionEnd hook to Claude's settings in that environment, so "
                            "sessions you closed yourself are never offered. Without it detection still works.",
                 font=f["small"], fg=c["muted"], bg=c["window"], justify="left", wraplength=px(500)).pack(
            anchor="w", pady=(0, px(8)))
        self.hook_rows = {}
        for s in scans:
            hr = tk.Frame(body, bg=c["window"])
            hr.pack(fill="x", pady=px(3))
            tk.Label(hr, text=s.env.label, font=f["body_bold"], fg=c["text"], bg=c["window"]).pack(side="left")
            installed = (not demo) and hook.is_installed(hook.settings_path_for(s.env))
            lbl = tk.Label(hr, text="", font=f["small"], bg=c["window"])
            lbl.pack(side="left", padx=px(10))
            btn = RoundButton(hr, theme, "", lambda e=s.env: self._hook(e), height=30, font=f["small"], min_width=84)
            btn.pack(side="right")
            if demo:
                btn.configure_button(enabled=False)
            self.hook_rows[s.env.env_id] = (lbl, btn)
            self._show_hook(s.env.env_id, installed)

        self._section(body, "About")
        self._about(body)

        self._fit_to_screen(holder, inner, foot)
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Return>", lambda e: self.save())
        x = master.winfo_rootx() + max(0, (master.winfo_width() - self.winfo_reqwidth()) // 2)
        y = master.winfo_rooty() + max(0, (master.winfo_height() - self.winfo_reqheight()) // 3)
        x = max(0, min(x, self.winfo_screenwidth() - self.winfo_reqwidth()))
        y = max(0, min(y, self.winfo_screenheight() - self.winfo_reqheight() - px(80)))
        self.geometry(f"+{x}+{y}")
        self.c_autostart.box.focus_set()
        if master.winfo_viewable():  # a transient of a hidden window stays hidden: waiting would hang
            try:
                self.wait_visibility()  # X11: grabbing a window that is not mapped yet fails
                self.grab_set()
            except tk.TclError:
                pass

    def _fit_to_screen(self, holder: tk.Frame, inner: tk.Frame, foot: tk.Frame):
        """Size the scrolling body to its content, but no taller than the screen allows (small or highly
        scaled screens, many WSL distros in the hook list): then it scrolls."""
        px = self.t.px
        self.update_idletasks()
        bw, bh = inner.winfo_reqwidth(), inner.winfo_reqheight()
        room = self.winfo_screenheight() - foot.winfo_reqheight() - px(140)  # title bar, taskbar, margin
        ch = min(bh, max(px(240), room))
        self.canvas.configure(width=bw, height=ch, scrollregion=(0, 0, bw, bh))
        if bh > ch:
            sb = ttk.Scrollbar(holder, orient="vertical", command=self.canvas.yview,
                               style="Reopen.Vertical.TScrollbar")
            sb.pack(side="right", fill="y", before=self.canvas)
            self.canvas.configure(yscrollcommand=sb.set)
            self.bind("<MouseWheel>", self._wheel)
            self.bind("<Button-4>", lambda e: self._scroll(-3))
            self.bind("<Button-5>", lambda e: self._scroll(3))
        self.update_idletasks()

    def _scroll(self, units: int) -> str:
        self.canvas.yview_scroll(units, "units")
        return "break"  # not the session list behind the dialog too

    def _wheel(self, e) -> str:
        if sys.platform == "darwin":
            return self._scroll(-e.delta)
        return self._scroll(-1 if e.delta > 0 else 1) if e.delta else "break"

    def _about(self, parent):
        t = self.t
        c, f, px = t.c, t.fonts, t.px
        tk.Label(parent, text=f"clai-reopen {__version__}  ·  free and open source (MIT license)", font=f["body"],
                 fg=c["text"], bg=c["window"]).pack(anchor="w")
        made = tk.Frame(parent, bg=c["window"])
        made.pack(anchor="w", pady=(px(4), 0))
        tk.Label(made, text="Made by", font=f["body"], fg=c["muted"], bg=c["window"]).pack(side="left")
        LinkLabel(made, t, AUTHOR, AUTHOR_WEBSITE, font=f["body_bold"]).pack(side="left", padx=(px(4), 0))
        for links in ((("Website", AUTHOR_WEBSITE), ("LinkedIn", AUTHOR_LINKEDIN),
                       (AUTHOR_EMAIL, f"mailto:{AUTHOR_EMAIL}")),
                      (("Source code on GitHub", REPO_URL), ("Report a problem", ISSUES_URL))):
            row = tk.Frame(parent, bg=c["window"])
            row.pack(anchor="w", pady=(px(6), 0))
            for i, (label, url) in enumerate(links):
                if i:
                    tk.Label(row, text="·", font=f["body"], fg=c["faint"], bg=c["window"]).pack(side="left",
                                                                                               padx=px(8))
                LinkLabel(row, t, label, url).pack(side="left")

    def _section(self, parent, text: str):
        t = self.t
        tk.Label(parent, text=text.upper(), font=t.fonts["group"], fg=t.c["group"], bg=t.c["window"]).pack(
            anchor="w", pady=(t.px(20), t.px(8)))

    def _show_hook(self, env_id: str, installed: bool):
        lbl, btn = self.hook_rows[env_id]
        lbl.configure(text="installed" if installed else "not installed",
                      fg=self.t.c["success"] if installed else self.t.c["muted"])
        btn.configure_button(text="Remove" if installed else "Install")

    def _hook(self, env):
        if self.demo:
            return
        p = hook.settings_path_for(env)
        installed = hook.is_installed(p)
        try:
            msg = hook.uninstall(p) if installed else hook.install(p, windows=env.kind == "windows")
        except (hook.HookError, OSError) as exc:
            messagebox.showerror("clai-reopen", str(exc), parent=self)
            return
        self._show_hook(env.env_id, hook.is_installed(p))
        messagebox.showinfo("clai-reopen", msg + "\n\nIt applies to sessions started from now on.", parent=self)

    def save(self):
        lookback = parse_lookback(self.v_lookback.get())
        if lookback is None:
            messagebox.showerror("clai-reopen", f"Enter a number of hours from {LOOKBACK_MIN} to {LOOKBACK_MAX}.",
                                 parent=self)
            self.spin.focus_set()
            return
        if self.demo:  # demo mode shows made-up data: never touch the real config or autostart
            messagebox.showinfo("clai-reopen", "Demo mode: settings are not saved.", parent=self)
            self.destroy()
            return
        self.cfg["lookback_hours"] = lookback
        self.cfg["agent_resident"] = self.c_resident.value
        self.cfg["tray"] = self.c_tray.value
        self.cfg["keep_shell_open"] = self.c_keep.value
        if self.term_seg is not None:
            term = self.term_values[self.term_seg.selected]
        else:
            term = self.v_term.get() if self.v_term is not None else "auto"
        self.cfg.setdefault("terminal", {})[self.term_key] = term
        self.cfg["theme"] = self.theme_values[self.theme_seg.selected]
        try:
            config.save(self.cfg)
        except OSError as exc:
            messagebox.showerror("clai-reopen", f"Could not save the settings: {exc}", parent=self)
            return
        msg = ""
        try:
            if self.c_autostart.value and not autostart.is_enabled():
                msg = autostart.enable()
            elif not self.c_autostart.value and autostart.is_enabled():
                msg = autostart.disable()
        except OSError as exc:
            messagebox.showerror("clai-reopen", f"Autostart: {exc}", parent=self)
        # e.g. "WSL has no sign-in startup…" or "…takes effect at your next sign-in": say so
        plain = msg.startswith("disabled") or (msg.startswith("enabled") and ";" not in msg)
        if msg and not plain:
            messagebox.showinfo("clai-reopen", f"Autostart: {msg}", parent=self)
        self.destroy()
        if self.on_saved:
            self.on_saved()
