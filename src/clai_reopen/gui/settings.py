"""Settings dialog: startup, reopening, appearance, and the per-environment tracking hook."""

from __future__ import annotations

import sys
import tkinter as tk
from tkinter import messagebox

from clai_reopen import autostart, config, hook
from clai_reopen.gui.theme import Theme, title_bar
from clai_reopen.gui.widgets import RoundButton, Segmented, icon, round_rect
from clai_reopen.model import EnvScan

TERMINALS = {
    "win32": ("windows", [("auto", "Automatic"), ("wt", "Windows Terminal"), ("console", "Console window")]),
    "darwin": ("macos", [("auto", "Automatic"), ("terminal", "Terminal"), ("iterm", "iTerm2")]),
}
LINUX_TERMINALS = ["auto", "gnome-terminal", "ptyxis", "konsole", "xfce4-terminal", "kitty", "wezterm",
                   "alacritty", "foot", "tilix", "ghostty", "x-terminal-emulator", "tmux"]
THEMES = [("auto", "Match system"), ("light", "Light"), ("dark", "Dark")]


class CheckRow(tk.Frame):
    """A checkbox drawn like the ones in the session list, with a label and an optional hint."""

    def __init__(self, master, theme: Theme, text: str, value: bool, hint: str = ""):
        c = theme.c
        super().__init__(master, bg=c["window"], cursor="hand2")
        self.t, self.value = theme, value
        self.box = tk.Canvas(self, width=theme.px(20), height=theme.px(20), bg=c["window"], highlightthickness=0)
        self.box.grid(row=0, column=0, sticky="n", pady=(theme.px(1), 0))
        tk.Label(self, text=text, font=theme.fonts["body"], fg=c["text"], bg=c["window"], anchor="w").grid(
            row=0, column=1, sticky="w", padx=(theme.px(10), 0))
        if hint:
            tk.Label(self, text=hint, font=theme.fonts["small"], fg=c["muted"], bg=c["window"], anchor="w",
                     justify="left", wraplength=theme.px(470)).grid(row=1, column=1, sticky="w", padx=(theme.px(10), 0))
        for w in (self, self.box, *self.winfo_children()):
            w.bind("<Button-1>", lambda e: self.toggle())
        self.draw()

    def toggle(self):
        self.value = not self.value
        self.draw()

    def draw(self):
        cv, t = self.box, self.t
        cv.delete("all")
        s = t.px(18)
        on = self.value
        round_rect(cv, 1, 1, s, s, t.px(4), fill=t.c["accent"] if on else t.c["window"],
                   outline=t.c["accent"] if on else t.c["check_border"], width=max(1, t.px(1.3)))
        if on:
            icon(cv, "check", t.px(2), t.px(2), s - t.px(3), t.c["on_accent"], width=t.px(2.2))


