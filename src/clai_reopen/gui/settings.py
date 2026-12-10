"""Settings dialog: startup, reopening, appearance, the per-environment tracking hook, and About."""

from __future__ import annotations

import math
import subprocess
import sys
import threading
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
    i18n,
    paths,
    retention,
)
from clai_reopen.gui.theme import Theme, title_bar
from clai_reopen.gui.widgets import LinkLabel, RoundButton, Segmented, has_focus, icon, round_rect
from clai_reopen.i18n import N_, _
from clai_reopen.model import EnvScan

# the labels are translated where they are shown (program names are not)
TERMINALS = {
    "win32": ("windows", [("auto", N_("Automatic")), ("wt", "Windows Terminal"), ("console", N_("Console window"))]),
    "darwin": ("macos", [("auto", N_("Automatic")), ("terminal", "Terminal"), ("iterm", "iTerm2")]),
}
LINUX_TERMINALS = ["auto", "gnome-terminal", "ptyxis", "konsole", "xfce4-terminal", "kitty", "wezterm",
                   "alacritty", "foot", "tilix", "ghostty", "x-terminal-emulator", "tmux"]
THEMES = [("auto", N_("Match system")), ("light", N_("Light")), ("dark", N_("Dark"))]
LOOKBACK_MIN, LOOKBACK_MAX = 1, 168  # hours
AUTOSTART_HINT = N_("After a restart it offers the sessions that were open, if there are any. No administrator "
                    "rights needed.")
AUTOSTART_HINT_WSL = N_("Linux under WSL has no sign-in startup: turn this on in clai-reopen on Windows, which "
                        "also covers your WSL distros.")


def tray_hint(missing: bool) -> str:
    """What the tray switch does, and why no icon may be showing."""
    if sys.platform == "darwin":  # minimizing goes to the Dock, as on every Mac
        # i18n: under "Show an icon in the menu bar"
        text = _("Closing the window puts it there; click the icon to open it again.")
    else:
        # i18n: under "Show an icon in the system tray"
        text = _("Minimizing or closing the window puts it there.")
    if sys.platform.startswith("linux"):
        text += " " + _("Needs a desktop with a tray (GNOME: the AppIndicator extension).")
    if missing:
        text += " " + _("No tray icon is showing right now.")
    return text


# The languages whose script needs fonts of its own: their name in English, and fontconfig's name for them
OWN_SCRIPT = {"ja": ("Japanese", "ja"), "ko": ("Korean", "ko"), "zh_CN": ("Chinese, simplified", "zh-cn")}


def language_choices(no_font: set[str] | frozenset[str] = frozenset()) -> list[tuple[str, str]]:
    """(setting, label) for the Language menu: Automatic (with the language it picks), then each language
    in its own name; one in `no_font` also in English, since its own name would show as boxes."""
    auto = _("Automatic ({language})").format(language=i18n.NAMES[i18n.detect()])
    return [(i18n.AUTO, auto), *((code, f"{name} ({OWN_SCRIPT[code][0]})" if code in no_font else name)
                                 for code, name in i18n.LANGUAGES)]


