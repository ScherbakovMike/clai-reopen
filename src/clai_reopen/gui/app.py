"""The clai-reopen window (Tkinter), top to bottom:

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
import traceback
from collections.abc import Callable
from tkinter import messagebox

from clai_reopen import __version__, config, i18n
from clai_reopen import tools as tools_mod
from clai_reopen import tray as tray_mod
from clai_reopen.convert.fork import fork_and_launch
from clai_reopen.detect.recheck import recheck_before_launch
from clai_reopen.gui import x11
from clai_reopen.gui.backupview import (
    BACKUPS,
    BK_CURRENT,
    BK_STALE,
    STATUS_BACKUP,
    BackupsView,
    backup_status_key,
)
from clai_reopen.gui.sessionlist import Group, Row, SessionList, project_name
from clai_reopen.gui.theme import Theme, apply_window_chrome, build_theme, load_icons, refresh_fonts, retheme
from clai_reopen.gui.widgets import (
    LinkLabel,
    RoundButton,
    SearchBox,
    Segmented,
    Tooltip,
    fit_text,
    has_focus,
    icon,
)
from clai_reopen.i18n import N_, _, day_month, join_and, ngettext, pgettext
from clai_reopen.launch.resume import copy_command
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
from clai_reopen.tray import Tray
from clai_reopen.util import fmt_delta

log = logging.getLogger(__name__)

APP_TITLE = "clai-reopen"
HEADLINE = N_("Restore CLI sessions")
COMPACT_BELOW = 760
ALL_VIEW_LIMIT = 400
CONFIRM_ABOVE = 10  # ask before opening more sessions than this at once
# new versions: the first check a little after start, then hourly (GitHub itself is asked when the last check
# is older than update.START_CHECK_AGE_S at the first, update.CHECK_INTERVAL_S after that)
UPDATE_FIRST_MS, UPDATE_EVERY_MS = 20_000, 3_600_000
MINIMIZED_CHECK_MS = 500  # GNOME minimizes without unmapping the window: ask the window manager (x11.py)
TRAY_WAIT_MS, TRAY_POLL_MS = 60_000, 2_000  # at sign-in the taskbar or panel may come up after the first scan
SELECTABLE = (ST_INTERRUPTED, ST_CLOSED, ST_DISMISSED)  # states that can be reopened

# status chips per view: (key, label); the labels are translated where they are shown
STATUS_BEFORE = [("working", N_("Was working")), ("open", N_("Was open")), ("likely", N_("Probably open")),
                 ("recent", N_("Recent"))]
STATUS_ALL = [("running", N_("Running")), ("interrupted", N_("Interrupted")), ("ended", N_("Ended"))]
FilterOption = tuple[str, str, int, tuple[str, str] | None]  # (key, label, count, agent tile)


# -- presentation helpers (pure) ------------------------------------------------------------------
def pill_for(c: Candidate) -> tuple[str, str, str]:
    """(pill kind, long label, short label)."""
    # the short labels show when the window is narrow
    if c.state == ST_RUNNING:
        return "running", _("Running now"), _("Running")
    if c.state == ST_REOPENED:
        return "reopened", _("Reopened"), _("Reopened")
    if c.state == ST_DISMISSED:
        return "ended", _("Not offered"), _("Hidden")
    if c.state == ST_CLOSED:
        return "ended", _("Ended"), _("Ended")
    if c.tier == TIER_A and c.status_at_end == "busy":
        return "working", _("Was working"), _("Working")
    if c.tier == TIER_A:
        return "open", _("Was open"), pgettext("session state", "Open")
    if c.tier == TIER_B:
        return "likely", _("Probably open"), _("Likely")
    if c.tier == TIER_C:
        return "recent", _("Recently active"), _("Recent")
    return "ended", _("Ended"), _("Ended")


def status_key(c: Candidate, view: int) -> str:
    if view == BACKUPS:
        return backup_status_key(c)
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
        return _("just before restart") if d < 60_000 else _("{time} before restart").format(time=fmt_delta(d))
    return when_ago(last_ms)


def when_ago(ms: int, now: int | None = None) -> str:
    if not ms:
        return ""
    now = now or now_ms()
    d = now - ms
    t = dt.datetime.fromtimestamp(ms / 1000)
    n = dt.datetime.fromtimestamp(now / 1000)
    if d < 60_000:
        return _("just now")
    if d < 3_600_000:
        return _("{n} min ago").format(n=d // 60_000)
    if t.date() == n.date():
        return t.strftime("%H:%M")
    if (n.date() - t.date()).days == 1:
        return _("yesterday {time}").format(time=f"{t:%H:%M}")
    if t.year == n.year:
        return day_month(t.day, t.month)
    return day_month(t.day, t.month, t.year)


def day_bucket(ms: int, now: int | None = None) -> str:
    now = now or now_ms()
    t = dt.datetime.fromtimestamp(ms / 1000).date()
    n = dt.datetime.fromtimestamp(now / 1000).date()
    days = (n - t).days
    if days <= 0:
        return _("Today")
    if days == 1:
        return _("Yesterday")
    if days < 7:
        return _("Earlier this week")
    if days < 31:
        return _("Earlier this month")
    return _("Older")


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
        # i18n: completes "Your PC restarted {when}."
        return _("today at {time}").format(time=f"{t:%H:%M}")
    if (n.date() - t.date()).days == 1:
        # i18n: completes "Your PC restarted {when}."
        return _("yesterday at {time}").format(time=f"{t:%H:%M}")
    # i18n: completes "Your PC restarted {when}."; {date} is like "8 Dec"
    return _("on {date} at {time}").format(date=day_month(t.day, t.month), time=f"{t:%H:%M}")


def join_labels(labels: list[str]) -> str:
    """ "a", "a and b", "a, b and c" (in the window's language)."""
    return join_and(labels)


def plural(n: int, word: str) -> str:
    """English only (the window uses ngettext)."""
    return f"{n} {word}" + ("" if n == 1 else "s")


def _dpi_aware() -> None:
    """Windows: sharp text on scaled displays, and our own taskbar button and icon when run by
    python(w).exe (without an app id, Windows groups the window under Python and shows Python's icon)."""
    if sys.platform == "win32":
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("io.github.clai-reopen")
        except (AttributeError, OSError):
            pass


# -- the window -----------------------------------------------------------------------------------
class App(BackupsView):
    def __init__(self, root: tk.Tk, autostart: bool = False, demo: bool = False, theme: str | None = None,
                 scanner: Callable[[Callable[[str], None]], list[EnvScan]] | None = None, view: int = 0,
                 resident: bool = False, tray_factory: Callable[..., Tray | None] | None = None,
                 offer: bool = True, update_checker: Callable[..., object] | None = None):
        self.root = root
        self.autostart = autostart
        # offer=False (an agent started again after an update): a hidden autostart window never shows
        # itself; it waits in the tray until it is opened from there
        self.offer = offer
        self.demo = demo
        # resident: this process keeps running after the window closes (the sign-in agent), so closing the
        # window only hides it into the tray
        self.resident = resident
        self.tray: Tray | None = None
        self._tray_factory = tray_factory  # None: no tray (tests, or the caller decided)
        self.hidden_to_tray = False
        self.stop_agent = False  # Quit from the tray: the agent stops too (until the next sign-in)
        self._zoomed = False
        self.cfg = config.load()
        i18n.set_language(i18n.resolve(self.cfg.get("language")))  # before any text is made
        self.t: Theme = build_theme(root, theme or self.cfg.get("theme", "auto"))
        self._theme_setting = self.cfg.get("theme", "auto")  # a change in Settings applies at once
        self.scanner = scanner or (self._demo_scan if demo else self._real_scan)
        self.scans: list[EnvScan] = []
        self.q: queue.Queue = queue.Queue()
        self.scanning = False
        self._retried = False
        self.view = view  # 0 = before restart, 1 = all sessions, 2 = backups
        self.view_pinned = view in (1, BACKUPS)
        self.query = ""
        # sources switched off in the filter toolbar; empty = everything shown (the default)
        self.hidden: dict[str, set] = {"agent": set(), "env": set(), "status": set()}
        self.checked_by_view: dict[int, set] = {0: set(), 1: set(), BACKUPS: set()}
        self._init_backups()
        self.compact: bool | None = None
        self.status_job = None
        self._filter_mode: str | None = None
        self.busy = False  # a launch or dismiss is running on a worker thread
        self.closed = False
        self.revealed = not autostart  # autostart keeps the window hidden until there is something to show
        # what this window did, by key: (state, when). Re-applied to a scan that started before the action
        # (it read the store before that), never to a later one: that one knows better (a session reopened,
        # then closed, is offered again)
        self._acted: dict[tuple[str, str], tuple[str, int]] = {}
        self._scan_started = 0  # ms, the scan now running or the last one
        self._popup: tk.Menu | None = None
        self._menu_vars: list[tk.BooleanVar] = []
        # new versions (update.py): what was found, and the steps of installing it (replaceable in tests)
        from clai_reopen import update as update_mod

        self.update_release: update_mod.Release | None = None
        self.update_bar: tk.Frame | None = None
        self._update_bar_version: str | None = None
        self._update_later: str | None = None  # "Later": not in this window again
        self._update_checking = self._updating = False
        self._update_job = None
        self._minimized_job = None
        self._x11: x11.WindowState | None = None if demo else x11.open_state()
        # (force, max_age=None): max_age None is update.CHECK_INTERVAL_S
        self._update_checker = update_checker or (
            lambda force, max_age=None: update_mod.check(force=force, max_age=max_age or update_mod.CHECK_INTERVAL_S))
        self._update_ticked = False
        self._update_download = update_mod.download
        self._update_install = lambda plan, file, version: update_mod.install(plan, file, version, gui=True)
        self._ask = messagebox.askokcancel
        # Claude Code's own retention (retention.py): asked once per start, after the first scan
        self.retention_bar: tk.Frame | None = None
        self.retention_short: list = []  # Retention of the environments that delete sessions early
        self._retention_asked = False
        self._retention_status = None  # (env) -> Retention; replaceable in tests
        self._retention_keep = None  # (env) -> message

        t, px = self.t, self.t.px
        # errors in Tk callbacks go to the log file (stderr is None in the windowed build)
        root.report_callback_exception = self._report_exception
        root.protocol("WM_DELETE_WINDOW", self.close)
        apply_window_chrome(root, t)
        root.title(APP_TITLE)
        self._icons = load_icons(root)  # kept referenced: Tk drops images that Python garbage-collects
        if self._icons:
            try:
                root.iconphoto(True, *self._icons)
            except tk.TclError:
                pass
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        w, h = min(px(1120), sw - px(60)), min(px(800), sh - px(100))
        root.geometry(f"{w}x{h}")
        root.minsize(min(px(480), w), min(px(460), h))

        self._build()
        self._offer_startup()
        root.bind("<Configure>", self._on_root_configure)
        root.bind("<Unmap>", self._on_unmap, add="+")
        if sys.platform == "darwin":  # a click on the Dock icon while the window is hidden brings it back
            root.createcommand("::tk::mac::ReopenApplication", self.show)
        root.bind("<Escape>", self._escape)
        root.bind("<Control-Return>", lambda e: self.open_selected())
        root.bind("<F5>", lambda e: self.refresh())
        root.bind("<Control-f>", lambda e: self.search.focus())
        root.bind("<Control-a>", lambda e: self._select_all_shortcut())
        root.bind("<Control-Key-1>", lambda e: self.set_view(0))
        root.bind("<Control-Key-2>", lambda e: self.set_view(1))
        root.bind("<Control-Key-3>", lambda e: self.set_view(BACKUPS))
        self.root.after(100, self.poll)
        if self._x11 is not None:
            self._minimized_job = self.root.after(MINIMIZED_CHECK_MS, self._check_minimized)
        if self.cfg.get("tray", True):
            self.start_tray()
        self.refresh()  # the backups too: the icons next to each session's status
        self._schedule_update_check(UPDATE_FIRST_MS)
        self._watch_job = self.root.after(20_000, self.watch_backups)

    # -- layout -----------------------------------------------------------------------------------
    def _build(self):
        t, c, px, f = self.t, self.t.c, self.t.px, self.t.fonts
        root = self.root
        self.header = tk.Frame(root, bg=c["window"])
        self.header.pack(fill="x", padx=px(28), pady=(px(22), px(6)))
        self.header.columnconfigure(0, weight=1)
        left = tk.Frame(self.header, bg=c["window"])
        left.grid(row=0, column=0, sticky="nw")
        self.h1 = tk.Label(left, text=_(HEADLINE), font=f["h1"], fg=c["text"], bg=c["window"], anchor="w")
        self.h1.pack(anchor="w")
        self.sub = tk.Label(left, text=_("Looking for sessions…"), font=f["sub"], fg=c["muted"], bg=c["window"],
                            anchor="w", justify="left")
        self.sub.pack(anchor="w", pady=(px(4), 0))
        self.warn = tk.Label(left, text="", font=f["small"], fg=c["warning"], bg=c["window"], anchor="w",
                             justify="left")
        buttons = tk.Frame(self.header, bg=c["window"])
        buttons.grid(row=0, column=1, sticky="ne")
        self.rescan_btn = RoundButton(buttons, t, _("Rescan"), self.refresh, icon_name="refresh",
                                      tooltip=_("Look for sessions again (F5)"))
        self.rescan_btn.pack(side="left", padx=(0, px(8)))
        RoundButton(buttons, t, "", self.open_settings, icon_name="gear", tooltip=_("Settings")).pack(side="left")

        self.toolbar = tk.Frame(root, bg=c["window"])
        self.toolbar.pack(fill="x", padx=px(28), pady=(px(10), px(10)))
        self.seg = Segmented(self.toolbar, t, [_("Before restart"), _("All sessions"), _("Backups")], self.set_view)
        self.search = SearchBox(self.toolbar, t, _("Filter by title, folder or prompt"), self._on_search)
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
        self.sel_all = RoundButton(inner, t, _("Select all"), lambda: self.list.set_all(True), kind="link",
                                   bg=c["chrome"], font=f["body_bold"], height=24)
        # i18n: next to "Select all": select none of the sessions
        self.sel_none = RoundButton(inner, t, pgettext("select", "None"), lambda: self.list.set_all(False), kind="link",
                                    bg=c["chrome"], font=f["body_bold"], height=24)
        self.open_btn = RoundButton(inner, t, _("Reopen"), self.open_selected, kind="primary", icon_name="terminal",
                                    bg=c["chrome"], height=40)
        self.open_btn.pack(side="right")
        # auxiliary actions next to Reopen: plain (grey) buttons, not the accent one
        # i18n: a button with a menu of the CLIs (Claude Code, Codex, Antigravity): start a new session from the
        # selected session's conversation in the CLI picked
        self.fork_btn = RoundButton(inner, t, _("Fork in"), self.fork_menu, icon_name="branch", dropdown=True,
                                    bg=c["chrome"], height=40, font=f["button2"],
                                    tooltip=_("Start a new session from the selected session's conversation, in the "
                                              "CLI you pick. The original stays as it is."))
        self.fork_btn.pack(side="right", padx=(0, px(10)))
        # i18n: the button: copy the selected sessions to the backup folder now
        self.backup_sel_btn = RoundButton(inner, t, _("Back up"), self.back_up_selected, icon_name="upload",
                                          bg=c["chrome"], height=40, font=f["button2"],
                                          tooltip=_("Copy the selected sessions to the backup folder now"))
        self.backup_sel_btn.pack(side="right", padx=(0, px(10)))
        self.dismiss_btn = RoundButton(inner, t, _("Don't offer again"), self.dismiss, bg=c["chrome"], height=40,
                                       font=f["button2"], tooltip=_("Hide the selected sessions from this list"))
        self.dismiss_btn.pack(side="right", padx=(0, px(10)))
        # the Backups view's second button, in place of Fork and Don't offer again
        self.backup_btn = RoundButton(inner, t, _("Back up now"), self.back_up_now, bg=c["chrome"], height=40,
                                      font=f["button2"], tooltip=_("Save a copy of every session that changed since "
                                                                   "the last backup"))
        self.status = tk.Label(inner, text="", font=f["body"], fg=c["success"], bg=c["chrome"], anchor="e")
        self.status.pack(side="right", padx=(0, px(16)))
        self._status_full = ""  # the whole result line, when the label shows it cut short
        Tooltip(self.status, t, lambda: self._status_full if self._status_full != self.status.cget("text") else None)

        self.body = tk.Frame(root, bg=c["window"])
        self.body.pack(fill="both", expand=True)
        self.list = SessionList(self.body, t, self._on_list_change, self.open_one, self._context_menu)
        self.empty = tk.Frame(self.body, bg=c["window"])
        self._build_empty()
        self.list.pack(fill="both", expand=True)
        self._apply_compact(force=True)
        self._update_footer()

    # -- "start at sign-in" offer ---------------------------------------------------------------------
    def _offer_startup(self):
        """Until startup at sign-in is on (or the user says "not now"), offer it right in the window: it is
        what makes the app useful after the next restart, and it needs no admin rights. Settings has the
        same switch."""
        self.banner: tk.Frame | None = None
        if self.autostart or self.demo or self.cfg.get("startup_offer_dismissed"):
            return
        from clai_reopen import autostart as startup
        from clai_reopen import paths

        if paths.is_wsl():
            return
        try:
            if startup.is_enabled():
                return
        except OSError:
            return
        t, c, px, f = self.t, self.t.c, self.t.px, self.t.fonts
        bg = c["row_focus"]
        b = self.banner = tk.Frame(self.root, bg=bg, highlightthickness=1, highlightbackground=c["border"])
        b.pack(fill="x", padx=px(28), pady=(px(4), px(4)), after=self.header)
        b.columnconfigure(0, weight=1)
        text = tk.Frame(b, bg=bg)
        text.grid(row=0, column=0, sticky="w", padx=(px(14), px(10)), pady=px(10))
        tk.Label(text, text=_("Start clai-reopen when you sign in?"), font=f["body_bold"], fg=c["text"], bg=bg,
                 anchor="w").pack(anchor="w")
        hint = tk.Label(text, text=_("Then after every restart it offers to reopen the sessions that were open. "
                                     "Just for your account: no admin rights needed."),
                        font=f["small"], fg=c["muted"], bg=bg, anchor="w", justify="left")
        hint.pack(anchor="w", pady=(px(2), 0))
        btns = tk.Frame(b, bg=bg)
        btns.grid(row=0, column=1, sticky="e", padx=(0, px(12)))
        RoundButton(btns, t, _("Not now"), self._startup_not_now, kind="link", bg=bg, font=f["body_bold"],
                    height=30).pack(side="left", padx=(0, px(10)))
        RoundButton(btns, t, _("Turn on"), self._startup_turn_on, kind="primary", bg=bg, height=32).pack(side="left")
        b.bind("<Configure>", lambda e: hint.configure(
            wraplength=max(px(180), e.width - btns.winfo_reqwidth() - px(48))), add="+")

    def _banner_frames(self) -> list[tk.Frame]:
        bars = [getattr(self, "banner", None), getattr(self, "update_bar", None),
                getattr(self, "retention_bar", None)]
        return [b for b in bars if b is not None and b.winfo_exists()]

    def _close_banner(self):
        if self.banner is not None:
            self.banner.destroy()
            self.banner = None

    def _startup_turn_on(self):
        from clai_reopen import autostart as startup

        try:
            msg = startup.enable()
        except OSError as exc:
            messagebox.showerror(APP_TITLE, _("Could not turn on startup at sign-in: {error}").format(error=exc),
                                 parent=self.root)
            return
        log.info("startup at sign-in: %s", msg)
        self._close_banner()
        self.flash(_("clai-reopen now starts when you sign in (Settings turns it off)."))

    def _startup_not_now(self):
        self._close_banner()
        self.cfg["startup_offer_dismissed"] = True
        try:
            cfg = config.load()
            cfg["startup_offer_dismissed"] = True
            config.save(cfg)
        except OSError:
            log.warning("could not save the settings", exc_info=True)

    # -- new versions -------------------------------------------------------------------------------
    def _schedule_update_check(self, delay_ms: int):
        if self.demo or self.closed:
            return
        self._update_job = self.root.after(delay_ms, self._update_tick)

    def _update_tick(self):
        self._update_job = None
        if self.closed:
            return
        if self.cfg.get("update_check", True):  # the first since this start asks GitHub sooner
            from clai_reopen import update as update_mod

            self.check_for_update(max_age=None if self._update_ticked else update_mod.START_CHECK_AGE_S)
        self._update_ticked = True
        self._schedule_update_check(UPDATE_EVERY_MS)

    def check_for_update(self, force: bool = False, max_age: float | None = None):
        """In the background. GitHub is asked when the last check is older than max_age (default
        update.CHECK_INTERVAL_S), or forced."""
        if self._update_checking or self.demo:
            return
        self._update_checking = True
        threading.Thread(target=self._update_check_thread, args=(force, max_age), name="clai-reopen-update-check",
                         daemon=True).start()

    def _update_check_thread(self, force: bool, max_age: float | None = None):
        from clai_reopen import update

        try:
            rel = self._update_checker(force) if max_age is None else self._update_checker(force, max_age)
            self.q.put(("update", (rel, force)))
        except update.UpdateError as exc:
            self.q.put(("update_error", (str(exc), force)))
        except Exception:
            log.exception("the update check failed")
            self.q.put(("update_error", (_("the check failed (details in the log)"), force)))

    def on_update_found(self, rel, force: bool = False):
        """A newer release (or None): offer it in the window, the tray menu and, once, a notification."""
        from clai_reopen import update

        self._update_checking = False
        if rel is None:
            if force:
                self.flash(_("clai-reopen {version} is up to date.").format(version=__version__))
            return
        if update.is_skipped(rel.version) and not force:
            return
        self.update_release = rel
        if force:
            self._update_later = None
        self._set_tray_items()
        self._show_update_bar()
        hidden = self.hidden_to_tray or not self.root.winfo_viewable()
        if self.tray is not None and hidden and update.should_notify(rel.version):
            self.tray.notify(_("clai-reopen {version} is available").format(version=rel.version),
                             _("You have {version}. Click to see what's new and install it.").format(
                                 version=__version__))
            update.mark_notified(rel.version)

    def _set_tray_items(self):
        from clai_reopen.backup import engine

        rel = self.update_release
        backup = not self.demo and engine.Settings.of(config.load()).folder is not None
        if self.tray is not None and hasattr(self.tray, "set_items"):
            self.tray.set_items(tray_mod.menu(APP_TITLE, _("Update to {version}…").format(version=rel.version)
                                              if rel else None, backup=backup))

    def _show_update_bar(self):
        from clai_reopen import update

        rel = self.update_release
        if rel is None or self.closed or self._update_later == rel.version:
            return
        if self.update_bar is not None and self.update_bar.winfo_exists():
            if self._update_bar_version == rel.version:
                return
            self.update_bar.destroy()
        plan = update.plan_for(rel)
        t, c, px, f = self.t, self.t.c, self.t.px, self.t.fonts
        bg = c["row_focus"]
        b = self.update_bar = tk.Frame(self.root, bg=bg, highlightthickness=1, highlightbackground=c["border"])
        self._update_bar_version = rel.version
        b.pack(fill="x", padx=px(18 if self.compact else 28), pady=(px(4), px(4)), after=self.header)
        b.columnconfigure(0, weight=1)
        text = tk.Frame(b, bg=bg)
        text.grid(row=0, column=0, sticky="w", padx=(px(14), px(10)), pady=px(10))
        tk.Label(text, text=_("clai-reopen {version} is available").format(version=rel.version), font=f["body_bold"],
                 fg=c["text"], bg=bg, anchor="w").pack(anchor="w")
        line = tk.Frame(text, bg=bg)
        line.pack(anchor="w", pady=(px(2), 0))
        self.update_hint = tk.Label(line, text=self._update_hint_text(plan), font=f["small"], fg=c["muted"], bg=bg,
                                    anchor="w", justify="left")
        self.update_hint.pack(side="left")
        link = LinkLabel(line, t, _("What's new"), rel.page, font=f["small"], bg=bg)
        link.pack(side="left", anchor="s", padx=(px(8), 0))
        btns = tk.Frame(b, bg=bg)
        btns.grid(row=0, column=1, sticky="e", padx=(0, px(12)))
        # a long hint (how to update by hand, the installer's progress) wraps instead of running under the buttons
        b.bind("<Configure>", lambda e: self.update_hint.configure(
            wraplength=max(px(180), e.width - btns.winfo_reqwidth() - link.winfo_reqwidth() - px(64))), add="+")
        self.update_skip_btn = RoundButton(btns, t, _("Skip this version"), self._update_skip, kind="link", bg=bg,
                                           font=f["body_bold"], height=30)
        self.update_skip_btn.pack(side="left", padx=(0, px(10)))
        self.update_later_btn = RoundButton(btns, t, _("Later"), self._update_dismiss, kind="link", bg=bg,
                                            font=f["body_bold"], height=30)
        self.update_later_btn.pack(side="left", padx=(0, px(10)))
        self.update_install_btn = RoundButton(btns, t, _("Install") if plan.automatic else _("Download"),
                                              self.install_update, kind="primary", bg=bg, height=32)
        self.update_install_btn.pack(side="left")

    @staticmethod
    def _update_hint_text(plan) -> str:
        have = _("You have {version}.").format(version=__version__)
        return have if plan.automatic else f"{have} {plan.reason}"

    def _close_update_bar(self):
        if self.update_bar is not None:
            self.update_bar.destroy()
            self.update_bar = None
            self._update_bar_version = None

    def _update_dismiss(self):
        if self.update_release is not None:
            self._update_later = self.update_release.version
        self._close_update_bar()

    def _update_skip(self):
        from clai_reopen import update

        if self.update_release is not None:
            update.skip(self.update_release.version)
        self.update_release = None
        self._close_update_bar()
        self._set_tray_items()

    def _set_update_busy(self, busy: bool, text: str):
        self._updating = busy
        if self.update_bar is None or not self.update_bar.winfo_exists():
            return
        self.update_hint.configure(text=text)
        for btn in (self.update_install_btn, self.update_skip_btn, self.update_later_btn):
            btn.configure_button(enabled=not busy)

    def install_update(self):
        """Ask GitHub once more, then download the newest version, check it, and install it the way this copy
        was installed. The offer can be hours old (the last check), and a newer version may be out since."""
        rel = self.update_release
        if rel is None or self._updating:
            return
        if self.update_bar is None or not self.update_bar.winfo_exists():
            self._update_later = None
            self._show_update_bar()
        self._set_update_busy(True, _("Checking…"))
        threading.Thread(target=self._recheck_thread, args=(rel,), name="clai-reopen-update-check",
                         daemon=True).start()

    def _recheck_thread(self, rel):
        from clai_reopen import update

        fresh: update.Release | None
        try:
            fresh = self._update_checker(True)  # type: ignore[assignment]  # a Release or None
        except Exception as exc:  # offline now, rate limit, ...: install what was offered
            log.info("checking again before the update: %s", exc)
            fresh = None
        if fresh is not None and update.is_newer(fresh.version, rel.version):
            log.info("a newer version than the offered %s is out: %s", rel.version, fresh.version)
            rel = fresh
        self.q.put(("update_confirm", rel))

    def _confirm_update(self, rel):
        from clai_reopen import update

        self._set_update_busy(False, "")
        if rel is not self.update_release:
            self.update_release = rel
            self._set_tray_items()
            self._show_update_bar()  # the bar for the newer version
        elif self.update_bar is not None and self.update_bar.winfo_exists():
            self.update_hint.configure(text=self._update_hint_text(update.plan_for(rel)))
        plan = update.plan_for(rel)
        if plan.asset is None:
            import webbrowser

            webbrowser.open(rel.page)
            return
        if plan.asset.size:
            text = _("Install clai-reopen {version}?\n\nIt is downloaded from GitHub ({size} MB) and checked against "
                     "its published checksum.").format(version=rel.version, size=f"{plan.asset.size / 1e6:.0f}")
        else:
            text = _("Install clai-reopen {version}?\n\nIt is downloaded from GitHub and checked against its "
                     "published checksum.").format(version=rel.version)
        if not self._ask(APP_TITLE, f"{text} {plan.describe()}", parent=self.root):
            return
        if self.update_bar is None or not self.update_bar.winfo_exists():
            self._update_later = None
            self._show_update_bar()
        self._set_update_busy(True, _("Downloading…"))
        threading.Thread(target=self._install_thread, args=(rel, plan), name="clai-reopen-update",
                         daemon=True).start()

    def _install_thread(self, rel, plan):
        from clai_reopen import update

        last = [-2]

        def progress(done: int, total: int):
            pct = 100 * done // total if total else -1
            if pct != last[0]:
                last[0] = pct
                self.q.put(("update_progress", pct))

        try:
            file = self._update_download(rel, plan.asset, progress)
            self.q.put(("update_progress", plan.kind))
            self.q.put(("update_done", self._update_install(plan, file, rel.version)))
        except update.UpdateError as exc:
            log.warning("the update to %s was not installed: %s", rel.version, exc)
            self.q.put(("update_failed", str(exc)))
        except Exception:
            log.exception("installing the update failed")
            self.q.put(("update_failed", _("Installing the new version failed (details in the log).")))

    def _on_update_progress(self, what):
        if isinstance(what, int):
            self._set_update_busy(True, _("Downloading… {percent}%").format(percent=what) if what >= 0
                                  else _("Downloading…"))
        elif what == "msi":
            self._set_update_busy(True, _("Starting the installer…"))
        elif what in ("deb", "rpm"):
            self._set_update_busy(True, _("Installing the package (your system may ask for your password)…"))
        else:
            self._set_update_busy(True, _("Installing…"))

    def _on_update_done(self, outcome: str):
        if outcome == "started":  # the Windows installer: it closes this window and starts the new version
            self._set_update_busy(True, _("The installer is running: clai-reopen closes while it works and starts "
                                          "again afterwards."))
            self.root.after(60_000, lambda: self._set_update_busy(False, _("If the installer was cancelled, click "
                                                                          "Install to try again.")))
            return
        self.restart_for_update()

    def _on_update_failed(self, msg: str):
        self._set_update_busy(False, _("You have {version}.").format(version=__version__))
        messagebox.showerror(APP_TITLE, msg, parent=self.root)

    def restart_for_update(self):
        """The new version is in place: start it (the same way: the background watcher, the window) and quit."""
        from clai_reopen import update

        shown = not self.hidden_to_tray and self.root.winfo_viewable()
        log.info("restarting with the new version")
        if not self.demo:
            update.restart(agent=self.resident, show=bool(shown))
        self.stop_agent = True
        self.quit()

    def _build_empty(self):
        t, c, px, f = self.t, self.t.c, self.t.px, self.t.fonts
        box = tk.Frame(self.empty, bg=c["window"])
        box.place(relx=0.5, rely=0.42, anchor="center")
        cv = tk.Canvas(box, width=px(56), height=px(56), bg=c["window"], highlightthickness=0)
        bg, fg, _border = t.pill("running")
        cv.create_oval(2, 2, px(54), px(54), fill=bg, outline=bg)
        icon(cv, "check", px(14), px(14), px(28), fg, width=px(3))
        cv.pack()
        self.empty_title = tk.Label(box, text=_("Nothing to reopen"), font=f["empty"], fg=c["text"], bg=c["window"])
        self.empty_title.pack(pady=(px(12), px(4)))
        self.empty_text = tk.Label(box, text="", font=f["body"], fg=c["muted"], bg=c["window"], justify="center",
                                   wraplength=px(460))
        self.empty_text.pack()
        self.empty_btn = RoundButton(box, t, _("Browse all sessions"), lambda: self.set_view(1))
        self.empty_btn.pack(pady=(px(16), 0))

    def _on_root_configure(self, e):
        if e.widget is self.root:
            self._apply_compact()
            try:
                st = self.root.state()
            except tk.TclError:
                return
            if st in ("normal", "zoomed"):
                self._zoomed = st == "zoomed"  # restored as it was when the window comes back from the tray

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
            for frame in (self.header, self.toolbar, self.filterbar, self.footer_inner, *self._banner_frames()):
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
            if self.view == BACKUPS:
                self.fork_btn.pack_forget()
                self.backup_sel_btn.pack_forget()
                self.dismiss_btn.pack_forget()
                self.backup_btn.pack(side="right", padx=(0, px(10)), before=self.status)
                self.open_btn.icon_name = "download"
            else:
                self.backup_btn.pack_forget()
                self.fork_btn.pack(side="right", padx=(0, px(10)), before=self.status)
                self.backup_sel_btn.pack(side="right", padx=(0, px(10)), before=self.status)
                self.dismiss_btn.pack(side="right", padx=(0, px(10)), before=self.status)
                self.open_btn.icon_name = "terminal"
            self.open_btn.redraw()
            self._show_locked_bar()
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
        self._fit_footer(w)

    def _fit_footer(self, w: int | None = None):
        """Back up and Fork in show just their icons (their names in the tooltips) when the footer row has no
        room for every name, and for the result line while one shows: in a narrow window, and in languages
        with long words (or wider fonts, as on Linux), it doesn't."""
        if self.view == BACKUPS or not hasattr(self, "fork_btn"):
            return
        px = self.t.px
        if w is None:
            w = self.root.winfo_width() if self.root.winfo_ismapped() else px(1120)
        room = w - 2 * px(18 if getattr(self, "compact", False) else 28)
        need = self.sel_label.winfo_reqwidth() + px(16)
        need += sum(x.winfo_reqwidth() + px(14) for x in (self.sel_all, self.sel_none) if x.winfo_manager())
        need += sum(b.natural_width() + px(10) for b in (self.dismiss_btn, self.backup_sel_btn, self.fork_btn,
                                                         self.open_btn))
        shown = self.status.cget("text") if hasattr(self, "status") else ""
        if shown:  # "Opened 3 sessions" must be readable: the two names give way first
            need += self.t.fonts["body"].measure(getattr(self, "_status_full", "") or shown) + px(16)
        for b in (self.backup_sel_btn, self.fork_btn):
            b.set_slim(need > room)

    # -- filter toolbar ---------------------------------------------------------------------------
    def _pool(self, view: int) -> list[Candidate]:
        if view == BACKUPS:
            return self._backup_cands
        if view == 0:
            keep = (ST_INTERRUPTED, ST_REOPENED, ST_RUNNING)
            return [c for s in self.scans for c in s.candidates if c.state in keep]
        return [c for s in self.scans for c in s.sessions]

    def _filter_options(self) -> dict[str, list[FilterOption]]:
        """{group: [(key, label, count, tile)]} for the chips of the current view."""
        pool = self._pool(self.view)
        t = self.t
        agents: list[FilterOption] = []
        found_tools = [tl for tl in tools_mod.TOOLS
                       if (self.view != BACKUPS and any(tl.name in s.tools for s in self.scans))
                       or any(c.tool == tl.name for c in pool)]
        for tl in found_tools:
            agents.append((tl.name, tl.label, sum(1 for c in pool if c.tool == tl.name), t.agent_tile(tl.name)))
        if self.view == BACKUPS:
            labels = {c.env.env_id: c.env.label for c in pool}
            envs: list[FilterOption] = [(k, v, sum(1 for c in pool if c.env.env_id == k), None)
                                        for k, v in sorted(labels.items(), key=lambda kv: kv[1].lower())]
        else:
            envs = [(s.env.env_id, s.env.label, sum(1 for c in pool if c.env.env_id == s.env.env_id), None)
                    for s in self.scans]
        statuses: list[FilterOption] = []
        for key, label in (STATUS_BEFORE if self.view == 0 else STATUS_BACKUP if self.view == BACKUPS else STATUS_ALL):
            n = sum(1 for c in pool if status_key(c, self.view) == key)
            if n or self.view == 1:
                statuses.append((key, _(label), n, None))
        return {"agent": agents if len(agents) > 1 else [], "env": envs if len(envs) > 1 else [],
                "status": statuses if len(statuses) > 1 else []}

    def _prune_filters(self) -> bool:
        """Forget switched-off filters that no chip offers any more (a group disappears when one option is
        left, e.g. after reopening every session of one status): otherwise those rows would stay hidden with
        no control to bring them back. True if anything changed."""
        if not self.scans and self.view != BACKUPS:
            return False
        changed = False
        for g, options in self._filter_options().items():
            keep = self.hidden[g] & {o[0] for o in options}
            if keep != self.hidden[g]:
                self.hidden[g] = keep
                changed = True
        return changed

    def _layout_filters(self, width: int | None = None):
        """One line of chips; if they don't fit, three dropdowns instead (always in compact mode)."""
        if self._prune_filters():  # states changed since the last render (reopen, dismiss)
            self.render(keep_scroll=True)  # renders the filter bar too
            return
        t, c, px = self.t, self.t.c, self.t.px
        fb = self.filterbar
        opts = self._filter_options() if (self.scans or self.view == BACKUPS) else {"agent": [], "env": [],
                                                                                     "status": []}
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
                                         tooltip=(_("Hide {label} sessions") if on
                                                  else _("Show {label} sessions")).format(label=label)))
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
                for _opt in opts[g]:
                    chips[i].pack(side="left", padx=(0, px(6)))
                    i += 1
        else:
            for ch in chips:
                ch.destroy()
            # (everything shown, some of them shown)
            names: dict[str, tuple[str, Callable[[int], str]]] = {
                "agent": (_("All agents"), lambda n: ngettext("{n} agent", "{n} agents", n)),
                # i18n: a filter that shows every environment (Windows, WSL distros...)
                "env": (_("Everywhere"), lambda n: ngettext("{n} place", "{n} places", n)),
                "status": (_("Any status"), lambda n: ngettext("{n} status", "{n} statuses", n))}
            for g in groups:
                shown = [o for o in opts[g] if o[0] not in self.hidden[g]]
                all_label, some = names[g]
                if len(shown) == len(opts[g]):
                    text, kind = all_label, "chip"
                elif len(shown) == 1:
                    text, kind = shown[0][1], "chip_on"
                else:
                    text, kind = some(len(shown)).format(n=len(shown)), "chip_on"
                tile = shown[0][3] if (g == "agent" and len(shown) == 1) else None
                btn = RoundButton(fb, t, text, None, kind=kind, height=28, font=t.fonts["chip"], dropdown=True,
                                  tile=tile)
                btn.command = lambda g=g, b=btn: self._filter_menu(g, b, opts[g])
                btn.pack(side="left", padx=(0, px(6)))
        if any_hidden:
            RoundButton(fb, t, _("Show all"), self._clear_filters, kind="link", font=t.fonts["small_bold"],
                        height=28).pack(side="right")

    def _popup_menu(self) -> tk.Menu:
        """One popup menu, emptied and refilled each time (a new tk.Menu per popup would never be freed)."""
        if self._popup is None:
            self._popup = tk.Menu(self.root, tearoff=0, font=self.t.fonts["body"])
        else:
            self._popup.delete(0, "end")
        return self._popup

    def _filter_menu(self, group: str, button: tk.Widget, options):
        m = self._popup_menu()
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
        self.load_backups()  # the Backups view, and each session's backup icon in the others
        if self.scanning or self.closed:
            return
        self.scanning = True
        self._scan_started = now_ms()
        self.rescan_btn.configure_button(enabled=False)
        self.sub.configure(text=_("Looking for sessions…"))
        threading.Thread(target=self._scan_thread, daemon=True).start()

    def _scan_thread(self):
        try:
            self.q.put(("done", self.scanner(lambda m: self.q.put(("progress", m)))))
        except Exception as exc:  # surfaced in the window
            log.exception("scan failed")
            self.q.put(("error", str(exc)))

    def poll(self):
        """Deliver worker results on the Tk thread. Whatever a handler raises, the loop keeps running:
        later scans and launch results come through here too."""
        while not self.closed:
            try:
                kind, payload = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle(kind, payload)
            except Exception:
                log.exception("handling %r from a worker failed", kind)
                if kind in ("done", "error") and self.autostart and not self.revealed:
                    self._nothing_to_show()  # a hidden autostart window must not linger with nothing to show
                elif kind == "done":
                    self.sub.configure(text=_("Something went wrong while listing the sessions (details in the "
                                              "log)."))
        if not self.closed:
            self._poll_job = self.root.after(150, self.poll)

    def _handle(self, kind: str, payload):
        if kind == "progress":
            self.sub.configure(text=payload)
        elif kind == "done":
            self.scanning = False
            self.rescan_btn.configure_button(enabled=True)
            self.on_scanned(payload)
        elif kind == "error":
            self.scanning = False
            self.rescan_btn.configure_button(enabled=True)
            self.sub.configure(text=_("The scan failed: {error}").format(error=payload))
            if self.autostart and not self.revealed:
                self._autostart_retry_or_close()
        elif kind == "opened":
            self._set_busy(False)
            self._on_opened(*payload)
        elif kind == "seen_running":
            self._on_seen_running(payload)
        elif kind == "forked":
            self._set_busy(False)
            self._on_forked(*payload)
        elif kind == "dismissed":
            self._set_busy(False)
            self._on_dismissed(payload)
        elif kind == "action_failed":
            self._set_busy(False)
            what, msg = payload  # what: e.g. "Opening failed."
            self.flash(what, error=True)
            messagebox.showerror(APP_TITLE, msg, parent=self.root)
        elif kind == "update":
            self.on_update_found(*payload)
        elif kind == "update_error":
            self._update_checking = False
            msg, force = payload
            if force:
                self.flash(_("Couldn't check for a new version: {error}").format(error=msg), error=True)
        elif kind == "update_confirm":
            self._confirm_update(payload)
        elif kind == "update_progress":
            self._on_update_progress(payload)
        elif kind == "update_done":
            self._on_update_done(payload)
        elif kind == "update_failed":
            self._on_update_failed(payload)
        elif kind == "retention":
            self.on_retention(payload)
        elif kind == "retention_done":
            self._on_retention_kept(*payload)
        elif kind == "restart":  # `clai-reopen update` installed a new version
            self.restart_for_update()
        elif kind == "backups":
            self._on_backups_loaded(payload)
        elif kind == "restore_plan":
            self._on_restore_plan(*payload)
        elif kind == "restored":
            self._on_restored(*payload)
        elif kind == "tray":
            if payload == tray_mod.OPEN:
                self.show()
            elif payload == tray_mod.UPDATE:
                self.show()
                self.root.after_idle(self.install_update)
            elif payload == tray_mod.QUIT:
                self.stop_agent = True
                self.quit()
            elif payload == tray_mod.BACKUP:
                self.back_up_now()

    def _autostart_retry_or_close(self):
        if not self._retried:
            self._retried = True  # WSL may still be starting at login: try once more
            self.root.after(30_000, self.refresh)
        else:
            self._nothing_to_show()

    def _nothing_to_show(self, waited: int = 0):
        """Autostart found nothing to offer. A resident window waits in the tray (opened from there like a
        manual launch); otherwise it goes away."""
        if self.closed or self.revealed:  # shown meanwhile (a second launch, or the icon)
            return
        if self.resident and self.tray is not None and not self.tray.visible and waited < TRAY_WAIT_MS:
            self.root.after(TRAY_POLL_MS, lambda: self._nothing_to_show(waited + TRAY_POLL_MS))
            return
        if self.resident and self._in_tray():
            self.autostart = False
            self.hidden_to_tray = True
            if self.tray is not None:
                self.tray.after_hide()
        else:
            self.close()

    def on_scanned(self, scans: list[EnvScan]):
        first = not self.scans
        if not first:
            self._remember_checked()
        known = {c.key for c in self._all_candidates()}
        self.scans = scans
        self._reapply_actions()
        pre = {c.key for s in scans for c in s.candidates if c.preselect}
        if first:
            self.checked_by_view = {0: pre, 1: set(), BACKUPS: self.checked_by_view.get(BACKUPS, set())}
        else:
            # a rescan keeps what the user chose; it only preselects sessions it found for the first time
            selectable = {c.key for c in self._all_candidates() if c.state in SELECTABLE}
            self.checked_by_view = {0: (self.checked_by_view.get(0, set()) & selectable) | (pre - known),
                                    1: self.checked_by_view.get(1, set()) & selectable,
                                    BACKUPS: self.checked_by_view.get(BACKUPS, set())}
        n_pre = len(pre)
        errors = [s.env.env_id for s in scans if s.errors]
        # ids only: error texts and titles stay out of the log
        log.info("scan done (autostart=%s): %d preselected, envs=%s, tools=%s, errors in=%s", self.autostart,
                 n_pre, [s.env.env_id for s in scans], sorted({t for s in scans for t in s.tools}), errors)
        if self.view == 0 and not n_pre and not self.autostart and not self.view_pinned and not any(
                c.state == ST_INTERRUPTED for s in scans for c in s.candidates):
            self.view = 1
        self.seg.set(index=self.view)
        self._apply_compact(force=True)
        self.render()
        self._open_restored()
        if first:
            self._check_retention(scans)
        if self.autostart and not self.revealed:
            if n_pre and self.offer:
                self.reveal()
            elif errors and self.offer:
                self._autostart_retry_or_close()
            else:
                self._nothing_to_show()

    # -- Claude Code's retention -----------------------------------------------------------------------
    def _check_retention(self, scans: list[EnvScan]):
        """Once per start: does Claude Code delete sessions sooner than clai-reopen could reopen them?
        Read on a worker thread (a WSL distro's settings are read over the network share)."""
        if self.demo or self._retention_asked or not self.cfg.get("retention_ask", True):
            return
        self._retention_asked = True
        from clai_reopen import retention

        envs = [s.env for s in scans]
        check = self._retention_status or retention.status

        def work():
            try:
                found = [st for st in map(check, retention.envs_with_claude(envs)) if st.too_short]
            except Exception:
                log.exception("reading Claude Code's retention failed")
                return
            self.q.put(("retention", found))

        threading.Thread(target=work, name="retention", daemon=True).start()

    def on_retention(self, short: list):
        """Ask to keep sessions longer, in a bar under the header: Keep, Not now, or Don't ask again (the
        same switch is in Settings > Claude Code)."""
        from clai_reopen import retention

        self.retention_short = short
        if not short or self.closed:
            return
        if self.retention_bar is not None and self.retention_bar.winfo_exists():
            self.retention_bar.destroy()
        t, c, px, f = self.t, self.t.c, self.t.px, self.t.fonts
        bg = c["row_focus"]
        b = self.retention_bar = tk.Frame(self.root, bg=bg, highlightthickness=1, highlightbackground=c["border"])
        b.pack(fill="x", padx=px(18 if self.compact else 28), pady=(px(4), px(4)), after=self.header)
        b.columnconfigure(0, weight=1)
        text = tk.Frame(b, bg=bg)
        text.grid(row=0, column=0, sticky="w", padx=(px(14), px(10)), pady=px(10))
        shortest = min(st.days for st in short)
        # i18n: {duration} is like "30 days"
        tk.Label(text, text=_("Claude Code deletes sessions after {duration}").format(
            duration=retention.describe(shortest)), font=f["body_bold"], fg=c["text"], bg=bg, anchor="w").pack(anchor="w")
        hint = tk.Label(text, text=_("Deleted sessions can't be reopened."), font=f["small"], fg=c["muted"], bg=bg,
                        anchor="w", justify="left")
        hint.pack(anchor="w", pady=(px(2), 0))
        btns = tk.Frame(b, bg=bg)
        btns.grid(row=0, column=1, sticky="e", padx=(0, px(12)))
        RoundButton(btns, t, _("Don't ask again"), self._retention_never, kind="link", bg=bg, font=f["body_bold"],
                    height=30).pack(side="left", padx=(0, px(10)))
        RoundButton(btns, t, _("Not now"), self._close_retention_bar, kind="link", bg=bg, font=f["body_bold"],
                    height=30).pack(side="left", padx=(0, px(10)))
        # i18n: a button: keep the sessions for {duration} ("100 years")
        self.retention_keep_btn = RoundButton(btns, t, _("Keep {duration}").format(
                                                  duration=retention.describe(retention.KEEP_DAYS)),
                                              self.keep_sessions, kind="primary", bg=bg, height=32,
                                              tooltip=_("Sets cleanupPeriodDays in Claude Code's settings.json"))
        self.retention_keep_btn.pack(side="left")
        b.bind("<Configure>", lambda e: hint.configure(
            wraplength=max(px(180), e.width - btns.winfo_reqwidth() - px(48))), add="+")

    def _close_retention_bar(self):
        if self.retention_bar is not None:
            self.retention_bar.destroy()
            self.retention_bar = None

    def _retention_never(self):
        cfg = config.load()
        cfg["retention_ask"] = False
        try:
            config.save(cfg)
        except OSError as exc:
            messagebox.showerror(APP_TITLE, _("Could not save the settings: {error}").format(error=exc),
                                 parent=self.root)
            return
        self.cfg = cfg
        self._close_retention_bar()
        self.flash(_("Not asking again. Settings > Claude Code can still change it."))

    def keep_sessions(self):
        """Set cleanupPeriodDays to 100 years where it is shorter (worker thread: WSL is a network share)."""
        from clai_reopen import hook, retention

        short = list(self.retention_short)
        if not short:
            return
        self.retention_keep_btn.configure_button(enabled=False)
        keep = self._retention_keep or retention.keep

        def work():
            done, failed, denied = [], [], []
            for st in short:
                try:
                    keep(st.env)
                    done.append(st.env.label)
                except hook.WriteDenied as exc:  # asked about on the window's thread
                    denied.append((st.env, exc))
                except (hook.HookError, OSError) as exc:
                    failed.append(f"{st.env.label}: {exc}")
                except Exception as exc:
                    log.exception("changing Claude Code's retention failed")
                    failed.append(f"{st.env.label}: {exc}")
            self.q.put(("retention_done", (done, failed, denied)))

        threading.Thread(target=work, name="retention-keep", daemon=True).start()

    def _on_retention_kept(self, done: list[str], failed: list[str], denied=()):
        from clai_reopen import retention

        if denied:  # settings.json this user may not change: offer administrator rights (Windows) or root (WSL)
            from clai_reopen.gui.rightsui import offer_more_rights

            written, left = offer_more_rights(self.root, list(denied))
            done = [*done, *(env.label for env, d in denied if str(d.path) in written)]
            failed = [*failed, *left]
        self.retention_short = []
        self._close_retention_bar()
        if done:
            self.flash(_("Claude Code now keeps sessions for {duration}.").format(
                duration=retention.describe(retention.KEEP_DAYS)))
        if failed:
            messagebox.showerror(APP_TITLE, _("Couldn't change how long Claude Code keeps sessions:") + "\n\n"
                                 + "\n".join(failed), parent=self.root)

    def _all_candidates(self) -> list[Candidate]:
        return [c for s in self.scans for c in (*s.candidates, *s.sessions)]

    def _reapply_actions(self):
        """A scan that was already running when the user reopened or dismissed something read the store
        before that: keep what this window did instead of offering those sessions again."""
        if not self._acted:
            return
        for c in self._all_candidates():
            st, at = self._acted.get(c.key, ("", 0))
            # demo scans read no store: what was done here is all they could know
            if st and (at >= self._scan_started or self.demo) and c.state in SELECTABLE:  # running stays running
                c.state = st

    def reveal(self):
        self.revealed = True
        if self._wm_minimized():  # still mapped, so `deiconify` alone would leave it minimized (see x11.py)
            self.root.withdraw()
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(1500, lambda: self.closed or self.root.attributes("-topmost", False))
        self._focus_when_mapped()

    def _focus_when_mapped(self, tries: int = 40):
        """Take the keyboard focus once the window is on screen. X11 maps windows asynchronously, and
        `focus -force` on one that is not mapped yet does nothing useful (Tk 8.6 can even crash)."""
        if self.closed:
            return
        try:
            if self.root.winfo_ismapped():
                self.root.focus_force()
            elif tries:
                self.root.after(50, lambda: self._focus_when_mapped(tries - 1))
        except tk.TclError:
            pass

    # -- tray ---------------------------------------------------------------------------------------
    def start_tray(self):
        if self.tray is not None or self._tray_factory is None or self.closed:
            return
        self.tray = self._tray_factory(APP_TITLE, lambda ev: self.q.put(("tray", ev)))
        self._set_tray_items()

    def stop_tray(self):
        t, self.tray = self.tray, None
        if t is not None:
            if self.hidden_to_tray:  # the window must not stay hidden with no icon to bring it back
                self.show()
            t.stop()

    def _in_tray(self) -> bool:
        """Hiding the window is only safe while its icon is really there."""
        return self.tray is not None and self.tray.visible

    def _on_unmap(self, e):
        # macOS keeps its own convention: a minimized window goes to the Dock (and Tk 9 cannot withdraw a
        # window that is already there; it stays "iconic"). The menu bar icon still opens the window.
        if e.widget is self.root and not self.closed and sys.platform != "darwin":
            self.root.after_idle(self._minimized)  # the state reads "iconic" once the unmap is done

    def _wm_minimized(self) -> bool:
        """Minimized by a window manager that keeps the window mapped (GNOME): Tk itself can't tell."""
        if self._x11 is None or self.closed:
            return False
        try:
            return self._x11.hidden(self.root.winfo_id())
        except (tk.TclError, OSError):
            return False

    def _check_minimized(self):
        self._minimized_job = None
        if self.closed:
            return
        if not self.hidden_to_tray and self._in_tray() and self._wm_minimized():
            self.hide()
        self._minimized_job = self.root.after(MINIMIZED_CHECK_MS, self._check_minimized)

    def _minimized(self):
        if self.closed or not self._in_tray():
            return
        try:
            if self.root.state() == "iconic":
                self.hide()
        except tk.TclError:
            pass

    def hide(self):
        """Into the tray: no window, no taskbar button; the icon brings it back."""
        if self.closed or not self._in_tray():
            return
        assert self.tray is not None
        self.root.withdraw()
        self.hidden_to_tray = True
        self.tray.after_hide()
        if not self.cfg.get("tray_hint_shown") and not self.demo:
            self.tray.notify(APP_TITLE, _("Still running in the menu bar: click the icon to open the window again. "
                                          "Quit is in its menu.") if sys.platform == "darwin" else
                             _("Still running in the system tray: click the icon to open the window again. Quit is "
                               "in its menu."))
            self.cfg["tray_hint_shown"] = True
            try:
                cfg = config.load()
                cfg["tray_hint_shown"] = True
                config.save(cfg)
            except OSError:
                log.warning("could not save the settings", exc_info=True)

    def show(self):
        """From the tray, the Dock, or a second launch: show the window with a fresh list."""
        if self.closed:
            return
        was_hidden = self.hidden_to_tray or not self.root.winfo_viewable()
        if self.tray is not None:
            self.tray.before_show()
        self.hidden_to_tray = False
        self.autostart = False  # asked for: from now on it behaves like a manual launch
        self.reveal()
        if self._zoomed:
            try:
                self.root.state("zoomed")
            except tk.TclError:
                pass
        if was_hidden:
            self.refresh()  # sessions may have opened or closed while it was away

    def close(self):
        """The close button and Escape: the window goes into the tray, and Quit in the icon's menu ends the app.
        Without an icon to bring it back from, the window quits."""
        if self.closed:
            return
        if self._in_tray():
            self.hide()
        else:
            self.quit()

    def quit(self):
        if self.closed:
            return
        self.closed = True
        t, self.tray = self.tray, None
        if t is not None:
            t.stop()
        try:
            for job in (getattr(self, "_poll_job", None), self._update_job, self._minimized_job,
                        getattr(self, "_watch_job", None)):
                if job:
                    self.root.after_cancel(job)  # else Tcl reports the dead callback if it fires
            self.root.destroy()
        except tk.TclError:
            pass
        if self._x11 is not None:
            self._x11.close()

    def _report_exception(self, exc, val, tb):
        log.exception("error in a window callback", exc_info=(exc, val, tb))
        if sys.stderr is not None:  # what Tk's default handler does; None in the windowed build
            traceback.print_exception(exc, val, tb)

    # -- views ------------------------------------------------------------------------------------
    def _remember_checked(self):
        """Store the list's checkboxes for the current view. Rows hidden by the search or the filters keep
        their state: the list only knows the rows it shows."""
        shown = {r.key for r in self.list.rows()}
        old = self.checked_by_view.get(self.view, set())
        self.checked_by_view[self.view] = (old - shown) | set(self.list.checked)

    def set_view(self, index: int):
        if index == self.view:
            self.seg.set(index=index)
            return
        self._remember_checked()
        self.view = index
        self.view_pinned = True  # chosen by the user: a rescan must not switch it back
        self.hidden["status"].clear()  # statuses differ per view
        self.seg.set(index=index)
        self._apply_compact(force=True)
        self.render()
        if index == BACKUPS and self.backups is None:
            self.load_backups()

    def _on_search(self, text: str):
        if text == self.query:  # e.g. focusing the box swaps the placeholder for "": nothing to redo
            return
        self.query = text
        self.render()

    def _commands(self) -> dict:
        from clai_reopen.launch import claude_commands

        return claude_commands(self.scans)

    def _row(self, c: Candidate, scan: EnvScan, view: int, cmds: dict) -> Row:
        kind, long_label, short_label = pill_for(c)
        selectable = c.state in SELECTABLE
        when = when_before_restart(c.last_active_ms, scan.prev_epoch_end_ms) if view == 0 else when_ago(c.last_active_ms)
        tool = tools_mod.get(c.tool)
        reasons = [sentence(r) for r in c.reasons]
        if c.status_at_end == "busy" and c.state == ST_INTERRUPTED:
            reasons.append(_("{agent} was in the middle of a task").format(agent=tool.live_label()))
        try:
            from clai_reopen.launch.spec import LaunchItem

            cmd = (cmds.get((c.env.env_id, c.tool)) or c.tool)
            line = LaunchItem(c.env, c.session_id, c.cwd, c.title, cmd=cmd, tool=c.tool).command_line()
            reasons.append(_("resumes with: {command}").format(command=line))
        except ValueError:
            pass
        badge = (c.env.label, c.env.kind) if view == 1 else None
        backup, backup_tip = "", ""
        mark = self.backup_mark(c) if view != BACKUPS else None
        if mark is not None:
            backup, at, why = mark
            if backup == BK_CURRENT:
                backup_tip = _("Backed up: {when}").format(when=when_ago(at))
            elif backup == BK_STALE:
                backup_tip = _("Changed since its last backup ({when})").format(when=when_ago(at))
            else:
                backup_tip = _("Not backed up") + (f"\n{why}" if why else "")
            reasons.append(backup_tip.split("\n")[0])
        return Row(cand=c, pill_kind=kind, pill_text=long_label, pill_short=short_label, when=when,
                   selectable=selectable, why="  ·  ".join(reasons), env_badge=badge,
                   agent=tool.label, tile=self.t.agent_tile(c.tool), backup=backup, backup_tip=backup_tip)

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
            cands.sort(key=lambda c: (order[c.state], {TIER_A: 0, TIER_B: 1, TIER_C: 2}.get(c.tier or "", 3),
                                      -c.last_active_ms))
            n_int = sum(1 for c in cands if c.state == ST_INTERRUPTED)
            n_back = len(cands) - n_int
            count = _("{n} to reopen").format(n=n_int) if n_int else _("nothing to reopen")
            if n_back:
                count += " · " + _("{n} already running").format(n=n_back)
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
                items.append(Group(f"day:{b}", b, ngettext("{n} session", "{n} sessions", n).format(n=n), icon=None,
                                   selectable=False))
            items.append(self._row(c, s, 1, cmds))
        return items, len(pairs), total

    def render(self, keep_scroll: bool = False):
        self._prune_filters()
        cmds = self._commands()
        if self.view == BACKUPS:
            items, shown, total = self._items_backups()
        else:
            items, shown, total = self._items_before(cmds) if self.view == 0 else self._items_all(cmds)
        self.list.set_items(items, self.checked_by_view.get(self.view, set()), keep_scroll=keep_scroll)
        filtered = self.query or any(self.hidden.values())
        self.search.set_count(ngettext("{n} match", "{n} matches", shown).format(n=shown) if self.query else "")
        n_before = sum(1 for s in self.scans for c in s.candidates if c.state == ST_INTERRUPTED)
        n_all = sum(len(s.sessions) for s in self.scans)
        n_backups = f"  {len(self._backup_cands)}" if self.backups is not None else ""
        self.seg.set(labels=[f"{_('Before restart')}  {n_before}", f"{_('All sessions')}  {n_all}",
                             f"{_('Backups')}{n_backups}"])
        self._layout_filters()
        backup_empty = self._backups_empty() if self.view == BACKUPS and not filtered else None
        if self.view == BACKUPS:
            empty = not items and (filtered or backup_empty is not None)
        else:
            empty = not items and not self.scanning and (self.view == 0 or filtered)
        if empty:
            self.list.pack_forget()
            if filtered:
                self.empty_title.configure(text=_("No matches"))
                self.empty_text.configure(text=ngettext("{n} session is hidden by the search or the filters.",
                                                        "{n} sessions are hidden by the search or the filters.",
                                                        total).format(n=total))
                self.empty_btn.configure_button(text=_("Show all"))
                self.empty_btn.command = self._show_everything
            elif backup_empty is not None:
                title, text, button, command = backup_empty
                self.empty_title.configure(text=title)
                self.empty_text.configure(text=text)
                self.empty_btn.configure_button(text=button)
                self.empty_btn.command = command
            else:
                self.empty_title.configure(text=_("Nothing to reopen"))
                self.empty_text.configure(
                    text=_("Every session that was open before the restart is running again, "
                           "or none were open. You can still reopen any session from the full list."))
                self.empty_btn.configure_button(text=_("Browse all sessions"))
                self.empty_btn.command = lambda: self.set_view(1)
            self.empty.pack(fill="both", expand=True)
        else:
            self.empty.pack_forget()
            self.list.pack(fill="both", expand=True)
        self._update_header(shown=shown, total=total)
        self._update_footer()

    def rebuild(self):
        """Make the window again in the current language: the same sessions, view, checkboxes and bars (the
        search text is cleared). The tray menu follows; the rescan that Settings starts redoes the
        explanations of each session."""
        self._remember_checked()
        if self.status_job:
            self.root.after_cancel(self.status_job)
            self.status_job = None
        for w in self.root.winfo_children():
            if isinstance(w, tk.Toplevel):  # Settings closes itself after saving; other dialogs stay
                continue
            w.destroy()
        refresh_fonts(self.root, self.t)  # Japanese, Chinese and Korean have fonts of their own
        self._popup = None
        self.banner = self.update_bar = self.retention_bar = None
        self._update_bar_version = None
        self._layout_key = self._filter_sig = None
        self.query = ""
        self._build()
        self._offer_startup()
        self._show_update_bar()
        if self.retention_short:
            self.on_retention(self.retention_short)
        if self.scanning:
            self.rescan_btn.configure_button(enabled=False)
        self.seg.set(index=self.view)
        self._apply_compact(force=True)
        self.render()
        self._set_tray_items()

    def _show_everything(self):
        self.search.clear()
        self.query = ""
        self._clear_filters()

    def _update_header(self, shown: int | None = None, total: int | None = None):
        if self.view == BACKUPS and hasattr(self, "list"):
            self.sub.configure(text=self._backups_header(), fg=self.t.c["muted"])
            self.warn.pack_forget()
            return
        if self.scanning or not hasattr(self, "list"):
            return
        c = self.t.c
        scans = self.scans
        errors = [_("Couldn't read {place}: {error}").format(place=s.env.label, error=e) for s in scans for e in s.errors]
        filtered = bool(self.query or any(self.hidden.values()))
        if self.view == 0:
            groups = [s for s in scans if any(x.state == ST_INTERRUPTED for x in s.candidates)]
            interrupted = [x for s in scans for x in s.candidates if x.state == ST_INTERRUPTED]
            n = len(interrupted)
            agents = [tools_mod.label(t.name) for t in tools_mod.TOOLS if any(x.tool == t.name for x in interrupted)]
            ref = groups[0] if groups else (scans[0] if scans else None)
            when = restart_phrase(ref.epoch_ms) if ref else ""
            who = _("Your PC") if ref and ref.env.kind != "wsl" else (ref.env.label if ref else "")
            places = join_labels([s.env.label for s in groups])
            # i18n: {when} is like "today at 09:12" or "on 8 Dec at 09:12"; {who} is "Your PC" or a WSL distro
            if n and self.compact:
                text = ngettext("Restarted {when} · {n} session was open", "Restarted {when} · {n} sessions were open",
                                n).format(when=when, n=n)
            elif n and len(agents) > 1:
                # i18n: {agents} is like "Claude Code and Codex"; {places} is like "Windows and WSL · Ubuntu"
                text = ngettext("{who} restarted {when}. {n} session from {agents} was open in {places}.",
                                "{who} restarted {when}. {n} sessions from {agents} were open in {places}.",
                                n).format(who=who, when=when, n=n, agents=join_labels(agents), places=places)
            elif n:
                text = ngettext("{who} restarted {when}. This session was open in {places}.",
                                "{who} restarted {when}. These sessions were open in {places}.",
                                n).format(who=who, when=when, places=places, n=n)
            else:
                text = (_("No interrupted sessions since the restart {when}.").format(when=when) if when
                        else _("No sessions found yet."))
        else:
            total_all = sum(len(s.sessions) for s in scans)
            running = sum(1 for s in scans for x in s.sessions if x.state == ST_RUNNING)
            days = self.cfg.get("all_days", 30)
            # i18n: completes "{n} sessions in {period}"
            period = ngettext("the last {n} day", "the last {n} days", days).format(n=days)
            if filtered and shown is not None:
                text = ngettext("Showing {shown} of {n} session from {period}",
                                "Showing {shown} of {n} sessions from {period}",
                                total_all).format(shown=shown, n=total_all, period=period)
            else:
                text = ngettext("{n} session in {period} · {running} running now",
                                "{n} sessions in {period} · {running} running now",
                                total_all).format(n=total_all, period=period, running=running)
                if not self.compact:
                    text += " · " + pgettext("list separator", ", ").join(s.env.label for s in scans)
        self.sub.configure(text=text, fg=c["muted"])
        if errors:
            self.warn.configure(text="  ".join(errors))
            self.warn.pack(anchor="w", pady=(self.t.px(4), 0))
        else:
            self.warn.pack_forget()

    def _on_list_change(self):
        self._remember_checked()
        self._update_footer()

    def _update_footer(self):
        if not hasattr(self, "list"):
            return
        n = len(self.list.checked)
        selectable = sum(1 for r in self.list.rows() if r.selectable)
        if self.view == BACKUPS:
            self.sel_label.configure(text=_("{n} selected").format(n=n) if n else (
                _("Nothing selected") if self.compact else
                _("Nothing selected · double-click a session to restore it")))
            label = (_("Restore") if not n else _("Restore {n}").format(n=n) if self.compact else
                     ngettext("Restore {n} session", "Restore {n} sessions", n).format(n=n))
            self.open_btn.configure_button(text=label, enabled=n > 0 and not self.busy and not self._restoring)
            running = self.backup_runner is not None and self.backup_runner.running
            self.backup_btn.configure_button(enabled=not running and not self.busy)
            return
        if self.view == 0:
            self.sel_label.configure(text=_("{n} of {total} selected").format(n=n, total=selectable)
                                     if not self.compact else _("{n} of {total}").format(n=n, total=selectable))
        else:
            self.sel_label.configure(text=_("{n} selected").format(n=n) if n else (
                _("Nothing selected") if self.compact else _("Nothing selected · double-click a session to reopen it")))
        if not n:
            label = _("Reopen")
        elif self.compact:
            label = _("Reopen {n}").format(n=n)
        else:
            label = ngettext("Reopen {n} session", "Reopen {n} sessions", n).format(n=n)
        can_act = n > 0 and not self.busy  # one launch / dismiss at a time
        self.open_btn.configure_button(text=label, enabled=can_act)
        self.fork_btn.configure_button(enabled=can_act and bool(self._fork_targets(self.list.selected())))
        running = self.backup_runner is not None and self.backup_runner.running
        self.backup_sel_btn.configure_button(enabled=can_act and not running)
        self.dismiss_btn.configure_button(text=_("Don't offer") if self.compact else _("Don't offer again"),
                                          enabled=can_act)
        self._fit_footer()

    # -- actions ----------------------------------------------------------------------------------
    # Launching and dismissing run on worker threads (a launcher can block: osascript, a locked store);
    # the results come back through the queue and poll(). Reopen/Dismiss stay disabled meanwhile.
    def _set_busy(self, busy: bool, text: str = ""):
        self.busy = busy
        if busy and text:
            self.status.configure(text=text, fg=self.t.c["muted"])
        self._update_footer()

    def _open(self, cands: list[Candidate], again: bool = False):
        """again: the user asked to open a session reopened already once more (open_one)."""
        cands = [c for c in cands if c.state in SELECTABLE or (again and c.state == ST_REOPENED)]
        if not cands or self.busy:
            return
        n = len(cands)
        if n > CONFIRM_ABOVE and not messagebox.askyesno(
                APP_TITLE, ngettext("Open {n} session at once? Each one opens in its own terminal tab.",
                                    "Open {n} sessions at once? Each one opens in its own terminal tab.", n).format(n=n),
                parent=self.root):
            return
        self._set_busy(True, ngettext("Opening {n} session…", "Opening {n} sessions…", n).format(n=n))
        epochs = {s.env.env_id: s.epoch_ms for s in self.scans}
        # not a daemon: closing the window mid-launch must not cut off recording what was reopened
        threading.Thread(target=self._open_thread,
                         args=(cands, self._commands(), epochs, {c.key for c in cands} if again else set()),
                         name="clai-reopen-open").start()

    def _open_thread(self, cands: list[Candidate], cmds: dict, epochs: dict[str, int],
                     again: set[tuple[str, str]] | None = None):
        try:
            skipped: dict[tuple[str, str], str] = {}
            if self.demo:
                todo = cands
                results = [f"demo: would reopen {c.session_id[:8]}" for c in cands]
            else:
                from clai_reopen.launch import open_sessions

                try:
                    skipped = recheck_before_launch(cands, epochs, again or ())
                except Exception:
                    log.exception("re-check before launch failed; going by the scan")
                todo = [c for c in cands if c.key not in skipped]
                results = open_sessions(todo, config.load(), cmds) if todo else []
            self.q.put(("opened", (todo, skipped, results)))
        except Exception as exc:
            log.exception("open failed")
            self.q.put(("action_failed", (_("Opening failed."), _("Could not open the sessions:") + f"\n{exc}")))

    def _on_opened(self, todo: list[Candidate], skipped: dict[tuple[str, str], str], results: list[str]):
        from clai_reopen.launch import failed_ids

        errors = [r for r in results if r.startswith("ERROR")]
        failed = failed_ids(results)
        if failed is None:  # a launcher-wide failure: nothing was opened
            failed = {c.session_id[:8] for c in todo}
        ok = {c.key for c in todo if c.session_id[:8] not in failed}
        running = {k for k, why in skipped.items() if why == "running"}
        elsewhere = {k for k, why in skipped.items() if why == "reopened"}
        unchecked = {k for k, why in skipped.items() if why == "unchecked"}
        # ids and outcomes only: result lines carry session titles, which can be prompt text
        log.info("reopen: opened=%s failed=%s skipped=%s", sorted(k[1][:8] for k in ok), sorted(failed),
                 {k[1][:8]: why for k, why in skipped.items()})
        for c in self._all_candidates():
            if c.key in ok or c.key in elsewhere:
                c.state = ST_REOPENED
            elif c.key in running:
                c.state = ST_RUNNING
        for k in ok | elsewhere:
            self._acted[k] = (ST_REOPENED, now_ms())
        if ok and not self.demo:
            self._watch_reopened([c for c in todo if c.key in ok])
        for checked in self.checked_by_view.values():
            checked -= ok | running | elsewhere
        self.list.update_rows(ok | elsewhere, "reopened", _("Reopened"), _("Reopened"))
        if running:
            self.list.update_rows(running, "running", _("Running now"), _("Running"))
        parts = []
        if ok:
            parts.append((ngettext("Demo mode: {n} session would open", "Demo mode: {n} sessions would open", len(ok))
                          if self.demo else ngettext("Opened {n} session", "Opened {n} sessions", len(ok))
                          ).format(n=len(ok)))
        # i18n: the parts of one line, joined by " · ", e.g. "Opened 3 sessions · 1 failed · skipped 1 already running"
        if failed:
            parts.append(_("{n} failed").format(n=len(failed)))
        if running:
            parts.append(_("skipped {n} already running").format(n=len(running)))
        if elsewhere:
            parts.append(_("skipped {n} already reopened").format(n=len(elsewhere)))
        if unchecked:
            parts.append(_("held back {n}").format(n=len(unchecked)))
        self.flash(" · ".join(parts) if parts else _("Nothing was opened."),
                   error=bool(failed) or bool(unchecked) or not ok)
        if self._prune_filters():
            self.render(keep_scroll=True)
        if unchecked:
            envs = sorted({c.env.label for c in self._all_candidates() if c.key in unchecked})
            errors.append(ngettext("{n} session in {places} was not opened: that environment could not be checked "
                                   "just now, so the session may already be running there. It stays selected; try "
                                   "Reopen again in a moment.",
                                   "{n} sessions in {places} were not opened: that environment could not be checked "
                                   "just now, so the sessions may already be running there. They stay selected; try "
                                   "Reopen again in a moment.", len(unchecked)).format(n=len(unchecked),
                                                                                        places=join_labels(envs)))
        if errors:
            messagebox.showwarning(APP_TITLE, "\n".join(errors), parent=self.root)

    def _watch_reopened(self, cands: list[Candidate]):
        """For the minute after a reopen, note each session once its CLI is running: closed after that,
        terminal and all, it is offered again at the next Rescan (Claude Code leaves no other trace)."""
        from clai_reopen.detect.recheck import watch_reopened
        from clai_reopen.detect.scoring import REOPEN_GRACE_MS
        from clai_reopen.detect.store import Store
        from clai_reopen.sources import discover

        cfg, store = config.load(), Store()  # made here: the thread keeps to this window's settings and state

        def run():
            try:
                watch_reopened(cands, now_ms() + REOPEN_GRACE_MS, on_seen=lambda keys: self.q.put(("seen_running", keys)),
                               stop=lambda: self.closed, store=store,
                               find=lambda: discover(cfg, store, boot_stopped=False))
            except Exception:
                log.exception("watching reopened sessions failed")

        threading.Thread(target=run, name="clai-reopen-watch", daemon=True).start()

    def _on_seen_running(self, keys: set[tuple[str, str]]):
        shown = set()
        for c in self._all_candidates():
            if c.key in keys and c.state == ST_REOPENED:
                c.state = ST_RUNNING
                shown.add(c.key)
        if shown:
            self.list.update_rows(shown, "running", _("Running now"), _("Running"))

    def _reopened_at(self, c: Candidate) -> int:
        """When this session was last reopened, by this window or another clai-reopen (ms; 0: not known)."""
        at = self._acted.get(c.key, ("", 0))[1] if self._acted.get(c.key, ("",))[0] == ST_REOPENED else 0
        if not self.demo:
            from clai_reopen.detect.store import Store

            try:
                at = max(at, int(Store().load().get("reopened", {}).get(c.env.env_id, {}).get(c.session_id, 0) or 0))
            except (OSError, ValueError, TypeError):
                pass
        return at

    def open_selected(self):
        if self.view == BACKUPS:
            self.restore_selected()
            return
        self._open(self.list.selected())

    def open_one(self, c: Candidate):
        if self.view == BACKUPS:  # double-click in Backups restores
            self._restore([c])
            return
        if c.state == ST_REOPENED:
            self._open_again(c)
            return
        self._open([c])

    def _open_again(self, c: Candidate):
        """A session reopened already, opened once more on request: its terminal may have been closed since.
        While its CLI may still be starting that would be a second copy, so it asks first."""
        from clai_reopen.detect.scoring import REOPEN_GRACE_MS

        if self.busy:
            return
        if now_ms() - self._reopened_at(c) < REOPEN_GRACE_MS and not messagebox.askyesno(
                APP_TITLE, _("You reopened this session a moment ago. If its terminal is still opening, this "
                             "opens a second copy. Open it again?"), parent=self.root):
            return
        self._open([c], again=True)

    # Fork in: a new session from each one's conversation, in the CLI picked; the original stays as it is (so
    # a running session can be forked too). The same CLI forks it itself (Claude Code, Codex); Claude Code and
    # Codex get a new session written in their own format; Antigravity reads the conversation from a file.
    def _env_tools(self, env_id: str) -> set[str]:
        for s in self.scans:
            if s.env.env_id == env_id:
                return set(s.tools)
        return set()

    def _fork_targets(self, cands: list[Candidate]) -> list[str]:
        """The CLIs at least one of these sessions can be forked into: installed in its environment."""
        from clai_reopen.convert.fork import TARGETS

        have = {t for c in cands for t in self._env_tools(c.env.env_id)}
        return [t for t in TARGETS if t in have]

    def _fork_entries(self, cands: list[Candidate]) -> list[tuple[str, str]]:
        """(label, target) for the Fork in menus."""
        out = []
        for target in self._fork_targets(cands):
            tool = tools_mod.get(target)
            if tool.can_fork and all(x.tool == target for x in cands):
                # i18n: a Fork in menu item for the session's own CLI, e.g. "Claude Code (its own fork)"
                out.append((_("{tool} (its own fork)").format(tool=tool.label), target))
            else:
                out.append((tool.label, target))
        return out

    def _fork_submenu(self, parent: tk.Menu, cands: list[Candidate]) -> tk.Menu:
        if getattr(self, "_fork_sub", None) is not None:
            self._fork_sub.destroy()  # one at a time: a new one per popup would never be freed
        sub = self._fork_sub = tk.Menu(parent, tearoff=0, font=self.t.fonts["body"])
        for label, target in self._fork_entries(cands):
            sub.add_command(label=label, command=lambda t=target: self.fork_in(cands, t))
        return sub

    def fork_menu(self):
        """The Fork in button: the CLIs in a menu above it (the footer is at the bottom of the window)."""
        if self.view == BACKUPS or self.busy:
            return
        cands = self.list.selected()
        entries = self._fork_entries(cands)
        if not entries:
            return
        m = self._popup_menu()
        for label, target in entries:
            m.add_command(label=label, command=lambda t=target: self.fork_in(cands, t))
        m.update_idletasks()
        x = self.fork_btn.winfo_rootx()
        y = self.fork_btn.winfo_rooty() - m.winfo_reqheight() - self.t.px(4)
        try:
            m.tk_popup(x, max(0, y))
        finally:
            m.grab_release()

    def fork_in(self, cands: list[Candidate], target: str):
        if not cands or self.busy:
            return
        can = [c for c in cands if target in self._env_tools(c.env.env_id)]
        cant = len(cands) - len(can)
        if not can:
            return
        n = len(can)
        if n > CONFIRM_ABOVE and not messagebox.askyesno(
                APP_TITLE, ngettext("Fork {n} session at once? Each fork opens in its own terminal tab.",
                                    "Fork {n} sessions at once? Each fork opens in its own terminal tab.", n).format(n=n),
                parent=self.root):
            return
        self._set_busy(True, ngettext("Forking {n} session…", "Forking {n} sessions…", n).format(n=n))
        note = ""
        if cant:
            # i18n: part of the line after Fork in; {tool}: the CLI picked, e.g. "Codex"
            note = _("skipped {n}: {tool} isn't installed where they are").format(
                n=cant, tool=tools_mod.get(target).label)
        threading.Thread(target=self._fork_thread, args=(can, target, note, self._commands()),
                         name="clai-reopen-fork").start()

    def _fork_thread(self, cands: list[Candidate], target: str, note: str, cmds: dict):
        try:
            if self.demo:
                results = [f"demo: would fork {c.session_id[:8]} in {target}" for c in cands]
            else:
                results = fork_and_launch(cands, target, cmds)
            self.q.put(("forked", (cands, note, results)))
        except Exception as exc:
            log.exception("fork failed")
            self.q.put(("action_failed", (_("Forking failed."), _("Could not fork the sessions:") + f"\n{exc}")))

    def _on_forked(self, cands: list[Candidate], note: str, results: list[str]):
        from clai_reopen.launch import failed_ids

        errors = [r for r in results if r.startswith("ERROR")]
        failed = failed_ids(results)
        if failed is None:  # a launcher-wide failure: nothing was opened
            failed = {c.session_id[:8] for c in cands}
        ok = [c for c in cands if c.session_id[:8] not in failed]
        log.info("fork: forked=%s failed=%s", sorted(c.session_id[:8] for c in ok), sorted(failed))
        parts = []
        if ok:
            parts.append((ngettext("Demo mode: {n} session would be forked", "Demo mode: {n} sessions would be forked",
                                   len(ok)) if self.demo else
                          ngettext("Forked {n} session", "Forked {n} sessions", len(ok))).format(n=len(ok)))
        if failed:
            parts.append(_("{n} failed").format(n=len(failed)))
        if note:
            parts.append(note)
        self.flash(" · ".join(parts), error=bool(failed) or not ok)
        if errors:
            messagebox.showwarning(APP_TITLE, "\n".join(errors), parent=self.root)

    def dismiss(self, cands: list[Candidate] | None = None):
        cands = cands if cands is not None else self.list.selected()
        if not cands or self.busy or self.view == BACKUPS:
            return
        self._set_busy(True)
        if self.demo:
            self.q.put(("dismissed", cands))
            return
        threading.Thread(target=self._dismiss_thread, args=(cands,), name="clai-reopen-dismiss").start()

    def _dismiss_thread(self, cands: list[Candidate]):
        try:
            from clai_reopen.detect.store import Store

            Store().mark_dismissed([c.key for c in cands], now_ms())
            self.q.put(("dismissed", cands))
        except Exception as exc:
            log.exception("dismiss failed")
            self.q.put(("action_failed", (_("Hiding the sessions failed."), _("Could not save the change:")
                                          + f"\n{exc}")))

    def _on_dismissed(self, cands: list[Candidate]):
        keys = {c.key for c in cands}
        for c in self._all_candidates():
            if c.key in keys and c.state in SELECTABLE:
                c.state = ST_DISMISSED
        for k in keys:
            self._acted[k] = (ST_DISMISSED, now_ms())
        for checked in self.checked_by_view.values():
            checked -= keys
        # "All sessions" can still reopen a hidden session (as a re-render would allow too)
        self.list.update_rows(keys, "ended", _("Not offered"), _("Hidden"), selectable=self.view == 1)
        self.flash(ngettext("{n} session won't be offered again.", "{n} sessions won't be offered again.",
                            len(cands)).format(n=len(cands)))
        if self._prune_filters():
            self.render(keep_scroll=True)

    def flash(self, text: str, error: bool = False):
        c = self.t.c
        self._status_full = text
        self.status.configure(text=text, fg=c["error"] if error else c["success"])
        self._fit_footer()  # room for it first, then cut what still doesn't fit
        self.status.configure(text=self._fit_status(text))
        if self.status_job:
            self.root.after_cancel(self.status_job)
        self.status_job = self.root.after(8000, self._clear_status)

    def _clear_status(self):
        self.status_job = None
        self.status.configure(text="")
        self._status_full = ""
        self._fit_footer()  # the names come back when there is room for them again

    def _fit_status(self, text: str) -> str:
        """The result line cut with … to the room between the selection count and the buttons: in some
        languages it is longer than that, and Tk would cut it on the left, over the count. Its tooltip
        has all of it."""
        if not self.footer_inner.winfo_ismapped():
            return text
        self.root.update_idletasks()
        px = self.t.px
        left = max((w.winfo_x() + w.winfo_width() for w in (self.sel_label, self.sel_all, self.sel_none)
                    if w.winfo_ismapped()), default=0)
        room = self.dismiss_btn.winfo_x() - px(16) - left - px(16)
        return fit_text(text, self.t.fonts["body"], room) if room > 0 else text

    def _copy(self, text: str, done: str):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.flash(done)

    def _context_menu(self, c: Candidate, e: tk.Event):
        if self.view == BACKUPS:
            self._backup_context_menu(c, e)
            return
        m = self._popup_menu()
        can_open = (c.state in SELECTABLE or c.state == ST_REOPENED) and not self.busy  # reopened: closed since?
        m.add_command(label=_("Reopen this session"), command=lambda: self.open_one(c),
                      state="normal" if can_open else "disabled")
        sub = self._fork_submenu(m, [c])
        # i18n: a menu item opening a submenu of the CLIs (Claude Code, Codex, Antigravity)
        m.add_cascade(label=_("Fork in"), menu=sub, state="normal" if sub.index("end") is not None and not self.busy
                      else "disabled")
        running = self.backup_runner is not None and self.backup_runner.running
        m.add_command(label=_("Back up this session"), command=lambda: self.back_up_selected([c]),
                      state="disabled" if self.busy or running else "normal")
        m.add_separator()
        cmd = copy_command(c, self._commands().get((c.env.env_id, c.tool), c.tool))
        m.add_command(label=_("Copy resume command"), command=lambda: self._copy(cmd, _("Resume command copied.")))
        m.add_command(label=_("Copy folder path"), command=lambda: self._copy(c.cwd, _("Folder path copied.")))
        m.add_command(label=_("Copy session ID"), command=lambda: self._copy(c.session_id, _("Session ID copied.")))
        if c.state == ST_INTERRUPTED:
            m.add_separator()
            m.add_command(label=_("Don't offer again"), command=lambda: self.dismiss([c]),
                          state="disabled" if self.busy else "normal")
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()

    def _select_all_shortcut(self):
        # only "Before restart": in "All sessions" it would pick hundreds of old sessions (the Select all
        # link is hidden there for the same reason)
        if self.view != 0 or has_focus(self.search.entry):
            return None
        self.list.set_all(True)
        return "break"

    def _escape(self, _e):
        if self.search.value():
            self.search.clear()
        else:
            self.close()

    def open_settings(self, page: str | None = None):
        from clai_reopen.gui.settings import SettingsDialog

        SettingsDialog(self.root, self.t, self.scans, on_saved=self._settings_saved, demo=self.demo,
                       tray_missing=self._tray_factory is not None and self.cfg.get("tray", True)
                       and not self._in_tray(), checker=self._update_checker,
                       on_update=lambda rel: self.on_update_found(rel, force=True), start_page=page)

    def _settings_saved(self):
        from clai_reopen import autostart as startup

        try:
            if startup.is_enabled():
                self._close_banner()  # switched on in Settings: nothing left to offer
        except OSError:
            pass
        self.cfg = config.load()
        before = i18n.current()
        redo = i18n.set_language(i18n.resolve(self.cfg.get("language"))) != before
        setting = self.cfg.get("theme", "auto")
        if setting != self._theme_setting:  # only a change: a --theme given on the command line stays otherwise
            self._theme_setting = setting
            if retheme(self.t, setting):
                apply_window_chrome(self.root, self.t)
                redo = True
        if redo:
            self.rebuild()
        if self.cfg.get("tray", True):
            self.start_tray()
            self._set_tray_items()  # "Back up now" follows the backup folder
        else:
            self.stop_tray()
        self.backups, self._backup_cands = None, []  # the folder may have changed: read it again when shown
        self.refresh()