class SettingsDialog(tk.Toplevel):
    def __init__(self, master, theme: Theme, scans: list[EnvScan], on_saved=None, demo: bool = False):
        super().__init__(master)
        self.t = theme
        c, px, f = theme.c, theme.px, theme.fonts
        self.title("clai-reopen settings")
        self.configure(bg=c["window"])
        title_bar(self, theme)
        self.transient(master)
        self.resizable(False, False)
        self.on_saved = on_saved
        self.cfg = config.load()
        body = tk.Frame(self, bg=c["window"])
        body.pack(fill="both", expand=True, padx=px(28), pady=(px(22), px(8)))
        tk.Label(body, text="Settings", font=f["h1_compact"], fg=c["text"], bg=c["window"]).pack(anchor="w")

        self._section(body, "When you sign in")
        self.c_autostart = CheckRow(body, theme, "Offer to restore sessions after a restart", autostart.is_enabled(),
                                    "Runs at login and only shows this window when something was interrupted.")
        self.c_autostart.pack(anchor="w", fill="x")
        self.c_resident = CheckRow(body, theme, "Keep watching in the background",
                                   bool(self.cfg.get("agent_resident", True)),
                                   "Remembers which sessions are open once a minute, so they can be found even "
                                   "after Claude tidies up its own records. Recommended.")
        self.c_resident.pack(anchor="w", fill="x", pady=(px(10), 0))

        self._section(body, "Reopening")
        self.c_keep = CheckRow(body, theme, "Keep the terminal tab open after the session ends",
                               bool(self.cfg.get("keep_shell_open", True)))
        self.c_keep.pack(anchor="w", fill="x")
        row = tk.Frame(body, bg=c["window"])
        row.pack(anchor="w", fill="x", pady=(px(12), 0))
        tk.Label(row, text="Also list sessions active up to", font=f["body"], fg=c["text"], bg=c["window"]).pack(
            side="left")
        self.v_lookback = tk.StringVar(value=str(self.cfg.get("lookback_hours", 12)))
        tk.Spinbox(row, from_=0, to=168, width=4, textvariable=self.v_lookback, font=f["body"], relief="flat",
                   bg=c["input_bg"], fg=c["text"], buttonbackground=c["btn_bg"], insertbackground=c["text"],
                   highlightthickness=1, highlightbackground=c["input_border"], highlightcolor=c["accent"]).pack(
            side="left", padx=px(8))
        tk.Label(row, text="hours before the restart", font=f["body"], fg=c["text"], bg=c["window"]).pack(side="left")

        key, choices = TERMINALS.get(sys.platform, ("linux", [(x, x) for x in LINUX_TERMINALS]))
        self.term_key = key
        current = str(self.cfg.get("terminal", {}).get(key, "auto"))
        tk.Label(body, text="Open sessions in", font=f["body"], fg=c["text"], bg=c["window"]).pack(
            anchor="w", pady=(px(14), px(6)))
        if len(choices) <= 3:
            self.term_values = [k for k, _ in choices]
            idx = self.term_values.index(current) if current in self.term_values else 0
            self.term_seg = Segmented(body, theme, [lbl for _, lbl in choices], lambda i: None)
            self.term_seg.set(index=idx)
            self.term_seg.pack(anchor="w")
            self.v_term = None
        else:
            self.term_seg = None
            self.v_term = tk.StringVar(value=current)
            om = tk.OptionMenu(body, self.v_term, *[k for k, _ in choices])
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

        foot = tk.Frame(self, bg=c["chrome"])
        foot.pack(fill="x", side="bottom")
        tk.Frame(foot, bg=c["border"], height=1).pack(fill="x")
        fi = tk.Frame(foot, bg=c["chrome"])
        fi.pack(fill="x", padx=px(28), pady=px(12))
        RoundButton(fi, theme, "Save", self.save, kind="primary", bg=c["chrome"], height=38).pack(side="right")
        RoundButton(fi, theme, "Cancel", self.destroy, bg=c["chrome"], height=38, font=f["button2"]).pack(
            side="right", padx=(0, px(10)))
        self.bind("<Escape>", lambda e: self.destroy())
        self.update_idletasks()
        x = master.winfo_rootx() + max(0, (master.winfo_width() - self.winfo_reqwidth()) // 2)
        y = master.winfo_rooty() + max(0, (master.winfo_height() - self.winfo_reqheight()) // 3)
        self.geometry(f"+{x}+{y}")
        self.grab_set()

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
        try:
            lookback = max(0.0, float(self.v_lookback.get()))
        except ValueError:
            lookback = 12
        self.cfg["lookback_hours"] = lookback
        self.cfg["agent_resident"] = self.c_resident.value
        self.cfg["keep_shell_open"] = self.c_keep.value
        term = (self.term_values[self.term_seg.index] if self.term_seg is not None
                else self.v_term.get() if self.v_term is not None else "auto")
        self.cfg.setdefault("terminal", {})[self.term_key] = term
        self.cfg["theme"] = self.theme_values[self.theme_seg.index]
        config.save(self.cfg)
        try:
            if self.c_autostart.value and not autostart.is_enabled():
                autostart.enable()
            elif not self.c_autostart.value and autostart.is_enabled():
                autostart.disable()
        except OSError as exc:
            messagebox.showerror("clai-reopen", f"Autostart: {exc}", parent=self)
        self.destroy()
        if self.on_saved:
            self.on_saved()
