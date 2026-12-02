"""Tkinter/ttk window: sessions open before the restart, grouped by environment, with checkboxes."""

from __future__ import annotations

import logging
import queue
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from claude_reopen import __version__, config
from claude_reopen.model import (
    ST_CLOSED,
    ST_DISMISSED,
    ST_INTERRUPTED,
    ST_REOPENED,
    ST_RUNNING,
    TIER_A,
    TIER_B,
    TIER_C,
    Candidate,
    EnvScan,
    now_ms,
)
from claude_reopen.util import fmt_time

log = logging.getLogger(__name__)

CHECK_ON, CHECK_OFF = "☑", "☐"
STATUS_TEXT = {
    (ST_INTERRUPTED, TIER_A): "was open",
    (ST_INTERRUPTED, TIER_B): "probably open",
    (ST_INTERRUPTED, TIER_C): "recently active",
    (ST_INTERRUPTED, None): "ended",
}
STATE_TEXT = {ST_RUNNING: "running now", ST_REOPENED: "reopened", ST_DISMISSED: "dismissed", ST_CLOSED: "ended"}
SELECTABLE = (ST_INTERRUPTED, ST_DISMISSED, ST_CLOSED)


def _status(c: Candidate) -> str:
    if c.state == ST_INTERRUPTED:
        return STATUS_TEXT.get((c.state, c.tier), "interrupted")
    return STATE_TEXT.get(c.state, c.state)


def _dpi_aware() -> None:
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass


def copy_command(c: Candidate, claude_cmd: str = "claude") -> str:
    if c.env.kind == "wsl" and c.env.distro:
        user = f" -u {c.env.user}" if c.env.user else ""
        return f'wsl.exe -d {c.env.distro}{user} --cd "{c.cwd}" -e {c.env.login_shell or "bash"} -lic "{claude_cmd} --resume {c.session_id}"'
    if c.env.kind == "windows":
        return f'cd "{c.cwd}"; {claude_cmd} --resume {c.session_id}'
    return f"cd '{c.cwd}' && {claude_cmd} --resume {c.session_id}"


