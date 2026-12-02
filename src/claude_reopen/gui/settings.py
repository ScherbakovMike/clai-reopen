"""Settings dialog: autostart, terminal, lookback, and the per-environment tracking hook."""

from __future__ import annotations

import sys
import tkinter as tk
from tkinter import messagebox, ttk

from claude_reopen import autostart, config, hook
from claude_reopen.model import EnvScan

TERMINALS = {
    "win32": ("windows", ["auto", "wt", "console"]),
    "darwin": ("macos", ["auto", "terminal", "iterm"]),
}
LINUX_TERMINALS = ["auto", "gnome-terminal", "ptyxis", "konsole", "xfce4-terminal", "kitty", "wezterm",
                   "alacritty", "foot", "tilix", "ghostty", "x-terminal-emulator", "tmux"]


class SettingsDialog(tk.Toplevel):
    def __init__(self, master, scans: list[EnvScan], on_saved=None):
        super().__init__(master)
        self.title("claude-reopen settings")
        self.transient(master)
        self.resizable(False, False)
        self.on_saved = on_saved
        self.cfg = config.load()
        frm = ttk.Frame(self, padding=12)
        frm.pack(fill="both", expand=True)

        self.v_autostart = tk.BooleanVar(value=autostart.is_enabled())
        self.v_resident = tk.BooleanVar(value=bool(self.cfg.get("agent_resident", True)))
        self.v_keep = tk.BooleanVar(value=bool(self.cfg.get("keep_shell_open", True)))
        self.v_lookback = tk.StringVar(value=str(self.cfg.get("lookback_hours", 12)))

        ttk.Checkbutton(frm, text="Run at login and offer to reopen interrupted sessions",
                        variable=self.v_autostart).grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Checkbutton(frm, text="Keep watching in the background after login (recommended)",
                        variable=self.v_resident).grid(row=1, column=0, columnspan=3, sticky="w", padx=(20, 0))
        ttk.Checkbutton(frm, text="Keep a shell open in the tab after Claude exits",
                        variable=self.v_keep).grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Label(frm, text="Also offer sessions active within (hours) before the restart:").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Spinbox(frm, from_=0, to=168, width=6, textvariable=self.v_lookback).grid(row=3, column=2, sticky="w",
                                                                                     pady=(6, 0))
        key, choices = TERMINALS.get(sys.platform, ("linux", LINUX_TERMINALS))
        self.term_key = key
        self.v_term = tk.StringVar(value=str(self.cfg.get("terminal", {}).get(key, "auto")))
        ttk.Label(frm, text="Terminal:").grid(row=4, column=0, sticky="w", pady=(6, 0))
        ttk.Combobox(frm, values=choices, textvariable=self.v_term, state="readonly", width=20).grid(
            row=4, column=1, sticky="w", pady=(6, 0))

        ttk.Separator(frm).grid(row=5, column=0, columnspan=3, sticky="ew", pady=10)
        ttk.Label(frm, text="Tracking hook (optional): exact open/closed tracking via Claude Code hooks",
                  font=("TkDefaultFont", 10, "bold")).grid(row=6, column=0, columnspan=3, sticky="w")
        row = 7
        self.hook_labels = {}
        for s in scans:
            p = hook.settings_path_for(s.env)
            ttk.Label(frm, text=s.env.label).grid(row=row, column=0, sticky="w")
            lbl = ttk.Label(frm, text="installed" if hook.is_installed(p) else "not installed", foreground="#666")
            lbl.grid(row=row, column=1, sticky="w")
            self.hook_labels[s.env.env_id] = lbl
            btns = ttk.Frame(frm)
            btns.grid(row=row, column=2, sticky="e")
            ttk.Button(btns, text="Install", command=lambda e=s.env: self._hook(e, True)).pack(side="left")
            ttk.Button(btns, text="Remove", command=lambda e=s.env: self._hook(e, False)).pack(side="left", padx=(4, 0))
            row += 1

        bar = ttk.Frame(frm)
        bar.grid(row=row + 1, column=0, columnspan=3, sticky="e", pady=(12, 0))
        ttk.Button(bar, text="Save", command=self.save).pack(side="left")
        ttk.Button(bar, text="Cancel", command=self.destroy).pack(side="left", padx=(6, 0))

    def _hook(self, env, on: bool):
        p = hook.settings_path_for(env)
        try:
            msg = hook.install(p, windows=env.kind == "windows") if on else hook.uninstall(p)
        except (hook.HookError, OSError) as exc:
            messagebox.showerror("claude-reopen", str(exc), parent=self)
            return
        self.hook_labels[env.env_id].configure(text="installed" if hook.is_installed(p) else "not installed")
        messagebox.showinfo("claude-reopen", msg + "\n\nIt applies to Claude sessions started from now on.",
                            parent=self)

    def save(self):
        try:
            lookback = max(0.0, float(self.v_lookback.get()))
        except ValueError:
            lookback = 12
        self.cfg["lookback_hours"] = lookback
        self.cfg["agent_resident"] = bool(self.v_resident.get())
        self.cfg["keep_shell_open"] = bool(self.v_keep.get())
        self.cfg.setdefault("terminal", {})[self.term_key] = self.v_term.get()
        config.save(self.cfg)
        try:
            if self.v_autostart.get() and not autostart.is_enabled():
                autostart.enable()
            elif not self.v_autostart.get() and autostart.is_enabled():
                autostart.disable()
        except OSError as exc:
            messagebox.showerror("claude-reopen", f"Autostart: {exc}", parent=self)
        self.destroy()
        if self.on_saved:
            self.on_saved()
