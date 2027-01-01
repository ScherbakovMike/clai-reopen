"""The window's backup parts: Settings > Backup, the password dialog, and the runner that backs up on a worker
thread (asking before the first, possibly large, backup) and reports into the window."""

from __future__ import annotations

import logging
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from tkinter import filedialog, messagebox

from clai_reopen import config
from clai_reopen import tools as tools_mod
from clai_reopen.gui.theme import Theme, title_bar
from clai_reopen.gui.widgets import CheckRow, RoundButton, Segmented
from clai_reopen.i18n import N_, _, ngettext
from clai_reopen.model import now_ms
from clai_reopen.util import fmt_time

log = logging.getLogger(__name__)

# i18n: how often automatic backups run (Settings > Backup)
INTERVALS = [(1, N_("Every hour")), (6, N_("Every 6 hours")), (24, N_("Daily")), (168, N_("Weekly"))]
APP_TITLE = "clai-reopen"


BIG_SESSION = 32 * 1024 * 1024  # bytes: a session this size shows how far its copy is


def fit_chars(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def fmt_size(n: int) -> str:
    if n < 1024 * 1024:
        return _("{n} KB").format(n=max(1, round(n / 1024)) if n else 0)
    if n < 1024 ** 3:
        return _("{n} MB").format(n=f"{n / 1024 ** 2:.1f}".rstrip("0").rstrip("."))
    return _("{n} GB").format(n=f"{n / 1024 ** 3:.1f}".rstrip("0").rstrip("."))


def open_in_file_manager(path: Path) -> None:
    try:
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
    except OSError:
        log.warning("opening %s failed", path, exc_info=True)


def last_backup_text(last: dict) -> str:
    """'Last backup: today 09:12 · 642 sessions · 2.1 GB written' or why it failed."""
    if not last:
        return _("No backup yet.")
    now = now_ms()
    parts = []
    finished = int(last.get("finished_ms") or 0)
    if finished:
        parts.append(_("Last backup: {when}").format(when=fmt_time(finished, now)))
    n = int(last.get("backed_up") or 0)
    parts.append(ngettext("{n} session saved", "{n} sessions saved", n).format(n=n))
    if last.get("bytes_written"):
        parts.append(fmt_size(int(last["bytes_written"])))
    text = " · ".join(parts)
    if last.get("error"):
        text += "\n" + _("The last try failed: {error}").format(error=last["error"])
    elif last.get("failed_count"):
        text += "\n" + ngettext("{n} session couldn't be saved (details in the log).",
                                "{n} sessions couldn't be saved (details in the log).",
                                int(last["failed_count"])).format(n=int(last["failed_count"]))
    return text


class PasswordDialog(tk.Toplevel):
    """Asks for a password (twice for a new one) and whether to remember it here. .result: (password,
    remember) or None."""

    def __init__(self, master, theme: Theme, title: str, message: str, new: bool, remember: bool = True,
                 show_remember: bool = True):
        super().__init__(master)
        self.t = theme
        c, px, f = theme.c, theme.px, theme.fonts
        self.result: tuple[str, bool] | None = None
        self.new = new
        self.title(title)
        self.configure(bg=c["window"])
        title_bar(self, theme)
        self.transient(master)
        self.resizable(False, False)
        body = tk.Frame(self, bg=c["window"])
        body.pack(fill="both", padx=px(24), pady=(px(20), px(12)))
        tk.Label(body, text=message, font=f["body"], fg=c["text"], bg=c["window"], justify="left",
                 wraplength=px(400)).pack(anchor="w")
        self.entries: list[tk.Entry] = []
        for label in ([_("Password"), _("Repeat it")] if new else [_("Password")]):
            tk.Label(body, text=label, font=f["small"], fg=c["muted"], bg=c["window"]).pack(anchor="w",
                                                                                           pady=(px(12), px(2)))
            e = tk.Entry(body, show="•", font=f["body"], relief="flat", bg=c["input_bg"], fg=c["text"],
                         insertbackground=c["text"], highlightthickness=1, highlightbackground=c["input_border"],
                         highlightcolor=c["accent"], width=34)
            e.pack(anchor="w", fill="x", ipady=px(4))
            self.entries.append(e)
        self.error = tk.Label(body, text="", font=f["small"], fg=c["error"], bg=c["window"], justify="left",
                              wraplength=px(400))
        self.error.pack(anchor="w", pady=(px(6), 0))
        self.remember = CheckRow(body, theme, _("Remember it on this computer"), remember,
                                 _("Needed for automatic backups. Kept where only your account can read it."))
        if show_remember:
            self.remember.pack(anchor="w", fill="x", pady=(px(8), 0))
        if new:
            tk.Label(body, text=_("Without the password nobody can open these backups, you included. Write it "
                                  "down somewhere safe."), font=f["small"], fg=c["warning"], bg=c["window"],
                     justify="left", wraplength=px(400)).pack(anchor="w", pady=(px(10), 0))
        foot = tk.Frame(self, bg=c["chrome"])
        foot.pack(fill="x", side="bottom")
        fi = tk.Frame(foot, bg=c["chrome"])
        fi.pack(fill="x", padx=px(24), pady=px(12))
        RoundButton(fi, theme, _("OK"), self._ok, kind="primary", bg=c["chrome"], height=36).pack(side="right")
        RoundButton(fi, theme, _("Cancel"), self.destroy, bg=c["chrome"], height=36, font=f["button2"]).pack(
            side="right", padx=(0, px(10)))
        self.bind("<Return>", lambda e: self._ok())
        self.bind("<Escape>", lambda e: self.destroy())
        self.update_idletasks()
        x = master.winfo_rootx() + max(0, (master.winfo_width() - self.winfo_reqwidth()) // 2)
        y = master.winfo_rooty() + max(0, (master.winfo_height() - self.winfo_reqheight()) // 3)
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.entries[0].focus_set()
        try:
            self.wait_visibility()
            self.grab_set()
        except tk.TclError:
            pass

    def _ok(self):
        pw = self.entries[0].get()
        if not pw:
            self.error.configure(text=_("Enter a password."))
            return
        if self.new and len(pw) < 8:
            self.error.configure(text=_("Use at least 8 characters."))
            return
        if self.new and self.entries[1].get() != pw:
            self.error.configure(text=_("The two passwords differ."))
            return
        self.result = (pw, self.remember.value)
        self.destroy()


def ask_password(master, theme: Theme, title: str, message: str, new: bool = False, remember: bool = True,
                 show_remember: bool = True) -> tuple[str, bool] | None:
    d = PasswordDialog(master, theme, title, message, new, remember, show_remember)
    master.wait_window(d)
    return d.result


class BackupRunner:
    """'Back up now' on a worker thread. The first backup on this PC is counted first and asked about (it can
    be gigabytes); a protected one without a remembered key asks for the password. Callbacks run on the Tk
    thread: progress(text), done(result or None, error text or "")."""

    def __init__(self, widget: tk.Misc, theme: Theme, progress: Callable[[str], None],
                 done: Callable[[object, str], None]):
        self.w, self.t = widget, theme
        self.progress, self.done = progress, done
        self.q: queue.Queue = queue.Queue()
        self.running = False
        self.stop = threading.Event()
        self.only: set[str] | None = None  # entry keys of picked sessions; None: everything that changed

    def start(self, password: str | None = None, only: set[str] | None = None):
        from clai_reopen.backup import engine

        if self.running:
            return
        cfg = config.load()
        s = engine.Settings.of(cfg)
        if s.folder is None:
            self.done(None, _("Choose a backup folder first (Settings > Backup)."))
            return
        self.running = True
        self.only = only
        # the first full backup is counted and asked about (it can be gigabytes); picked sessions are not
        first = only is None and not engine.last_result().get("finished_ms")
        self.progress(_("Counting the sessions…") if first else _("Backing up…"))
        threading.Thread(target=self._work, args=(cfg, password, first), name="clai-reopen-backup",
                         daemon=True).start()
        self.w.after(150, self._poll)

    def _work(self, cfg: dict, password: str | None, first: bool):
        from clai_reopen.backup import engine

        try:
            if first:
                est = engine.run_backup(cfg, dry_run=True)
                self.q.put(("confirm", (est, password)))
                return
            self._run(cfg, password)
        except engine.NeedPassword as exc:
            self.q.put(("password", (str(exc), password)))
        except Exception as exc:
            log.warning("backup failed", exc_info=True)
            self.q.put(("done", (None, str(exc))))

    def _run(self, cfg: dict, password: str | None):
        from clai_reopen.backup import engine

        now = {"n": 0, "of": 0, "title": "", "at": 0.0}

        def progress(done: int, total: int, title: str):
            if done >= total:  # the end: the list of backups is being saved
                return
            now.update(n=done + 1, of=total, title=title)  # the one being backed up, counted from 1
            self.q.put(("progress", _("Backing up {done} of {total}…").format(done=done + 1, total=total)))

        def on_bytes(phase: str, done: int, of: int):
            # a big session (Claude Code's can be gigabytes) takes minutes: say how far it is, 5 times a second
            t = time.monotonic()
            if of < BIG_SESSION or (t - now["at"] < 0.2 and done < of):
                return
            now["at"] = t
            title = fit_chars(now["title"], 40)
            text = (_("Copying {title}: {done} of {size}…") if phase == "read" else
                    _("Saving {title} to the backup folder: {done} of {size}…")).format(
                title=title, done=fmt_size(done), size=fmt_size(of))
            if now["of"] > 1:
                text = f"{now['n']}/{now['of']} · {text}"
            self.q.put(("progress", text))

        started = time.monotonic()
        res = engine.run_backup(cfg, password, progress=progress, on_bytes=on_bytes, should_stop=self.stop.is_set,
                                only=self.only)
        log.info("backup (%s): %d backed up, %d unchanged, %d skipped, %d failed, %s read, in %.1f s",
                 f"{len(self.only)} picked" if self.only is not None else "all", res.backed_up, res.unchanged,
                 res.skipped, len(res.failed), fmt_size(res.bytes_source), time.monotonic() - started)
        self.q.put(("done", (res, "")))

    def _poll(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "progress":
                    self.progress(payload)
                elif kind == "confirm":
                    self._confirm(*payload)
                elif kind == "password":
                    self._password(*payload)
                elif kind == "done":
                    self.running = False
                    self.done(*payload)
                    return
        except queue.Empty:
            pass
        except tk.TclError:  # the window closed
            return
        if self.running:
            self.w.after(150, self._poll)

    def _confirm(self, est, password):
        from clai_reopen.backup import engine

        s = engine.Settings.of(config.load())
        n = est.backed_up
        msg = ngettext("Back up {n} session ({size} before compression) to\n{folder}?",
                       "Back up {n} sessions ({size} before compression) to\n{folder}?", n).format(
            n=n, size=fmt_size(est.bytes_source), folder=s.folder)
        msg += "\n\n" + _("After this first one, only sessions that changed are backed up again.")
        if n and not messagebox.askokcancel(APP_TITLE, msg, parent=self.w.winfo_toplevel()):  # 0: nothing to ask
            self.running = False
            self.done(None, "")
            return
        threading.Thread(target=self._run_safe, args=(config.load(), password), name="clai-reopen-backup",
                         daemon=True).start()

    def _run_safe(self, cfg, password):
        from clai_reopen.backup import engine

        try:
            self._run(cfg, password)
        except engine.NeedPassword as exc:
            self.q.put(("password", (str(exc), password)))
        except Exception as exc:
            log.warning("backup failed", exc_info=True)
            self.q.put(("done", (None, str(exc))))

    def _password(self, message: str, tried: str | None):
        from clai_reopen.backup import engine

        s = engine.Settings.of(config.load())
        got = ask_password(self.w.winfo_toplevel(), self.t, _("Backup password"),
                           _("Wrong password. Try again:") if tried else
                           _("The backups are protected with a password. Enter it to back up:"),
                           new=False, remember=s.remember)
        if got is None:
            self.running = False
            self.done(None, "")
            return
        pw, remember = got
        if remember != s.remember:
            cfg = config.load()
            cfg.setdefault("backup", {})["remember"] = remember
            config.save(cfg)
        self.progress(_("Backing up…"))
        threading.Thread(target=self._run_safe, args=(config.load(), pw), name="clai-reopen-backup",
                         daemon=True).start()


class BackupPanel:
    """Settings > Backup: where, how often, what, and the password."""

    def __init__(self, dlg, page: tk.Frame, demo: bool):
        from clai_reopen.backup import crypto, engine

        self.dlg, self.demo = dlg, demo
        self.denied: list = []
        t = self.t = dlg.t
        c, px, f = t.c, t.px, t.fonts
        cfg = config.load()
        self.s = s = engine.Settings.of(cfg)
        self.folder = str(s.folder or "")
        self.password: tuple[str, bool] | None = None  # a new password, set on Save

        tk.Label(page, text=_("Back up sessions to a folder"), font=f["body_bold"], fg=c["text"],
                 bg=c["window"]).pack(anchor="w", pady=(px(6), 0))
        tk.Label(page, text=_("Every session's files go into a zip there; sign-in files never do. In a Google "
                              "Drive, iCloud Drive, OneDrive or Dropbox folder, its app brings them to your other "
                              "computers, where clai-reopen can restore them."),
                 font=f["small"], fg=c["muted"], bg=c["window"], justify="left", wraplength=px(500)).pack(
            anchor="w", pady=(px(2), px(8)))
        row = tk.Frame(page, bg=c["window"])
        row.pack(anchor="w", fill="x")
        self.v_folder = tk.StringVar(value=self.folder or _("No folder chosen"))
        self.folder_label = tk.Label(row, textvariable=self.v_folder, font=f["body"], anchor="w", justify="left",
                                     fg=c["text"] if self.folder else c["muted"], bg=c["input_bg"],
                                     highlightthickness=1, highlightbackground=c["input_border"], padx=px(8),
                                     pady=px(5), width=44)
        self.folder_label.pack(side="left", fill="x")
        RoundButton(row, t, _("Choose…"), self._choose, height=34, font=f["button2"]).pack(side="left",
                                                                                          padx=(px(8), 0))
        self.clouds = tk.Frame(page, bg=c["window"])
        self.clouds.pack(anchor="w", fill="x", pady=(px(6), 0))
        self._found: list = []  # filled by the worker; shown by the Tk thread (Tk isn't called from a worker)
        threading.Thread(target=self._detect_clouds, daemon=True, name="clai-reopen-clouds").start()
        self._clouds_job: str | None = self.clouds.after(50, self._poll_clouds, 0)
        self.clouds.bind("<Destroy>", self._stop_clouds_poll)

        self.c_auto = CheckRow(page, t, _("Back up automatically"), s.auto,
                               _("Copies only the sessions that changed. Runs while clai-reopen keeps watching "
                                 "in the background (General). You start the first backup yourself."))
        self.c_auto.pack(anchor="w", fill="x", pady=(px(14), 0))
        self.interval_values = [h for h, _l in INTERVALS]
        self.seg = Segmented(page, t, [_(lbl) for _h, lbl in INTERVALS], lambda i: None)
        self.seg.set(index=self.interval_values.index(s.every_hours) if s.every_hours in self.interval_values else 2)
        self.seg.pack(anchor="w", padx=(px(32), 0), pady=(px(6), 0))

        tk.Label(page, text=_("Include"), font=f["body"], fg=c["text"], bg=c["window"]).pack(anchor="w",
                                                                                             pady=(px(14), px(4)))
        inc = tk.Frame(page, bg=c["window"])
        inc.pack(anchor="w", fill="x")
        self.c_tools = {}
        for tl in tools_mod.TOOLS:
            cr = CheckRow(inc, t, tl.label, tl.name in s.tools)
            cr.pack(side="left", padx=(0, px(18)))
            self.c_tools[tl.name] = cr
        self.c_wsl = None
        if sys.platform == "win32":
            self.c_wsl = CheckRow(page, t, _("Sessions inside WSL"), s.wsl,
                                  _("Only distros that are running: a backup never starts one."))
            self.c_wsl.pack(anchor="w", fill="x", pady=(px(8), 0))
        self.c_scripted = CheckRow(page, t, _("Sessions started by scripts and tools"), s.scripted,
                                   _("For example claude -p and codex exec. Left out unless this is on."))
        self.c_scripted.pack(anchor="w", fill="x", pady=(px(8), 0))

        keep = tk.Frame(page, bg=c["window"])
        keep.pack(anchor="w", fill="x", pady=(px(14), 0))
        # i18n: followed by a number box (0-20); besides the newest copy
        tk.Label(keep, text=_("Older copies to keep of each session:"), font=f["body"], fg=c["text"],
                 bg=c["window"]).pack(side="left")
        self.v_keep = tk.StringVar(value=str(s.keep_older))
        tk.Spinbox(keep, from_=0, to=20, width=3, textvariable=self.v_keep, font=f["body"], relief="flat",
                   bg=c["input_bg"], fg=c["text"], buttonbackground=c["btn_bg"], insertbackground=c["text"],
                   highlightthickness=1, highlightbackground=c["input_border"], highlightcolor=c["accent"]).pack(
            side="left", padx=px(8))

        self.crypto_ok = crypto.available()
        hint = (_("AES-256. The list of sessions is protected too.") if self.crypto_ok else
                _("Needs the encryption add-on: pipx inject clai-reopen cryptography"))
        self.c_encrypt = CheckRow(page, t, _("Protect backups with a password"), s.encrypt and self.crypto_ok, hint,
                                  on_change=self._encrypt_changed)
        self.c_encrypt.pack(anchor="w", fill="x", pady=(px(14), 0))
        if not self.crypto_ok:
            self.c_encrypt.set_enabled(False)
        self.change_pw = RoundButton(page, t, _("Change the password…"), self._change_password, kind="link",
                                     font=f["small_bold"], height=24)
        if s.encrypt and self.crypto_ok:
            self.change_pw.pack(anchor="w", padx=(px(32), 0))

        status = tk.Frame(page, bg=c["window"])
        status.pack(anchor="w", fill="x", pady=(px(18), 0))
        self.status = tk.Label(status, text=last_backup_text(engine.last_result()), font=f["small"], fg=c["muted"],
                               bg=c["window"], justify="left", wraplength=px(330), anchor="w")
        self.status.pack(side="left", anchor="w")
        self.open_btn = RoundButton(status, t, _("Open folder"), self._open_folder, kind="link", font=f["small_bold"],
                                    height=28)
        self.open_btn.pack(side="right")
        self.now_btn = RoundButton(status, t, _("Back up now"), self._back_up_now, height=34, font=f["button2"])
        self.now_btn.pack(side="right", padx=(0, px(10)))
        self.runner = BackupRunner(page, t, self._progress, self._done)
        if demo:
            self.now_btn.configure_button(enabled=False)
        if not self.folder:
            self.open_btn.configure_button(enabled=False)

    # -- folder ---------------------------------------------------------------------------------
    def _detect_clouds(self):
        from clai_reopen.backup import cloud

        if self.demo:  # screenshots: made-up folders, never this PC's
            found = [cloud.CloudFolder("gdrive", "Google Drive", Path("G:/My Drive")),
                     cloud.CloudFolder("onedrive", "OneDrive", Path("C:/Users/you/OneDrive")),
                     cloud.CloudFolder("icloud", "iCloud Drive", Path("C:/Users/you/iCloudDrive"))]
        else:
            found = cloud.detect()
        self._found.append(found)

    def _poll_clouds(self, tries: int):
        self._clouds_job = None
        if not self.clouds.winfo_exists():
            return
        if self._found:
            self._show_clouds(self._found[0])
        elif tries < 100:  # a drive that doesn't answer: give up after 10 s
            self._clouds_job = self.clouds.after(100, self._poll_clouds, tries + 1)

    def _stop_clouds_poll(self, e=None):
        if e is not None and e.widget is not self.clouds:
            return
        if self._clouds_job is not None:
            try:
                self.clouds.after_cancel(self._clouds_job)
            except tk.TclError:
                pass
            self._clouds_job = None

    def _show_clouds(self, found):
        if not self.clouds.winfo_exists() or not found:
            return
        t, c, px, f = self.t, self.t.c, self.t.px, self.t.fonts
        tk.Label(self.clouds, text=_("Synced folders here:"), font=f["small"], fg=c["muted"], bg=c["window"]).pack(
            side="left", padx=(0, px(6)))
        for cf in found:
            RoundButton(self.clouds, t, cf.label, lambda p=cf.path: self._set_folder(str(p)), kind="chip", height=26,
                        font=f["chip"], tooltip=str(cf.path)).pack(side="left", padx=(0, px(6)))

    def _choose(self):
        start = self.folder if self.folder and Path(self.folder).is_dir() else str(Path.home())
        got = filedialog.askdirectory(parent=self.dlg, initialdir=start, mustexist=True,
                                      title=_("Choose the backup folder"))
        if got:
            self._set_folder(str(Path(got)))

    def _set_folder(self, folder: str):
        self.folder = folder
        self.v_folder.set(folder)
        self.folder_label.configure(fg=self.t.c["text"])
        self.open_btn.configure_button(enabled=True)

    def _open_folder(self):
        from clai_reopen.backup import layout

        if not self.folder:
            return
        root = layout.root(Path(self.folder))
        open_in_file_manager(root if root.is_dir() else Path(self.folder))

    # -- password -------------------------------------------------------------------------------
    def _encrypt_changed(self, on: bool):
        if not on:
            self.password = None
            self.change_pw.pack_forget()
            return
        if self.s.encrypt and self.password is None:  # was on already: keeps its password
            self.change_pw.pack(anchor="w", padx=(self.t.px(32), 0), after=self.c_encrypt)
            return
        got = ask_password(self.dlg, self.t, _("Backup password"),
                           _("Choose a password for the backups. The next backup saves every session again, "
                             "protected with it."), new=True)
        if got is None:
            self.c_encrypt.value = False
            self.c_encrypt.draw()
            return
        self.password = got
        self.change_pw.pack(anchor="w", padx=(self.t.px(32), 0), after=self.c_encrypt)

    def _change_password(self):
        got = ask_password(self.dlg, self.t, _("Backup password"),
                           _("Choose a new password. The next backup saves every session again with it, and "
                             "removes the copies made with the old one."), new=True)
        if got is not None:
            self.password = got

    # -- back up now ----------------------------------------------------------------------------
    def _back_up_now(self):
        if self.demo or self.runner.running:
            return
        problems = self._apply()
        if problems:
            messagebox.showerror(APP_TITLE, "\n\n".join(problems), parent=self.dlg)
            return
        self.now_btn.configure_button(enabled=False)
        self.runner.start()

    def _progress(self, text: str):
        if self.status.winfo_exists():
            self.status.configure(text=text, fg=self.t.c["muted"])

    def _done(self, res, error: str):
        from clai_reopen.backup import engine

        if not self.status.winfo_exists():
            return
        self.now_btn.configure_button(enabled=True)
        if error:
            self.status.configure(text=_("Backup failed: {error}").format(error=error), fg=self.t.c["error"])
        else:
            self.status.configure(text=last_backup_text(engine.last_result()), fg=self.t.c["muted"])

    # -- saving ---------------------------------------------------------------------------------
    def _values(self) -> dict:
        try:
            keep = max(0, min(20, int(self.v_keep.get())))
        except ValueError:
            keep = self.s.keep_older
        return {"folder": self.folder, "auto": self.c_auto.value,
                "every_hours": self.interval_values[self.seg.selected],
                "tools": [n for n, cr in self.c_tools.items() if cr.value] or ["claude"],
                "wsl": self.c_wsl.value if self.c_wsl is not None else self.s.wsl,
                "scripted": self.c_scripted.value, "keep_older": keep, "encrypt": self.c_encrypt.value}

    @property
    def auto(self) -> bool:
        """Automatic backups are switched on here (saved or not)."""
        return bool(self._values()["auto"])

    def check(self) -> list[str]:
        """What stops these settings from being saved."""
        v = self._values()
        if (v["auto"] or v["encrypt"]) and not v["folder"]:
            return [_("Choose a backup folder first.")]
        if v["folder"] and not Path(v["folder"]).is_dir():
            return [_("The backup folder can't be reached: {folder}").format(folder=v["folder"])]
        return []

    def _apply(self) -> list[str]:
        """Write the backup settings (and a new password); the problems, if any."""
        from clai_reopen.backup import engine

        blocking = self.check()
        if blocking:
            return blocking
        v = self._values()
        problems = []
        folder = Path(v["folder"]) if v["folder"] else None
        if self.password is not None and v["encrypt"] and folder is not None:
            pw, remember = self.password
            # a new password, or the first one; changing one needs the current one unless it is remembered
            err = self._with_current(lambda cur: engine.set_password(folder, pw, remember, cur),
                                     _("Enter the current password to change it:"))
            if err is None:
                v["remember"] = remember
                self.password = None
                self.s.encrypt = True
            else:
                problems.append(err or _("The password wasn't changed."))
                v["encrypt"] = self.s.encrypt
        elif not v["encrypt"] and self.s.encrypt and folder is not None:
            # turned off: the next backup rewrites everything without it, which needs the current key once
            err = self._with_current(lambda cur: engine.remove_password(folder, cur),
                                     _("Enter the current password to turn the protection off:"))
            if err is None:
                self.s.encrypt = False
            else:
                problems.append(err or _("The password protection stays on."))
                v["encrypt"] = True
        cfg = config.load()
        cfg.setdefault("backup", {}).update(v)
        config.save(cfg)
        return problems

    def _with_current(self, change, message: str) -> str | None:
        """Run change(current password or None), asking for the current password while it is needed. None when
        done; "" when the user gave up; else what went wrong."""
        from clai_reopen.backup import crypto, engine

        current = None
        while True:
            try:
                change(current)
                return None
            except (engine.NeedPassword, crypto.WrongPassword) as exc:
                wrong = isinstance(exc, crypto.WrongPassword)
                got = ask_password(self.dlg, self.t, _("Backup password"),
                                   _("Wrong password. Try again:") if wrong else message, new=False,
                                   show_remember=False)
                if got is None:
                    return ""
                current = got[0]
            except Exception as exc:
                log.warning("changing the backup password failed", exc_info=True)
                return _("The password wasn't set: {error}").format(error=exc)

    def save(self) -> list[str]:
        if self.demo:
            return []
        return self._apply()


def backups_folder() -> Path | None:
    from clai_reopen.backup import engine

    return engine.Settings.of(config.load()).folder


__all__ = ["BackupPanel", "BackupRunner", "ask_password", "fmt_size", "last_backup_text", "open_in_file_manager",
           "backups_folder"]