class SessionTree(ttk.Frame):
    """A tree of env groups -> session rows with a checkbox glyph in column #0."""

    COLUMNS = ("title", "project", "branch", "last", "status")

    def __init__(self, master, on_focus, on_toggle, on_activate):
        super().__init__(master)
        self.on_focus, self.on_toggle, self.on_activate = on_focus, on_toggle, on_activate
        self.tree = ttk.Treeview(self, columns=self.COLUMNS, show="tree headings", selectmode="browse")
        self.tree.heading("#0", text="")
        self.tree.column("#0", width=230, minwidth=120, stretch=False)  # env group label + checkbox
        for col, text, width, stretch in (("title", "Session", 260, True), ("project", "Folder", 260, True),
                                          ("branch", "Branch", 80, False), ("last", "Last active", 105, False),
                                          ("status", "Status", 110, False)):
            self.tree.heading(col, text=text, anchor="w")
            self.tree.column(col, width=width, stretch=stretch, anchor="w")
        sb = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        self.tree.tag_configure("group", font=("TkDefaultFont", 10, "bold"))
        self.tree.tag_configure("muted", foreground="#888888")
        self.tree.bind("<Button-1>", self._click)
        self.tree.bind("<space>", lambda e: self._toggle(self.tree.focus()))
        self.tree.bind("<Double-1>", self._double)
        self.tree.bind("<Return>", lambda e: self._activate(self.tree.focus()))
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.on_focus(self.rows.get(self.tree.focus())))
        self.rows: dict[str, Candidate] = {}
        self.checked: set[str] = set()

    def load(self, groups: list[tuple[str, list[Candidate]]], now: int, preselect: bool) -> None:
        self.tree.delete(*self.tree.get_children())
        self.rows.clear()
        self.checked.clear()
        for label, cands in groups:
            if not cands:
                continue
            gid = self.tree.insert("", "end", text=f"{label} ({len(cands)})", open=True, tags=("group",))
            for c in cands:
                selectable = c.state in SELECTABLE
                on = preselect and c.preselect
                iid = self.tree.insert(
                    gid, "end",
                    text=(CHECK_ON if on else CHECK_OFF) if selectable else "",
                    values=(c.title, c.cwd, c.git_branch, fmt_time(c.last_active_ms, now), _status(c)),
                    tags=() if selectable else ("muted",),
                )
                self.rows[iid] = c
                if on:
                    self.checked.add(iid)

    def _click(self, event):
        iid = self.tree.identify_row(event.y)
        if iid and self.tree.identify_column(event.x) == "#0" and iid in self.rows:
            region = self.tree.identify_region(event.x, event.y)
            if region in ("tree", "cell"):
                self._toggle(iid)

    def _double(self, event):
        iid = self.tree.identify_row(event.y)
        if iid in self.rows and self.tree.identify_column(event.x) != "#0":
            self._activate(iid)

    def _activate(self, iid):
        c = self.rows.get(iid)
        if c is not None and c.state in SELECTABLE:
            self.on_activate(c)

    def _toggle(self, iid):
        c = self.rows.get(iid)
        if c is None or c.state not in SELECTABLE:
            return
        if iid in self.checked:
            self.checked.discard(iid)
            self.tree.item(iid, text=CHECK_OFF)
        else:
            self.checked.add(iid)
            self.tree.item(iid, text=CHECK_ON)
        self.on_toggle()

    def set_all(self, on: bool):
        for iid, c in self.rows.items():
            if c.state not in SELECTABLE:
                continue
            if on:
                self.checked.add(iid)
            else:
                self.checked.discard(iid)
            self.tree.item(iid, text=CHECK_ON if on else CHECK_OFF)
        self.on_toggle()

    def selected(self) -> list[Candidate]:
        return [self.rows[i] for i in self.checked if i in self.rows]

    def mark_state(self, keys: set[tuple[str, str]], state: str, now: int):
        for iid, c in self.rows.items():
            if c.key in keys:
                c.state = state
                self.checked.discard(iid)
                self.tree.item(iid, text="", tags=("muted",),
                               values=(c.title, c.cwd, c.git_branch, fmt_time(c.last_active_ms, now), _status(c)))
        self.on_toggle()


