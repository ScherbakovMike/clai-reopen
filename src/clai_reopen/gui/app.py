"""The clai-reopen window (Tkinter), following the design canvas:

header (title, restart summary, Rescan, Settings) · view switch + search · one-line filter toolbar
(agents · environments · status, all on by default) · session list grouped by environment (or by
day) · footer with the selection summary and the Reopen action.
"""

from __future__ import annotations

import datetime as dt
import logging
import queue
import sys
import threading
import tkinter as tk
from collections.abc import Callable
from tkinter import messagebox

from clai_reopen import config
from clai_reopen import tools as tools_mod
from clai_reopen.gui.sessionlist import Group, Row, SessionList, project_name
from clai_reopen.gui.theme import Theme, apply_window_chrome, build_theme, make_icon
from clai_reopen.gui.widgets import RoundButton, SearchBox, Segmented, icon
from clai_reopen.model import (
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
from clai_reopen.util import fmt_delta

log = logging.getLogger(__name__)

APP_TITLE = "clai-reopen"
HEADLINE = "Restore CLI sessions"
COMPACT_BELOW = 760
ALL_VIEW_LIMIT = 400

# status chips per view: (key, label)
STATUS_BEFORE = [("working", "Was working"), ("open", "Was open"), ("likely", "Probably open"), ("recent", "Recent")]
STATUS_ALL = [("running", "Running"), ("interrupted", "Interrupted"), ("ended", "Ended")]


# -- presentation helpers (pure) ------------------------------------------------------------------
def pill_for(c: Candidate) -> tuple[str, str, str]:
    """(pill kind, long label, short label)."""
    if c.state == ST_RUNNING:
        return "running", "Running now", "Running"
    if c.state == ST_REOPENED:
        return "reopened", "Reopened", "Reopened"
    if c.state == ST_DISMISSED:
        return "ended", "Not offered", "Hidden"
    if c.state == ST_CLOSED:
        return "ended", "Ended", "Ended"
    if c.tier == TIER_A and c.status_at_end == "busy":
        return "working", "Was working", "Working"
    if c.tier == TIER_A:
        return "open", "Was open", "Open"
    if c.tier == TIER_B:
        return "likely", "Probably open", "Likely"
    if c.tier == TIER_C:
        return "recent", "Recently active", "Recent"
    return "ended", "Ended", "Ended"


def status_key(c: Candidate, view: int) -> str:
    if view == 0:
        kind = pill_for(c)[0]
        return kind if kind in ("working", "open", "likely", "recent") else "running"
    if c.state in (ST_RUNNING, ST_REOPENED):
        return "running"
    if c.state == ST_INTERRUPTED:
        return "interrupted"
    return "ended"


def when_before_restart(last_ms: int, end_ms: int) -> str:
    if not last_ms:
        return ""
    if last_ms <= end_ms:
        d = end_ms - last_ms
        return "just before restart" if d < 60_000 else f"{fmt_delta(d)} before restart"
    return when_ago(last_ms)


def when_ago(ms: int, now: int | None = None) -> str:
    if not ms:
        return ""
    now = now or now_ms()
    d = now - ms
    t = dt.datetime.fromtimestamp(ms / 1000)
    n = dt.datetime.fromtimestamp(now / 1000)
    if d < 60_000:
        return "just now"
    if d < 3_600_000:
        return f"{d // 60_000} min ago"
    if t.date() == n.date():
        return t.strftime("%H:%M")
    if (n.date() - t.date()).days == 1:
        return "yesterday " + t.strftime("%H:%M")
    if t.year == n.year:
        return f"{t.day} {t:%b}"
    return f"{t.day} {t:%b %Y}"


def day_bucket(ms: int, now: int | None = None) -> str:
    now = now or now_ms()
    t = dt.datetime.fromtimestamp(ms / 1000).date()
    n = dt.datetime.fromtimestamp(now / 1000).date()
    days = (n - t).days
    if days <= 0:
        return "Today"
    if days == 1:
        return "Yesterday"
    if days < 7:
        return "Earlier this week"
    if days < 31:
        return "Earlier this month"
    return "Older"


def sentence(s: str) -> str:
    return s[:1].upper() + s[1:] if s else s


def matches(c: Candidate, q: str) -> bool:
    if not q:
        return True
    q = q.lower()
    hay = " ".join((c.title, c.cwd, c.last_prompt, c.git_branch, c.env.label, c.session_id,
                    tools_mod.label(c.tool))).lower()
    return all(part in hay for part in q.split())


def restart_phrase(ms: int, now: int | None = None) -> str:
    if not ms:
        return ""
    now = now or now_ms()
    t = dt.datetime.fromtimestamp(ms / 1000)
    n = dt.datetime.fromtimestamp(now / 1000)
    if t.date() == n.date():
        return f"today at {t:%H:%M}"
    if (n.date() - t.date()).days == 1:
        return f"yesterday at {t:%H:%M}"
    return f"on {t.day} {t:%b} at {t:%H:%M}"


def join_labels(labels: list[str]) -> str:
    labels = list(dict.fromkeys(labels))
    if len(labels) <= 1:
        return "".join(labels)
    return ", ".join(labels[:-1]) + " and " + labels[-1]


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def copy_command(c: Candidate, cmd: str = "") -> str:
    """A command the user can paste into a terminal to resume the session themselves."""
    from clai_reopen.launch.spec import LaunchItem

    line = LaunchItem(c.env, c.session_id, c.cwd, c.title, cmd=cmd or c.tool, tool=c.tool).command_line()
    if c.env.kind == "wsl" and c.env.distro:
        user = f" -u {c.env.user}" if c.env.user else ""
        return f'wsl.exe -d {c.env.distro}{user} --cd "{c.cwd}" -e {c.env.login_shell or "bash"} -lic "{line}"'
    if c.env.kind == "windows":
        return f'cd "{c.cwd}"; {line}'
    return f"cd '{c.cwd}' && {line}"


def _dpi_aware() -> None:
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass


# -- the window -----------------------------------------------------------------------------------
class App:
    def __init__(self, root: tk.Tk, autostart: bool = False, demo: bool = False, theme: str | None = None,
                 scanner: Callable[[Callable[[str], None]], list[EnvScan]] | None = None, view: int = 0):
        self.root = root
        self.autostart = autostart
        self.demo = demo
        self.cfg = config.load()
        self.t: Theme = build_theme(root, theme or self.cfg.get("theme", "auto"))
        self.scanner = scanner or (self._demo_scan if demo else self._real_scan)
        self.scans: list[EnvScan] = []
        self.q: queue.Queue = queue.Queue()
        self.scanning = False
        self._retried = False
        self.view = view  # 0 = before restart, 1 = all sessions
        self.view_pinned = view == 1
        self.query = ""
        # sources switched off in the filter toolbar; empty = everything shown (the default)
        self.hidden: dict[str, set] = {"agent": set(), "env": set(), "status": set()}
        self.checked_by_view: dict[int, set] = {0: set(), 1: set()}
        self.compact: bool | None = None
        self.status_job = None
        self._filter_mode: str | None = None

        t, c, px = self.t, self.t.c, self.t.px
        apply_window_chrome(root, t)
        root.title(APP_TITLE)
        try:
            self._icon = make_icon(root, c["accent"])
            root.iconphoto(True, self._icon)
        except tk.TclError:
            pass
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        w, h = min(px(1120), sw - px(60)), min(px(800), sh - px(100))
        root.geometry(f"{w}x{h}")
        root.minsize(min(px(480), w), min(px(460), h))

        self._build()
        root.bind("<Configure>", self._on_root_configure)
        root.bind("<Escape>", self._escape)
        root.bind("<Control-Return>", lambda e: self.open_selected())
        root.bind("<F5>", lambda e: self.refresh())
        root.bind("<Control-f>", lambda e: self.search.focus())
        root.bind("<Control-a>", lambda e: self._select_all_shortcut())
        root.bind("<Control-Key-1>", lambda e: self.set_view(0))
        root.bind("<Control-Key-2>", lambda e: self.set_view(1))
        self.root.after(100, self.poll)
        self.refresh()

    # -- layout -----------------------------------------------------------------------------------
    def _build(self):
        t, c, px, f = self.t, self.t.c, self.t.px, self.t.fonts
        root = self.root
        self.header = tk.Frame(root, bg=c["window"])
        self.header.pack(fill="x", padx=px(28), pady=(px(22), px(6)))
        self.header.columnconfigure(0, weight=1)
        left = tk.Frame(self.header, bg=c["window"])
        left.grid(row=0, column=0, sticky="nw")
        self.h1 = tk.Label(left, text=HEADLINE, font=f["h1"], fg=c["text"], bg=c["window"], anchor="w")
        self.h1.pack(anchor="w")
        self.sub = tk.Label(left, text="Looking for sessions…", font=f["sub"], fg=c["muted"], bg=c["window"],
                            anchor="w", justify="left")
        self.sub.pack(anchor="w", pady=(px(4), 0))
        self.warn = tk.Label(left, text="", font=f["small"], fg=c["warning"], bg=c["window"], anchor="w",
                             justify="left")
        buttons = tk.Frame(self.header, bg=c["window"])
        buttons.grid(row=0, column=1, sticky="ne")
        self.rescan_btn = RoundButton(buttons, t, "Rescan", self.refresh, icon_name="refresh",
                                      tooltip="Look for sessions again (F5)")
        self.rescan_btn.pack(side="left", padx=(0, px(8)))
        RoundButton(buttons, t, "", self.open_settings, icon_name="gear", tooltip="Settings").pack(side="left")

        self.toolbar = tk.Frame(root, bg=c["window"])
        self.toolbar.pack(fill="x", padx=px(28), pady=(px(10), px(10)))
        self.seg = Segmented(self.toolbar, t, ["Before restart", "All sessions"], self.set_view)
        self.search = SearchBox(self.toolbar, t, "Filter by title, folder or prompt", self._on_search)
        self.filterbar = tk.Frame(root, bg=c["window"], height=px(30))
        self.filterbar.pack(fill="x", padx=px(28), pady=(0, px(12)))
        tk.Frame(root, bg=c["border"], height=1).pack(fill="x")

        self.footer = tk.Frame(root, bg=c["chrome"])
        self.footer.pack(side="bottom", fill="x")
        tk.Frame(self.footer, bg=c["border"], height=1).pack(side="top", fill="x")
        inner = self.footer_inner = tk.Frame(self.footer, bg=c["chrome"])
        inner.pack(fill="x", padx=px(28), pady=px(12))
        self.sel_label = tk.Label(inner, text="", font=f["body"], fg=c["group"], bg=c["chrome"])
        self.sel_label.pack(side="left")
        self.sel_all = RoundButton(inner, t, "Select all", lambda: self.list.set_all(True), kind="link",
                                   bg=c["chrome"], font=f["body_bold"], height=24)
        self.sel_none = RoundButton(inner, t, "None", lambda: self.list.set_all(False), kind="link",
                                    bg=c["chrome"], font=f["body_bold"], height=24)
        self.open_btn = RoundButton(inner, t, "Reopen", self.open_selected, kind="primary", icon_name="terminal",
                                    bg=c["chrome"], height=40)
        self.open_btn.pack(side="right")
        self.dismiss_btn = RoundButton(inner, t, "Don't offer again", self.dismiss, bg=c["chrome"], height=40,
                                       font=f["button2"], tooltip="Hide the selected sessions from this list")
        self.dismiss_btn.pack(side="right", padx=(0, px(10)))
        self.status = tk.Label(inner, text="", font=f["body"], fg=c["success"], bg=c["chrome"], anchor="e")
        self.status.pack(side="right", padx=(0, px(16)))

        self.body = tk.Frame(root, bg=c["window"])
        self.body.pack(fill="both", expand=True)
        self.list = SessionList(self.body, t, self._on_list_change, self.open_one, self._context_menu)
        self.empty = tk.Frame(self.body, bg=c["window"])
        self._build_empty()
        self.list.pack(fill="both", expand=True)
        self._apply_compact(force=True)
        self._update_footer()

    def _build_empty(self):
        t, c, px, f = self.t, self.t.c, self.t.px, self.t.fonts
        box = tk.Frame(self.empty, bg=c["window"])
        box.place(relx=0.5, rely=0.42, anchor="center")
        cv = tk.Canvas(box, width=px(56), height=px(56), bg=c["window"], highlightthickness=0)
        bg, fg, _ = t.pill("running")
        cv.create_oval(2, 2, px(54), px(54), fill=bg, outline=bg)
        icon(cv, "check", px(14), px(14), px(28), fg, width=px(3))
        cv.pack()
        self.empty_title = tk.Label(box, text="Nothing to reopen", font=f["empty"], fg=c["text"], bg=c["window"])
        self.empty_title.pack(pady=(px(12), px(4)))
        self.empty_text = tk.Label(box, text="", font=f["body"], fg=c["muted"], bg=c["window"], justify="center",
                                   wraplength=px(460))
        self.empty_text.pack()
        self.empty_btn = RoundButton(box, t, "Browse all sessions", lambda: self.set_view(1))
        self.empty_btn.pack(pady=(px(16), 0))

    def _on_root_configure(self, e):
        if e.widget is self.root:
            self._apply_compact()

    def _apply_compact(self, force: bool = False):
        px, f = self.t.px, self.t.fonts
        if force:
            self.root.update_idletasks()
        w = self.root.winfo_width() if self.root.winfo_ismapped() else px(1120)
        compact = w < px(COMPACT_BELOW)
        wrap = not compact and w < self.seg.winfo_reqwidth() + px(14 + 300) + 2 * px(28)
        self.sub.configure(wraplength=max(px(240), w - px(260)))
        self.warn.configure(wraplength=max(px(240), w - px(260)))
        key = (compact, wrap, self.view)
        if key != getattr(self, "_layout_key", None) or force:
            self._layout_key = key
            self.compact = compact
            side = px(18 if compact else 28)
            for frame in (self.header, self.toolbar, self.filterbar, self.footer_inner):
                frame.pack_configure(padx=side)
            self.h1.configure(font=f["h1_compact"] if compact else f["h1"])
            self.sub.configure(font=f["sub_compact"] if compact else f["sub"])
            for wdg in (self.seg, self.search):
                wdg.grid_forget()
            for col in range(3):
                self.toolbar.columnconfigure(col, weight=0)
            if compact or wrap:
                self.toolbar.columnconfigure(0, weight=1)
                self.seg.fill_width = compact
                self.seg.grid(row=0, column=0, sticky="ew" if compact else "w")
                self.search.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(px(10), 0))
                self.search.configure(width=1)
            else:
                self.toolbar.columnconfigure(1, weight=1)
                self.seg.fill_width = False
                self.seg.grid(row=0, column=0, sticky="w")
                self.search.grid(row=0, column=2, sticky="e")
                self.search.configure(width=px(320))
            if self.view == 0 and not compact:
                self.sel_all.pack(side="left", padx=(px(14), 0), after=self.sel_label)
                self.sel_none.pack(side="left", padx=(px(12), 0), after=self.sel_all)
            else:
                self.sel_all.pack_forget()
                self.sel_none.pack_forget()
            self.seg.redraw()
            self._update_footer()
            self._update_header()
        self._layout_filters(w)

    # -- filter toolbar ---------------------------------------------------------------------------
    def _pool(self, view: int) -> list[Candidate]:
        if view == 0:
            keep = (ST_INTERRUPTED, ST_REOPENED, ST_RUNNING)
            return [c for s in self.scans for c in s.candidates if c.state in keep]
        return [c for s in self.scans for c in s.sessions]

    def _filter_options(self) -> dict[str, list[tuple[str, str, int, tuple | None]]]:
        """{group: [(key, label, count, tile)]} for the chips of the current view."""
        pool = self._pool(self.view)
        t = self.t
        agents = []
        found_tools = [tl for tl in tools_mod.TOOLS
                       if any(tl.name in s.tools for s in self.scans) or any(c.tool == tl.name for c in pool)]
        for tl in found_tools:
            agents.append((tl.name, tl.label, sum(1 for c in pool if c.tool == tl.name), t.agent_tile(tl.name)))
        envs = [(s.env.env_id, s.env.label, sum(1 for c in pool if c.env.env_id == s.env.env_id), None)
                for s in self.scans]
        statuses = []
        for key, label in (STATUS_BEFORE if self.view == 0 else STATUS_ALL):
            n = sum(1 for c in pool if status_key(c, self.view) == key)
            if n or self.view == 1:
                statuses.append((key, label, n, None))
        return {"agent": agents if len(agents) > 1 else [], "env": envs if len(envs) > 1 else [],
                "status": statuses if len(statuses) > 1 else []}

    def _layout_filters(self, width: int | None = None):
        """One line of chips; if they don't fit, three dropdowns instead (always in compact mode)."""
        t, c, px = self.t, self.t.c, self.t.px
        fb = self.filterbar
        opts = self._filter_options() if self.scans else {"agent": [], "env": [], "status": []}
        width = width or (self.root.winfo_width() if self.root.winfo_ismapped() else px(1120))
        avail = width - 2 * px(18 if self.compact else 28)
        sig = (repr(opts), repr(sorted((g, sorted(v)) for g, v in self.hidden.items())), self.compact,
               self.t.name, avail // px(24))
        if sig == getattr(self, "_filter_sig", None):
            return
        self._filter_sig = sig
        for wdg in fb.winfo_children():
            wdg.destroy()
        groups = [g for g in ("agent", "env", "status") if opts[g]]
        any_hidden = any(self.hidden[g] for g in groups)
        if not groups:
            fb.pack_configure(pady=(0, px(4)))
            return
        fb.pack_configure(pady=(0, px(12)))
        chips = []
        for g in groups:
            for key, label, count, tile in opts[g]:
                on = key not in self.hidden[g]
                chips.append(RoundButton(fb, t, label, lambda g=g, k=key: self._toggle_filter(g, k),
                                         kind="chip" if on else "chip_off", height=28, count=str(count),
                                         font=t.fonts["chip"], tile=tile,
                                         tooltip=f"{'Hide' if on else 'Show'} {label} sessions"))
        need = sum(ch.winfo_reqwidth() + px(6) for ch in chips) + px(14) * len(groups) + px(80)
        mode = "chips" if (not self.compact and need <= avail) else "menus"
        self._filter_mode = mode
        if mode == "chips":
            first = True
            i = 0
            for g in groups:
                if not first:
                    tk.Frame(fb, bg=c["border"], width=1, height=px(16)).pack(side="left", padx=px(7))
                first = False
                for _ in opts[g]:
                    chips[i].pack(side="left", padx=(0, px(6)))
                    i += 1
        else:
            for ch in chips:
                ch.destroy()
            names = {"agent": ("All agents", "agents"), "env": ("Everywhere", "places"),
                     "status": ("Any status", "statuses")}
            for g in groups:
                shown = [o for o in opts[g] if o[0] not in self.hidden[g]]
                all_label, noun = names[g]
                if len(shown) == len(opts[g]):
                    text, kind = all_label, "chip"
                elif len(shown) == 1:
                    text, kind = shown[0][1], "chip_on"
                else:
                    text, kind = f"{len(shown)} {noun}", "chip_on"
                tile = shown[0][3] if (g == "agent" and len(shown) == 1) else None
                btn = RoundButton(fb, t, text, None, kind=kind, height=28, font=t.fonts["chip"], dropdown=True,
                                  tile=tile)
                btn.command = lambda g=g, b=btn: self._filter_menu(g, b, opts[g])
                btn.pack(side="left", padx=(0, px(6)))
        if any_hidden:
            RoundButton(fb, t, "Show all", self._clear_filters, kind="link", font=t.fonts["small_bold"],
                        height=28).pack(side="right")

    def _filter_menu(self, group: str, button: tk.Widget, options):
        m = tk.Menu(self.root, tearoff=0, font=self.t.fonts["body"])
        self._menu_vars = []
        for key, label, count, _tile in options:
            var = tk.BooleanVar(value=key not in self.hidden[group])
            self._menu_vars.append(var)
            m.add_checkbutton(label=f"{label}   {count}", variable=var,
                              command=lambda k=key: self._toggle_filter(group, k))
        try:
            m.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height() + self.t.px(4))
        finally:
            m.grab_release()

    def _toggle_filter(self, group: str, key: str):
        s = self.hidden[group]
        if key in s:
            s.discard(key)
        else:
            s.add(key)
        self.render()

    def _clear_filters(self):
        for s in self.hidden.values():
            s.clear()
        self.render()

    def _visible(self, c: Candidate) -> bool:
        return (c.tool not in self.hidden["agent"] and c.env.env_id not in self.hidden["env"]
                and status_key(c, self.view) not in self.hidden["status"] and matches(c, self.query))

    # -- scanning ---------------------------------------------------------------------------------
    def _real_scan(self, progress: Callable[[str], None]) -> list[EnvScan]:
        from clai_reopen.detect.scan import scan_all
        from clai_reopen.detect.store import Store
        from clai_reopen.sources import discover

        store = Store()
        cfg = config.load()
        return scan_all(cfg, store, discover(cfg, store), want_all=True, progress=progress)

    def _demo_scan(self, progress: Callable[[str], None]) -> list[EnvScan]:
        from clai_reopen.gui.demo import demo_scans

        return demo_scans()

    def refresh(self):
        if self.scanning:
            return
        self.scanning = True
        self.rescan_btn.configure_button(enabled=False)
        self.sub.configure(text="Looking for sessions…")
        threading.Thread(target=self._scan_thread, daemon=True).start()

    def _scan_thread(self):
        try:
            self.q.put(("done", self.scanner(lambda m: self.q.put(("progress", m)))))
        except Exception as exc:  # surfaced in the window
            log.exception("scan failed")
            self.q.put(("error", str(exc)))

    def poll(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "progress":
                    self.sub.configure(text=payload)
                elif kind == "done":
                    self.scanning = False
                    self.rescan_btn.configure_button(enabled=True)
                    self.on_scanned(payload)
                elif kind == "error":
                    self.scanning = False
                    self.rescan_btn.configure_button(enabled=True)
                    self.sub.configure(text=f"The scan failed: {payload}")
        except queue.Empty:
            pass
        self.root.after(150, self.poll)

    def on_scanned(self, scans: list[EnvScan]):
        self.scans = scans
        pre = {c.key for s in scans for c in s.candidates if c.preselect}
        self.checked_by_view = {0: pre, 1: set()}
        n_pre = len(pre)
        errors = [f"{s.env.label}: {e}" for s in scans for e in s.errors]
        log.info("scan done (autostart=%s): %d preselected, envs=%s, tools=%s, errors=%s", self.autostart, n_pre,
                 [s.env.env_id for s in scans], sorted({t for s in scans for t in s.tools}), errors)
        if self.view == 0 and not n_pre and not self.autostart and not self.view_pinned and not any(
                c.state == ST_INTERRUPTED for s in scans for c in s.candidates):
            self.view = 1
        self.seg.set(index=self.view)
        self._apply_compact(force=True)
        self.render()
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

    # -- views ------------------------------------------------------------------------------------
    def set_view(self, index: int):
        if index == self.view:
            self.seg.set(index=index)
            return
        self.checked_by_view[self.view] = set(self.list.checked)
        self.view = index
        self.hidden["status"].clear()  # statuses differ per view
        self.seg.set(index=index)
        self._apply_compact(force=True)
        self.render()

    def _on_search(self, text: str):
        self.query = text
        self.render()

    def _commands(self) -> dict:
        from clai_reopen.launch import claude_commands

        return claude_commands(self.scans)

    def _row(self, c: Candidate, scan: EnvScan, view: int, cmds: dict) -> Row:
        kind, long_label, short_label = pill_for(c)
        selectable = c.state in (ST_INTERRUPTED, ST_CLOSED, ST_DISMISSED)
        when = when_before_restart(c.last_active_ms, scan.prev_epoch_end_ms) if view == 0 else when_ago(c.last_active_ms)
        tool = tools_mod.get(c.tool)
        reasons = [sentence(r) for r in c.reasons]
        if c.status_at_end == "busy" and c.state == ST_INTERRUPTED:
            reasons.append(f"{tool.live_label()} was in the middle of a task")
        try:
            from clai_reopen.launch.spec import LaunchItem

            cmd = (cmds.get((c.env.env_id, c.tool)) or c.tool)
            line = LaunchItem(c.env, c.session_id, c.cwd, c.title, cmd=cmd, tool=c.tool).command_line()
            reasons.append(f"resumes with: {line}")
        except ValueError:
            pass
        badge = (c.env.label, c.env.kind) if view == 1 else None
        return Row(cand=c, pill_kind=kind, pill_text=long_label, pill_short=short_label, when=when,
                   selectable=selectable, why="  ·  ".join(reasons), env_badge=badge,
                   agent=tool.label, tile=self.t.agent_tile(c.tool))

    def _items_before(self, cmds: dict) -> tuple[list, int, int]:
        items: list = []
        shown = total = 0
        order = {ST_INTERRUPTED: 0, ST_REOPENED: 1, ST_RUNNING: 2}
        for s in self.scans:
            cands = [c for c in s.candidates if c.state in order]
            total += len(cands)
            cands = [c for c in cands if self._visible(c)]
            if not cands:
                continue
            cands.sort(key=lambda c: (order[c.state], {TIER_A: 0, TIER_B: 1, TIER_C: 2}.get(c.tier, 3),
                                      -c.last_active_ms))
            n_int = sum(1 for c in cands if c.state == ST_INTERRUPTED)
            n_back = len(cands) - n_int
            count = f"{n_int} to reopen" if n_int else "nothing to reopen"
            if n_back:
                count += f" · {n_back} already running"
            items.append(Group(s.env.env_id, s.env.label, count, icon="monitor"))
            items += [self._row(c, s, 0, cmds) for c in cands]
            shown += len(cands)
        return items, shown, total

    def _items_all(self, cmds: dict) -> tuple[list, int, int]:
        pairs = [(c, s) for s in self.scans for c in s.sessions]
        total = len(pairs)
        pairs = [(c, s) for c, s in pairs if self._visible(c)]
        pairs.sort(key=lambda p: -p[0].last_active_ms)
        pairs = pairs[:ALL_VIEW_LIMIT]
        items: list = []
        bucket = None
        now = now_ms()
        for c, s in pairs:
            b = day_bucket(c.last_active_ms, now)
            if b != bucket:
                bucket = b
                n = sum(1 for cc, _ in pairs if day_bucket(cc.last_active_ms, now) == b)
                items.append(Group(f"day:{b}", b, plural(n, "session"), icon=None, selectable=False))
            items.append(self._row(c, s, 1, cmds))
        return items, len(pairs), total

    def render(self):
        cmds = self._commands()
        items, shown, total = self._items_before(cmds) if self.view == 0 else self._items_all(cmds)
        self.list.set_items(items, self.checked_by_view.get(self.view, set()))
        filtered = self.query or any(self.hidden.values())
        self.search.set_count(plural(shown, "match").replace("matchs", "matches") if self.query else "")
        n_before = sum(1 for s in self.scans for c in s.candidates if c.state == ST_INTERRUPTED)
        n_all = sum(len(s.sessions) for s in self.scans)
        self.seg.set(labels=[f"Before restart  {n_before}", f"All sessions  {n_all}"])
        self._layout_filters()
        empty = not items and not self.scanning and (self.view == 0 or filtered)
        if empty:
            self.list.pack_forget()
            if filtered:
                self.empty_title.configure(text="No matches")
                self.empty_text.configure(text=f"{plural(total, 'session')} {'is' if total == 1 else 'are'} "
                                               "hidden by the search or the filters.")
                self.empty_btn.configure_button(text="Show all")
                self.empty_btn.command = self._show_everything
            else:
                self.empty_title.configure(text="Nothing to reopen")
                self.empty_text.configure(
                    text="Every session that was open before the restart is running again, "
                         "or none were open. You can still reopen any session from the full list.")
                self.empty_btn.configure_button(text="Browse all sessions")
                self.empty_btn.command = lambda: self.set_view(1)
            self.empty.pack(fill="both", expand=True)
        else:
            self.empty.pack_forget()
            self.list.pack(fill="both", expand=True)
        self._update_header(shown=shown, total=total)
        self._update_footer()

    def _show_everything(self):
        self.search.clear()
        self.query = ""
        self._clear_filters()

    def _update_header(self, shown: int | None = None, total: int | None = None):
        if self.scanning or not hasattr(self, "list"):
            return
        c = self.t.c
        scans = self.scans
        errors = [f"Couldn't read {s.env.label}: {e}" for s in scans for e in s.errors]
        filtered = bool(self.query or any(self.hidden.values()))
        if self.view == 0:
            groups = [s for s in scans if any(x.state == ST_INTERRUPTED for x in s.candidates)]
            interrupted = [x for s in scans for x in s.candidates if x.state == ST_INTERRUPTED]
            n = len(interrupted)
            agents = [tools_mod.label(t.name) for t in tools_mod.TOOLS if any(x.tool == t.name for x in interrupted)]
            ref = groups[0] if groups else (scans[0] if scans else None)
            when = restart_phrase(ref.epoch_ms) if ref else ""
            who = "Your PC" if ref and ref.env.kind != "wsl" else (ref.env.label if ref else "")
            if n and self.compact:
                text = f"Restarted {when} · {plural(n, 'session')} {'was' if n == 1 else 'were'} open"
            elif n and len(agents) > 1:
                text = (f"{who} restarted {when}. {plural(n, 'session')} from {join_labels(agents)} were open in "
                        f"{join_labels([s.env.label for s in groups])}.")
            elif n:
                text = (f"{who} restarted {when}. These sessions were open in "
                        f"{join_labels([s.env.label for s in groups])}.")
            else:
                text = f"No interrupted sessions since the restart {when}." if when else "No sessions found yet."
        else:
            total_all = sum(len(s.sessions) for s in scans)
            running = sum(1 for s in scans for x in s.sessions if x.state == ST_RUNNING)
            days = self.cfg.get("all_days", 30)
            if filtered and shown is not None:
                text = f"Showing {shown} of {plural(total_all, 'session')} from the last {days} days"
            else:
                text = f"{plural(total_all, 'session')} in the last {days} days · {running} running now"
                if not self.compact:
                    text += " · " + ", ".join(s.env.label for s in scans)
        self.sub.configure(text=text, fg=c["muted"])
        if errors:
            self.warn.configure(text="  ".join(errors))
            self.warn.pack(anchor="w", pady=(self.t.px(4), 0))
        else:
            self.warn.pack_forget()

    def _on_list_change(self):
        self.checked_by_view[self.view] = set(self.list.checked)
        self._update_footer()

    def _update_footer(self):
        if not hasattr(self, "list"):
            return
        n = len(self.list.checked)
        selectable = sum(1 for r in self.list.rows() if r.selectable)
        if self.view == 0:
            self.sel_label.configure(text=f"{n} of {selectable} selected" if not self.compact else f"{n} of {selectable}")
        else:
            self.sel_label.configure(text=f"{n} selected" if n else (
                "Nothing selected" if self.compact else "Nothing selected · double-click a session to reopen it"))
        label = (f"Reopen {n}" if self.compact else f"Reopen {plural(n, 'session')}") if n else "Reopen"
        self.open_btn.configure_button(text=label, enabled=n > 0)
        self.dismiss_btn.configure_button(text="Don't offer" if self.compact else "Don't offer again", enabled=n > 0)

    # -- actions ----------------------------------------------------------------------------------
    def _open(self, cands: list[Candidate]):
        if not cands:
            return
        if self.demo:
            results = [f"demo: would reopen {c.session_id[:8]}" for c in cands]
        else:
            from clai_reopen.launch import open_sessions

            try:
                results = open_sessions(cands, config.load(), self._commands())
            except Exception as exc:
                log.exception("open failed")
                messagebox.showerror(APP_TITLE, f"Could not open the sessions:\n{exc}", parent=self.root)
                return
        log.info("reopen: %s", results)
        errors = [r for r in results if r.startswith("ERROR")]
        ok = {c.key for c in cands if not any(c.session_id[:8] in e for e in errors)}
        for s in self.scans:
            for c in [*s.candidates, *s.sessions]:
                if c.key in ok:
                    c.state = ST_REOPENED
        self.list.update_rows(ok, "reopened", "Reopened", "Reopened")
        where = "Windows Terminal" if sys.platform == "win32" else "your terminal"
        self.flash(f"Opened {plural(len(ok), 'session')} in {where}." if not self.demo
                   else f"Demo mode: {plural(len(ok), 'session')} would open in {where}.")
        if errors:
            messagebox.showwarning(APP_TITLE, "\n".join(errors), parent=self.root)

    def open_selected(self):
        self._open(self.list.selected())

    def open_one(self, c: Candidate):
        self._open([c])

    def dismiss(self, cands: list[Candidate] | None = None):
        cands = cands if cands is not None else self.list.selected()
        if not cands:
            return
        if not self.demo:
            from clai_reopen.detect.store import Store

            Store().mark_dismissed([c.key for c in cands], now_ms())
        keys = {c.key for c in cands}
        for s in self.scans:
            for c in [*s.candidates, *s.sessions]:
                if c.key in keys:
                    c.state = ST_DISMISSED
        self.list.update_rows(keys, "ended", "Not offered", "Hidden")
        self.flash(f"{plural(len(cands), 'session')} won't be offered again.")

    def flash(self, text: str, error: bool = False):
        c = self.t.c
        self.status.configure(text=text, fg=c["error"] if error else c["success"])
        if self.status_job:
            self.root.after_cancel(self.status_job)
        self.status_job = self.root.after(8000, lambda: self.status.configure(text=""))

    def _copy(self, text: str, what: str):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.flash(f"{what} copied.")

    def _context_menu(self, c: Candidate, e: tk.Event):
        t = self.t
        m = tk.Menu(self.root, tearoff=0, font=t.fonts["body"])
        can_open = c.state in (ST_INTERRUPTED, ST_CLOSED, ST_DISMISSED)
        m.add_command(label="Reopen this session", command=lambda: self.open_one(c),
                      state="normal" if can_open else "disabled")
        m.add_separator()
        cmd = copy_command(c, self._commands().get((c.env.env_id, c.tool), c.tool))
        m.add_command(label="Copy resume command", command=lambda: self._copy(cmd, "Resume command"))
        m.add_command(label="Copy folder path", command=lambda: self._copy(c.cwd, "Folder path"))
        m.add_command(label="Copy session ID", command=lambda: self._copy(c.session_id, "Session ID"))
        if c.state == ST_INTERRUPTED:
            m.add_separator()
            m.add_command(label="Don't offer again", command=lambda: self.dismiss([c]))
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def _select_all_shortcut(self):
        if self.root.focus_get() is self.search.entry:
            return None
        self.list.set_all(True)
        return "break"

    def _escape(self, _e):
        if self.search.value():
            self.search.clear()
        else:
            self.root.destroy()

    def open_settings(self):
        from clai_reopen.gui.settings import SettingsDialog

        SettingsDialog(self.root, self.t, self.scans, on_saved=self.refresh, demo=self.demo)


def run_gui(autostart: bool = False, demo: bool = False, theme: str | None = None, view: str = "before") -> int:
    if sys.platform == "darwin" and tk.TkVersion < 8.6:
        msg = (f"clai-reopen: this Python uses Tk {tk.TkVersion} (Apple's system Python), which does not work "
               "on current macOS. Use Python from python.org, or Homebrew Python with `brew install python-tk`. "
               "The CLI works regardless: `clai-reopen list`, `clai-reopen open`.")
        log.error(msg)
        print(msg, file=sys.stderr)
        return 2
    _dpi_aware()
    try:
        root = tk.Tk(className="clai-reopen")
    except tk.TclError as exc:
        print(f"clai-reopen: cannot open a window ({exc}). Use `clai-reopen list` / `open` instead.",
              file=sys.stderr)
        return 2
    if autostart:
        root.withdraw()
    App(root, autostart=autostart, demo=demo, theme=theme, view=1 if view == "all" else 0)
    root.mainloop()
    return 0


__all__ = ["App", "run_gui", "copy_command", "project_name"]