def languages_without_font() -> set[str]:
    """The languages of OWN_SCRIPT that no installed font can show (Linux, asking fontconfig as Tk does there;
    a desktop without Chinese, Japanese or Korean fonts is common). Windows and macOS have them all."""
    if not sys.platform.startswith("linux"):
        return set()
    missing = set()
    for code, (_english, fc_lang) in OWN_SCRIPT.items():
        try:
            r = subprocess.run(["fc-list", f":lang={fc_lang}", "family"], capture_output=True, text=True,
                               timeout=5)
        except (OSError, subprocess.SubprocessError):
            return set()  # can't tell: the names as they are
        if r.returncode == 0 and not r.stdout.strip():
            missing.add(code)
    return missing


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
                 tray_missing: bool = False, checker=None, on_update=None):
        super().__init__(master)
        self.t = theme
        self.demo = demo
        self.checker = checker  # (force) -> a newer Release or None; raises update.UpdateError
        self.on_update = on_update  # a newer release was found by "Check now"
        self._check_result = None
        c, px, f = theme.c, theme.px, theme.fonts
        self.title(_("clai-reopen settings (demo: not saved)") if demo else _("clai-reopen settings"))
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
        RoundButton(fi, theme, _("Save"), self.save, kind="primary", bg=c["chrome"], height=38).pack(side="right")
        RoundButton(fi, theme, _("Cancel"), self.destroy, bg=c["chrome"], height=38, font=f["button2"]).pack(
            side="right", padx=(0, px(10)))

        # the tabs stay put; the pages below them scroll if the screen is too short (many WSL distros)
        top = tk.Frame(self, bg=c["window"])
        top.pack(fill="x", padx=px(28), pady=(px(20), px(6)))
        tk.Label(top, text=_("Settings"), font=f["h1_compact"], fg=c["text"], bg=c["window"]).pack(anchor="w")
        self.tabs = Segmented(top, theme, [_(name) for name, _build in self.PAGES], self.show_page)
        self.tabs.pack(anchor="w", pady=(px(14), 0))
        holder = tk.Frame(self, bg=c["window"])
        holder.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(holder, bg=c["window"], highlightthickness=0, bd=0)
        self.canvas.pack(side="left", fill="both", expand=True)
        inner = tk.Frame(self.canvas, bg=c["window"])
        self.canvas.create_window(0, 0, window=inner, anchor="nw")
        body = tk.Frame(inner, bg=c["window"])
        body.pack(fill="both", expand=True, padx=px(28), pady=(px(8), px(20)))
        # every page in the same cell: the dialog keeps the size of the largest, so switching doesn't jump
        self.pages: list[tk.Frame] = []
        for _name, build in self.PAGES:
            page = tk.Frame(body, bg=c["window"])
            page.grid(row=0, column=0, sticky="nsew")
            getattr(self, build)(page, scans, tray_missing)
            self.pages.append(page)
        self.show_page(0)

        self._fit_to_screen(holder, inner, foot)
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Return>", lambda e: self.save())
        x = master.winfo_rootx() + max(0, (master.winfo_width() - self.winfo_reqwidth()) // 2)
        y = master.winfo_rooty() + max(0, (master.winfo_height() - self.winfo_reqheight()) // 3)
        x = max(0, min(x, self.winfo_screenwidth() - self.winfo_reqwidth()))
        y = max(0, min(y, self.winfo_screenheight() - self.winfo_reqheight() - px(80)))
        self.geometry(f"+{x}+{y}")
        self.tabs.focus_set()
        if master.winfo_viewable():  # a transient of a hidden window stays hidden: waiting would hang
            try:
                self.wait_visibility()  # X11: grabbing a window that is not mapped yet fails
                self.grab_set()
            except tk.TclError:
                pass

    # i18n: Settings tabs ("Claude Code" is the product's name)
    PAGES = [(N_("General"), "_page_general"), (N_("Reopening"), "_page_reopening"), ("Claude Code", "_page_claude"),
             (N_("About"), "_page_about")]

    def show_page(self, index: int):
        self.pages[index].tkraise()
        if self.tabs.selected != index:
            self.tabs.set(index=index)

    def _page_general(self, page: tk.Frame, scans, tray_missing: bool):
        theme, c, px, f = self.t, self.t.c, self.t.px, self.t.fonts
        self.c_autostart = CheckRow(page, theme, _("Start clai-reopen when I sign in"), autostart.is_enabled(),
                                    _(AUTOSTART_HINT_WSL) if paths.is_wsl() else _(AUTOSTART_HINT))
        self.c_autostart.pack(anchor="w", fill="x", pady=(px(6), 0))
        self.c_resident = CheckRow(page, theme, _("Keep watching in the background"),
                                   bool(self.cfg.get("agent_resident", True)),
                                   _("Notes which sessions are open once a minute. Recommended."))
        self.c_resident.pack(anchor="w", fill="x", pady=(px(12), 0))
        self.c_tray = CheckRow(page, theme, _("Show an icon in the menu bar") if sys.platform == "darwin"
                               else _("Show an icon in the system tray"), bool(self.cfg.get("tray", True)),
                               tray_hint(tray_missing))
        self.c_tray.pack(anchor="w", fill="x", pady=(px(12), 0))

        # Language and Theme, their labels in one column
        grid = tk.Frame(page, bg=c["window"])
        grid.pack(anchor="w", fill="x", pady=(px(18), 0))
        tk.Label(grid, text=_("Language"), font=f["body"], fg=c["text"], bg=c["window"]).grid(
            row=0, column=0, sticky="w", padx=(0, px(14)))
        self.language_values = language_choices(languages_without_font())
        cur_lang = str(self.cfg.get("language", i18n.AUTO))
        cur_lang = cur_lang if cur_lang in dict(self.language_values) else i18n.AUTO
        self.v_language = tk.StringVar(value=cur_lang)  # the setting: "auto" or a language code
        self.lang_btn = RoundButton(grid, theme, dict(self.language_values)[cur_lang], self._language_menu,
                                    dropdown=True, height=34, font=f["body"])
        self.lang_btn.grid(row=0, column=1, sticky="w")
        self._lang_menu: tk.Menu | None = None
        tk.Label(grid, text=_("Theme"), font=f["body"], fg=c["text"], bg=c["window"]).grid(
            row=1, column=0, sticky="w", padx=(0, px(14)), pady=(px(12), 0))
        self.theme_values = [k for k, _lbl in THEMES]
        cur_theme = self.cfg.get("theme", "auto")
        self.theme_seg = Segmented(grid, theme, [_(lbl) for _key, lbl in THEMES], lambda i: None)
        self.theme_seg.set(index=self.theme_values.index(cur_theme) if cur_theme in self.theme_values else 0)
        self.theme_seg.grid(row=1, column=1, sticky="w", pady=(px(12), 0))
        tk.Label(page, text=_("The theme applies the next time the window opens."), font=f["small"], fg=c["muted"],
                 bg=c["window"]).pack(anchor="w", pady=(px(4), 0))

    def _language_menu(self):
        """The languages, each in its own name, under the button."""
        if self._lang_menu is None:
            c = self.t.c
            self._lang_menu = tk.Menu(self, tearoff=0, font=self.t.fonts["body"], bg=c["window"], fg=c["text"],
                                      activebackground=c["row_focus"], activeforeground=c["text"],
                                      selectcolor=c["accent"])
            for code, label in self.language_values:
                self._lang_menu.add_radiobutton(label=label, value=code, variable=self.v_language,
                                                command=self._language_chosen)
        b = self.lang_btn
        try:
            self._lang_menu.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height() + self.t.px(4))
        finally:
            self._lang_menu.grab_release()

    def _language_chosen(self):
        self.lang_btn.configure_button(text=dict(self.language_values)[self.v_language.get()])

    def _style_menu(self, om: tk.OptionMenu):
        c, f = self.t.c, self.t.fonts
        om.configure(font=f["body"], bg=c["btn_bg"], fg=c["text"], activebackground=c["btn_hover"],
                     activeforeground=c["text"], relief="flat", highlightthickness=1,
                     highlightbackground=c["btn_border"])
        om["menu"].configure(font=f["body"], bg=c["window"], fg=c["text"])

    def _page_reopening(self, page: tk.Frame, scans, tray_missing: bool):
        theme, c, px, f = self.t, self.t.c, self.t.px, self.t.fonts
        self.c_keep = CheckRow(page, theme, _("Keep the terminal tab open after the session ends"),
                               bool(self.cfg.get("keep_shell_open", True)))
        self.c_keep.pack(anchor="w", fill="x", pady=(px(6), 0))
        row = tk.Frame(page, bg=c["window"])
        row.pack(anchor="w", fill="x", pady=(px(16), 0))
        # i18n: before a number box; the line reads "Also list sessions active up to [12] hours before the restart"
        tk.Label(row, text=_("Also list sessions active up to"), font=f["body"], fg=c["text"], bg=c["window"]).pack(
            side="left")
        self.v_lookback = tk.StringVar(value=str(self.cfg.get("lookback_hours", 12)))
        self.spin = tk.Spinbox(row, from_=LOOKBACK_MIN, to=LOOKBACK_MAX, width=4, textvariable=self.v_lookback,
                               font=f["body"], relief="flat", bg=c["input_bg"], fg=c["text"],
                               buttonbackground=c["btn_bg"], insertbackground=c["text"], highlightthickness=1,
                               highlightbackground=c["input_border"], highlightcolor=c["accent"])
        self.spin.pack(side="left", padx=px(8))
        # i18n: after the number box (see "Also list sessions active up to")
        tk.Label(row, text=_("hours before the restart"), font=f["body"], fg=c["text"], bg=c["window"]).pack(
            side="left")

        key, choices = TERMINALS.get(sys.platform, ("linux", [(x, x) for x in LINUX_TERMINALS]))
        self.term_key = key
        current = str(self.cfg.get("terminal", {}).get(key, "auto"))
        # i18n: followed by a choice of terminal programs
        tk.Label(page, text=_("Open sessions in"), font=f["body"], fg=c["text"], bg=c["window"]).pack(
            anchor="w", pady=(px(18), px(6)))
        self.term_values = [k for k, _lbl in choices]
        self.term_seg: Segmented | None = None
        self.v_term: tk.StringVar | None = None
        if len(choices) <= 3:
            idx = self.term_values.index(current) if current in self.term_values else 0
            self.term_seg = Segmented(page, theme, [_(lbl) for _key, lbl in choices], lambda i: None)
            self.term_seg.set(index=idx)
            self.term_seg.pack(anchor="w")
        else:
            self.v_term = tk.StringVar(value=current)
            om = tk.OptionMenu(page, self.v_term, *self.term_values)
            self._style_menu(om)
            om.pack(anchor="w")

    def _heading(self, page: tk.Frame, text: str, hint: str, top: int):
        c, px, f = self.t.c, self.t.px, self.t.fonts
        tk.Label(page, text=text, font=f["body_bold"], fg=c["text"], bg=c["window"]).pack(anchor="w",
                                                                                         pady=(px(top), 0))
        tk.Label(page, text=hint, font=f["small"], fg=c["muted"], bg=c["window"], justify="left",
                 wraplength=px(500)).pack(anchor="w", pady=(px(2), px(8)))

    def _page_claude(self, page: tk.Frame, scans, tray_missing: bool):
        """Claude Code's settings.json in each environment: how long it keeps sessions, and the hook."""
        theme, c, px, f = self.t, self.t.c, self.t.px, self.t.fonts
        self._heading(page, _("Keep sessions"), _("Claude Code deletes old sessions (cleanupPeriodDays, 30 days "
                                                  "unless set). Deleted sessions can't be reopened."), 6)
        self.c_retention_ask = CheckRow(page, theme, _("Ask when clai-reopen starts"),
                                        bool(self.cfg.get("retention_ask", True)))
        self.c_retention_ask.pack(anchor="w", fill="x", pady=(0, px(6)))
        self.retention_rows = {}
        envs = [] if self.demo else retention.envs_with_claude([s.env for s in scans])
        for env in envs:
            rr = tk.Frame(page, bg=c["window"])
            rr.pack(fill="x", pady=px(3))
            tk.Label(rr, text=env.label, font=f["body_bold"], fg=c["text"], bg=c["window"]).pack(side="left")
            lbl = tk.Label(rr, text="", font=f["small"], bg=c["window"])
            lbl.pack(side="left", padx=px(10))
            btn = RoundButton(rr, theme, _("Keep {duration}").format(duration=retention.describe(retention.KEEP_DAYS)),
                              lambda e=env: self._keep_sessions(e), height=30, font=f["small"], min_width=84)
            self.retention_rows[env.env_id] = (lbl, btn)
            self._show_retention(env)
        if not envs and not self.demo:
            tk.Label(page, text=_("Environments with Claude Code appear here once the first scan has finished."),
                     font=f["small"], fg=c["muted"], bg=c["window"]).pack(anchor="w")

        self._heading(page, _("Tracking hook"),
                      _("Optional. A small hook in Claude's settings records when sessions start and end, so a "
                        "session you closed yourself is never offered. Detection works without it."), 20)
        self.hook_rows = {}
        for s in scans:
            hr = tk.Frame(page, bg=c["window"])
            hr.pack(fill="x", pady=px(3))
            tk.Label(hr, text=s.env.label, font=f["body_bold"], fg=c["text"], bg=c["window"]).pack(side="left")
            installed = (not self.demo) and hook.is_installed(hook.settings_path_for(s.env))
            lbl = tk.Label(hr, text="", font=f["small"], bg=c["window"])
            lbl.pack(side="left", padx=px(10))
            btn = RoundButton(hr, theme, "", lambda e=s.env: self._hook(e), height=30, font=f["small"], min_width=84)
            btn.pack(side="right")
            if self.demo:
                btn.configure_button(enabled=False)
            self.hook_rows[s.env.env_id] = (lbl, btn)
            self._show_hook(s.env.env_id, installed)
        if not scans:
            tk.Label(page, text=_("Environments appear here once the first scan has finished."), font=f["small"],
                     fg=c["muted"], bg=c["window"]).pack(anchor="w")

    def _page_about(self, page: tk.Frame, scans, tray_missing: bool):
        theme, c, px, f = self.t, self.t.c, self.t.px, self.t.fonts
        tk.Frame(page, bg=c["window"], height=px(6)).pack()
        self._about(page)
        # New versions: next to the version number they compare against
        self.c_update = CheckRow(page, theme, _("Check for new versions"), bool(self.cfg.get("update_check", True)),
                                 _("Asks GitHub at start and every 6 hours, and offers a new version. Sends nothing "
                                   "about you."))
        self.c_update.pack(anchor="w", fill="x", pady=(px(18), 0))
        urow = tk.Frame(page, bg=c["window"])
        urow.pack(anchor="w", fill="x", pady=(px(4), 0), padx=(px(32), 0))
        self.check_btn = RoundButton(urow, theme, _("Check now"), self.check_now, kind="link", font=f["small_bold"],
                                     height=24)
        self.check_btn.pack(side="left")
        self.check_label = tk.Label(urow, text="", font=f["small"], fg=c["muted"], bg=c["window"], justify="left",
                                    wraplength=px(380))
        self.check_label.pack(side="left", padx=px(10))
        if self.demo or self.checker is None:
            self.check_btn.configure_button(enabled=False)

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

    def check_now(self):
        """Ask GitHub now (on a worker thread); the answer shows next to the button."""
        checker = self.checker
        if checker is None or self._check_result is not None:
            return
        self.check_btn.configure_button(enabled=False)
        self.check_label.configure(text=_("Checking…"), fg=self.t.c["muted"])
        result: list[tuple[str, object]] = []
        self._check_result = result

        def work():
            try:
                result.append(("ok", checker(True)))
            except Exception as exc:  # update.UpdateError, or anything unexpected: shown, never raised in Tk
                result.append(("error", str(exc)))

        threading.Thread(target=work, name="clai-reopen-check-now", daemon=True).start()
        self.after(100, self._check_done)

    def _check_done(self):
        if not self.winfo_exists():
            return
        if not self._check_result:
            self.after(100, self._check_done)
            return
        kind, value = self._check_result[0]
        self._check_result = None
        self.check_btn.configure_button(enabled=True)
        c = self.t.c
        if kind == "error":
            self.check_label.configure(text=_("Couldn't check: {error}").format(error=value), fg=c["error"])
        elif value is None:
            self.check_label.configure(text=_("You have the latest version ({version}).").format(version=__version__),
                                       fg=c["success"])
        else:
            self.check_label.configure(text=_("Version {version} is available: it's offered at the top of the "
                                              "window.").format(version=getattr(value, "version", "?")), fg=c["text"])
            if self.on_update:
                self.on_update(value)

    def _about(self, parent):
        t = self.t
        c, f, px = t.c, t.fonts, t.px
        tk.Label(parent, text=f"clai-reopen {__version__}  ·  " + _("free and open source (MIT license)"),
                 font=f["body"], fg=c["text"], bg=c["window"]).pack(anchor="w")
        made = tk.Frame(parent, bg=c["window"])
        made.pack(anchor="w", pady=(px(4), 0))
        # i18n: followed by the author's name
        tk.Label(made, text=_("Made by"), font=f["body"], fg=c["muted"], bg=c["window"]).pack(side="left")
        LinkLabel(made, t, AUTHOR, AUTHOR_WEBSITE, font=f["body_bold"]).pack(side="left", padx=(px(4), 0))
        for links in (((_("Website"), AUTHOR_WEBSITE), ("LinkedIn", AUTHOR_LINKEDIN),
                       (AUTHOR_EMAIL, f"mailto:{AUTHOR_EMAIL}")),
                      ((_("Source code on GitHub"), REPO_URL), (_("Report a problem"), ISSUES_URL))):
            row = tk.Frame(parent, bg=c["window"])
            row.pack(anchor="w", pady=(px(6), 0))
            for i, (label, url) in enumerate(links):
                if i:
                    tk.Label(row, text="·", font=f["body"], fg=c["faint"], bg=c["window"]).pack(side="left",
                                                                                               padx=px(8))
                LinkLabel(row, t, label, url).pack(side="left")

    def _show_retention(self, env):
        lbl, btn = self.retention_rows[env.env_id]
        st = retention.status(env)
        ok = st.days >= retention.KEEP_DAYS or st.source == "unreadable"  # unreadable: Claude doesn't clean up
        lbl.configure(text=st.text(), fg=self.t.c["success"] if ok and st.source != "unreadable"
                      else self.t.c["muted"])
        if st.too_short:
            btn.pack(side="right")
        else:
            btn.pack_forget()

    def _keep_sessions(self, env):
        if self.demo:
            return
        try:
            msg = retention.keep(env)
        except (hook.HookError, OSError) as exc:
            messagebox.showerror("clai-reopen", str(exc), parent=self)
            return
        self._show_retention(env)
        messagebox.showinfo("clai-reopen", msg + "\n\n" + _("Claude Code reads it the next time it starts."), parent=self)

    def _show_hook(self, env_id: str, installed: bool):
        lbl, btn = self.hook_rows[env_id]
        # i18n: the state of the tracking hook in one environment
        lbl.configure(text=_("installed") if installed else _("not installed"),
                      fg=self.t.c["success"] if installed else self.t.c["muted"])
        btn.configure_button(text=_("Remove") if installed else _("Install"))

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
        messagebox.showinfo("clai-reopen", msg + "\n\n" + _("It applies to sessions started from now on."), parent=self)

    def save(self):
        lookback = parse_lookback(self.v_lookback.get())
        if lookback is None:
            messagebox.showerror("clai-reopen", _("Enter a number of hours from {min} to {max}.").format(
                min=LOOKBACK_MIN, max=LOOKBACK_MAX), parent=self)
            self.spin.focus_set()
            return
        if self.demo:  # demo mode shows made-up data: never touch the real config or autostart
            messagebox.showinfo("clai-reopen", _("Demo mode: settings are not saved."), parent=self)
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
        self.cfg["update_check"] = self.c_update.value
        self.cfg["retention_ask"] = self.c_retention_ask.value
        self.cfg["language"] = self.v_language.get()
        try:
            config.save(self.cfg)
        except OSError as exc:
            messagebox.showerror("clai-reopen", _("Could not save the settings: {error}").format(error=exc),
                                 parent=self)
            return
        notice = ""
        try:
            if self.c_autostart.value and not autostart.is_enabled():
                log_msg = autostart.enable()
                if paths.is_wsl():  # nothing was turned on: say where it is done
                    notice = _(AUTOSTART_HINT_WSL)
                elif sys.platform == "darwin" and log_msg.startswith("enabled"):
                    notice = _("clai-reopen starts when you sign in, from your next sign-in on.")
            elif not self.c_autostart.value and autostart.is_enabled():
                autostart.disable()
        except OSError as exc:
            messagebox.showerror("clai-reopen", _("Startup at sign-in: {error}").format(error=exc), parent=self)
        if notice:
            messagebox.showinfo("clai-reopen", notice, parent=self)
        self.destroy()
        if self.on_saved:
            self.on_saved()