class App:
    def __init__(self, root: tk.Tk, autostart: bool):
        self.root = root
        self.autostart = autostart
        self.cfg = config.load()
        self.scans: list[EnvScan] = []
        self.q: queue.Queue = queue.Queue()
        self.scanning = False
        self._retried = False

        root.title(f"claude-reopen {__version__}")
        # fit small screens (e.g. a 1024x768 VM console)
        w = min(1180, root.winfo_screenwidth() - 60)
        h = min(580, root.winfo_screenheight() - 120)
        root.geometry(f"{w}x{h}")
        root.minsize(min(760, w), min(360, h))
        style = ttk.Style(root)
        for theme in ("vista", "aqua", "clam"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        style.configure("Treeview", rowheight=24)
        style.configure("Accent.TButton", font=("TkDefaultFont", 10, "bold"))

        outer = ttk.Frame(root, padding=10)
        outer.pack(fill="both", expand=True)
        head = ttk.Frame(outer)
        head.pack(fill="x")
        self.title_var = tk.StringVar(value="Looking for Claude Code sessions…")
        ttk.Label(head, textvariable=self.title_var, font=("TkDefaultFont", 13, "bold")).pack(side="left")
        ttk.Button(head, text="Refresh", command=self.refresh).pack(side="right")
        self.sub_var = tk.StringVar(value="")
        ttk.Label(outer, textvariable=self.sub_var, foreground="#666666").pack(fill="x", pady=(2, 6))

        self.nb = ttk.Notebook(outer)
        self.nb.pack(fill="both", expand=True)
        self.tree_before = SessionTree(self.nb, self.show_details, self.update_buttons, self.open_one)
        self.tree_all = SessionTree(self.nb, self.show_details, self.update_buttons, self.open_one)
        self.nb.add(self.tree_before, text="Before restart")
        self.nb.add(self.tree_all, text="All sessions")
        self.nb.bind("<<NotebookTabChanged>>", lambda e: self.update_buttons())

        self.detail_var = tk.StringVar(value="")
        ttk.Label(outer, textvariable=self.detail_var, foreground="#444444", wraplength=1100,
                  justify="left").pack(fill="x", pady=(6, 4))

        bar = ttk.Frame(outer)
        bar.pack(fill="x")
        self.open_btn = ttk.Button(bar, text="Reopen selected", style="Accent.TButton", command=self.open_selected)
        self.open_btn.pack(side="left")
        ttk.Button(bar, text="Select all", command=lambda: self.current_tree().set_all(True)).pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="Select none", command=lambda: self.current_tree().set_all(False)).pack(side="left", padx=(4, 0))
        ttk.Button(bar, text="Copy command", command=self.copy_cmd).pack(side="left", padx=(12, 0))
        ttk.Button(bar, text="Dismiss", command=self.dismiss).pack(side="left", padx=(4, 0))
        ttk.Button(bar, text="Settings…", command=self.open_settings).pack(side="right")
        self.status_var = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self.status_var, foreground="#666666").pack(side="right", padx=10)

        root.bind("<Escape>", lambda e: root.destroy())
        root.bind("<Control-Return>", lambda e: self.open_selected())
        root.bind("<F5>", lambda e: self.refresh())
        self.root.after(100, self.poll)
        self.refresh()

    # -- scanning ---------------------------------------------------------------------------------
    def refresh(self):
        if self.scanning:
            return
        self.scanning = True
        self.status_var.set("Scanning…")
        self.open_btn.state(["disabled"])
        threading.Thread(target=self._scan_thread, daemon=True).start()

    def _scan_thread(self):
        from claude_reopen.detect.scan import scan_all
        from claude_reopen.detect.store import Store
        from claude_reopen.sources import discover

        try:
            store = Store()
            cfg = config.load()
            sources = discover(cfg, store)
            scans = scan_all(cfg, store, sources, want_all=True,
                             progress=lambda m: self.q.put(("progress", m)))
            self.q.put(("done", scans))
        except Exception as exc:  # pragma: no cover - surfaced in the UI
            log.exception("scan failed")
            self.q.put(("error", str(exc)))

    def poll(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "progress":
                    self.status_var.set(payload)
                elif kind == "done":
                    self.scanning = False
                    self.on_scanned(payload)
                elif kind == "error":
                    self.scanning = False
                    self.status_var.set(f"Scan failed: {payload}")
        except queue.Empty:
            pass
        self.root.after(150, self.poll)

    def on_scanned(self, scans: list[EnvScan]):
        self.scans = scans
        now = now_ms()
        before = [(s.env.label, [c for c in s.candidates if c.state != ST_CLOSED]) for s in scans]
        everything = [(s.env.label, s.sessions) for s in scans]
        self.tree_before.load(before, now, preselect=True)
        self.tree_all.load(everything, now, preselect=False)
        n_pre = sum(1 for _, cs in before for c in cs if c.preselect)
        n_running = sum(1 for _, cs in everything for c in cs if c.state == ST_RUNNING)
        if n_pre:
            self.title_var.set(f"{n_pre} session(s) were open before the restart")
        else:
            self.title_var.set("No interrupted sessions found")
        envs = ", ".join(s.env.label + (" (was stopped)" if s.was_stopped else "") for s in scans)
        errors = [f"{s.env.label}: {e}" for s in scans for e in s.errors]
        self.sub_var.set(f"Scanned: {envs or 'nothing'}" + (f" · {n_running} running now" if n_running else "")
                         + (" · problems: " + "; ".join(errors) if errors else ""))
        self.status_var.set("")
        self.update_buttons()
        if not n_pre and self.nb.index("current") == 0 and not self.autostart:
            self.nb.select(1)

        log.info("scan done (autostart=%s): %d preselected, %d running, envs=%s, errors=%s", self.autostart,
                 n_pre, n_running, [s.env.env_id for s in scans], errors)
        if self.autostart:
            if n_pre:
                self.reveal()
            elif errors and not self._retried:
                self._retried = True  # WSL may still be starting at login: try once more
                self.root.after(30_000, self.refresh)
            else:
                self.root.destroy()

    def reveal(self):
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(1500, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()

    # -- actions ----------------------------------------------------------------------------------
    def current_tree(self) -> SessionTree:
        return self.tree_before if self.nb.index("current") == 0 else self.tree_all

    def update_buttons(self):
        n = len(self.current_tree().selected())
        self.open_btn.configure(text=f"Reopen selected ({n})" if n else "Reopen selected")
        self.open_btn.state(["!disabled"] if n and not self.scanning else ["disabled"])

    def show_details(self, c: Candidate | None):
        if c is None:
            self.detail_var.set("")
            return
        why = "; ".join(c.reasons) if c.reasons else ""
        status = f"status when last seen: {c.status_at_end}" if c.status_at_end else ""
        parts = [f"{c.env.label} · {c.session_id}", c.cwd, why, status]
        self.detail_var.set("   ·   ".join(p for p in parts if p))

    def _claude_cmds(self) -> dict[str, str]:
        from claude_reopen.launch import claude_commands

        return claude_commands(self.scans)

    def _open(self, cands: list[Candidate]):
        from claude_reopen.launch import open_sessions

        if not cands:
            return
        try:
            results = open_sessions(cands, config.load(), self._claude_cmds())
        except Exception as exc:
            log.exception("open failed")
            messagebox.showerror("claude-reopen", f"Could not open the sessions:\n{exc}")
            return
        errors = [r for r in results if r.startswith("ERROR")]
        log.info("reopen: %s", results)
        ok = {c.key for c in cands if not any(c.session_id[:8] in e for e in errors)}
        now = now_ms()
        self.tree_before.mark_state(ok, ST_REOPENED, now)
        self.tree_all.mark_state(ok, ST_REOPENED, now)
        self.status_var.set(f"Opened {len(ok)} session(s)." + (f" {len(errors)} failed." if errors else ""))
        if errors:
            messagebox.showwarning("claude-reopen", "\n".join(errors))

    def open_selected(self):
        self._open(self.current_tree().selected())

    def open_one(self, c: Candidate):
        self._open([c])

    def copy_cmd(self):
        tree = self.current_tree()
        c = tree.rows.get(tree.tree.focus())
        if c is None:
            self.status_var.set("Click a session first.")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(copy_command(c, self._claude_cmds().get(c.env.env_id, "claude")))
        self.status_var.set("Command copied to the clipboard.")

    def dismiss(self):
        from claude_reopen.detect.store import Store

        tree = self.current_tree()
        cands = tree.selected()
        if not cands:
            c = tree.rows.get(tree.tree.focus())
            cands = [c] if c is not None else []
        if not cands:
            self.status_var.set("Select sessions to dismiss.")
            return
        Store().mark_dismissed([c.key for c in cands], now_ms())
        keys = {c.key for c in cands}
        self.tree_before.mark_state(keys, ST_DISMISSED, now_ms())
        self.tree_all.mark_state(keys, ST_DISMISSED, now_ms())
        self.status_var.set(f"Dismissed {len(cands)} session(s); they won't be offered again.")

    def open_settings(self):
        from claude_reopen.gui.settings import SettingsDialog

        SettingsDialog(self.root, self.scans, on_saved=self.refresh)


def run_gui(autostart: bool = False) -> int:
    if sys.platform == "darwin" and tk.TkVersion < 8.6:
        msg = (f"claude-reopen: this Python uses Tk {tk.TkVersion} (Apple's system Python), which does not work "
               "on current macOS. Use Python from python.org, or Homebrew Python with `brew install python-tk`. "
               "The CLI works regardless: `claude-reopen list`, `claude-reopen open`.")
        log.error(msg)
        print(msg, file=sys.stderr)
        return 2
    _dpi_aware()
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"claude-reopen: cannot open a window ({exc}). Use `claude-reopen list` / `open` instead.",
              file=sys.stderr)
        return 2
    if autostart:
        root.withdraw()
    App(root, autostart)
    root.mainloop()
    return 0