def run_window(autostart: bool = False, demo: bool = False, theme: str | None = None, view: str = "before",
               resident: bool = False, offer: bool = True) -> App | None:
    """Show the window (with its tray icon) until it quits. None if no window can be opened here."""
    if sys.platform == "darwin" and tk.TkVersion < 8.6:
        msg = (f"clai-reopen: this Python uses Tk {tk.TkVersion} (Apple's system Python), which does not work "
               "on current macOS. Use Python from python.org, or Homebrew Python with `brew install python-tk`. "
               "The CLI works regardless: `clai-reopen list`, `clai-reopen open`.")
        log.error(msg)
        print(msg, file=sys.stderr)
        return None
    _dpi_aware()
    try:
        root = tk.Tk(className="clai-reopen")
    except (tk.TclError, RuntimeError) as exc:  # RuntimeError: Python built against other Tk headers
        log.error("cannot open a window: %s", exc)
        print(f"clai-reopen: cannot open a window ({exc}). Use `clai-reopen list` / `open` instead.",
              file=sys.stderr)
        return None
    if autostart:
        root.withdraw()
    app = App(root, autostart=autostart, demo=demo, theme=theme, view={"all": 1, "backups": BACKUPS}.get(view, 0),
              resident=resident, tray_factory=None if demo else tray_mod.create, offer=offer)
    server = None
    if not demo:  # a second launch shows this window instead of opening another one
        from clai_reopen import instance

        try:  # "quit" comes from the Windows installer: like Quit in the tray menu
            server = instance.Server(lambda: app.q.put(("tray", tray_mod.OPEN)),
                                     on_quit=lambda: app.q.put(("tray", tray_mod.QUIT)), agent=resident,
                                     on_restart=lambda: app.q.put(("restart", None)))
        except OSError as exc:
            log.warning("a second launch will open a second window: %s", exc)
    try:
        root.mainloop()
    finally:
        if server is not None:
            server.close()
        if app.tray is not None:  # mainloop ended some other way than quit()
            app.tray.stop()
    return app


def run_gui(autostart: bool = False, demo: bool = False, theme: str | None = None, view: str = "before") -> int:
    """The app started by hand. A window that is already open comes forward instead. Otherwise, with no
    background watcher running, this window is the watcher too (Settings: Keep watching in the background),
    as if started at sign-in: it keeps going in the tray when closed, until Quit."""
    if not demo and not autostart:
        from clai_reopen.agent import run_agent

        return run_agent(autostart=False, show_window=True, outlive_window=False, theme=theme, view=view)
    return 0 if run_window(autostart=autostart, demo=demo, theme=theme, view=view) is not None else 2


__all__ = ["App", "run_gui", "copy_command", "project_name"]
