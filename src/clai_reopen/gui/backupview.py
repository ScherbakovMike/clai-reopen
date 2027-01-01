"""The window's third view, Backups: the sessions in the backup folder, from this PC and the user's other
computers, grouped by computer and environment, with Restore as the main action (App mixes this in)."""

from __future__ import annotations

import logging
import threading
import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from tkinter import messagebox

from clai_reopen import config
from clai_reopen import tools as tools_mod
from clai_reopen.gui.backupui import BackupRunner, ask_password, fmt_size, open_in_file_manager
from clai_reopen.gui.sessionlist import Group, Row
from clai_reopen.i18n import N_, _, ngettext, pgettext
from clai_reopen.model import Candidate, Env, now_ms

log = logging.getLogger(__name__)

APP_TITLE = "clai-reopen"
BACKUPS = 2  # the view's index

# a backed-up session compared with this PC
B_ONLY, B_HERE, B_NEWER = "b_only", "b_here", "b_newer"
STATUS_BACKUP = [("only", N_("Only in backup")), ("here", N_("Also on this PC")), ("newer", N_("Newer in backup"))]
_STATUS_KEY = {B_ONLY: "only", B_HERE: "here", B_NEWER: "newer"}


# a session on this PC compared with its newest backup (the icon next to its status in the other views)
BK_CURRENT, BK_STALE, BK_NONE = "current", "stale", "none"


def backed_ms(e: dict) -> int:
    """A catalog entry's session time when it was backed up, as a scan measures it (Candidate.last_active_ms)."""
    if e.get("source_ms"):
        return int(e["source_ms"])
    main = ((e.get("versions") or [{}])[0].get("main") or {})
    if e.get("tool") != "agy" and main.get("mtime_ms"):  # backups made before source_ms was written
        return int(main["mtime_ms"])
    return int(e.get("last_active_ms") or 0)


def backup_status_key(c: Candidate) -> str:
    return _STATUS_KEY.get(c.state, "only")


def backup_pill(c: Candidate) -> tuple[str, str, str]:
    if c.state == B_HERE:
        return "ended", _("Also on this PC"), pgettext("backup state", "Here")
    if c.state == B_NEWER:
        return "working", _("Newer in backup"), pgettext("backup state", "Newer")
    return "open", _("Only in backup"), pgettext("backup state", "Backup")


def load(passwords: dict[str, str]) -> tuple[list, dict, str]:
    """(machines, {(tool, session id): local file time} on this PC, error) for the view, on a worker thread."""
    from clai_reopen.backup import engine

    cfg = config.load()
    folder = engine.Settings.of(cfg).folder
    if folder is None:
        return [], {}, ""
    try:
        engine.check_folder(folder)
        machines = engine.list_backups(folder, passwords)
    except Exception as exc:
        return [], {}, str(exc)
    local: dict[tuple[str, str], int] = {}
    now = now_ms()
    for src in engine.local_sources(cfg, include_wsl=True):  # running distros only
        for tl in tools_mod.TOOLS:
            only = getattr(src, "tools", None)
            if only is not None and tl.name not in only:
                continue
            try:
                if not tl.present(src.env):
                    continue
                for sid, tf in tl.collect(src, now).transcripts.items():
                    key = (tl.name, sid.lower())
                    local[key] = max(local.get(key, 0), tf.mtime_ms)
            except Exception:
                log.debug("listing %s in %s for the backups view failed", tl.name, src.env.env_id, exc_info=True)
    return machines, local, ""


class BackupsView:
    """Mixed into App. Uses its root, theme, list, queue, status line and footer buttons."""

    def _init_backups(self):
        self.backups: list | None = None  # None: not read yet
        self.backups_local: dict[tuple[str, str], int] = {}
        self.backups_error = ""
        self.backups_loading = False
        self.backup_passwords: dict[str, str] = {}
        self.backup_entries: dict[tuple[str, str], dict] = {}
        self._backup_cands: list[Candidate] = []
        self._restoring = False
        self._open_after_scan: set[tuple[str, str]] = set()
        self.backup_runner: BackupRunner | None = None
        # (tool, session id) -> [(env id, session time backed up, backup time)]; None: nothing to tell (no
        # folder, it can't be read, or this PC's list is locked by a password not entered yet)
        self.backup_marks: dict[tuple[str, str], list[tuple[str, int, int]]] | None = None
        self.backup_settings = None
        self._failure_told = False  # one notice per run of failed automatic backups
        self._watch_job = None

    # -- automatic backups that fail ------------------------------------------------------------
    def watch_backups(self, every_ms: int = 5 * 60_000):
        """Tell once when automatic backups start failing (the folder is gone, the password isn't
        remembered): a notification from the tray icon, or the footer when the window shows."""
        from clai_reopen.backup import engine

        if self.closed or self.demo:  # type: ignore[attr-defined]
            return
        try:
            last = engine.last_result()
        except Exception:
            last = {}
        error = str(last.get("error") or "")
        if not error:
            self._failure_told = False
        elif not self._failure_told and engine.Settings.of(config.load()).auto:
            self._failure_told = True
            title = _("Automatic backup failed")
            if self.tray is not None and (self.hidden_to_tray or not self.root.winfo_viewable()):  # type: ignore
                self.tray.notify(title, error)  # type: ignore[attr-defined]
            else:
                self.flash(f"{title}: {error}", error=True)  # type: ignore[attr-defined]
        # automatic backups run in the background agent too: the icons catch up while the window shows
        if self.backup_marks is not None and self.root.winfo_viewable():  # type: ignore[attr-defined]
            self.load_backups()
        self._watch_job = self.root.after(every_ms, self.watch_backups)  # type: ignore[attr-defined]

    # -- reading the folder ---------------------------------------------------------------------
    def load_backups(self):
        if self.backups_loading or self.closed:  # type: ignore[attr-defined]
            return
        self.backups_loading = True
        if self.view == BACKUPS:  # type: ignore[attr-defined]
            self.sub.configure(text=_("Reading the backups…"))  # type: ignore[attr-defined]
        passwords = dict(self.backup_passwords)

        def work():
            try:
                self.q.put(("backups", load(passwords)))  # type: ignore[attr-defined]
            except Exception as exc:
                log.exception("reading the backups failed")
                self.q.put(("backups", ([], {}, str(exc))))  # type: ignore[attr-defined]

        if self.demo:  # type: ignore[attr-defined]
            from clai_reopen.gui.demo import demo_backups

            self.q.put(("backups", demo_backups()))  # type: ignore[attr-defined]
            return
        threading.Thread(target=work, name="clai-reopen-backups-view", daemon=True).start()

    def _on_backups_loaded(self, payload):
        machines, local, error = payload
        self.backups_loading = False
        self.backups, self.backups_local, self.backups_error = machines, local, error
        self._backup_cands = []
        self.backup_entries = {}
        for m in machines:
            for e in m.entries:
                sid = str(e.get("session_id") or "")
                env_id = f"backup:{m.machine_id}:{e.get('env_id', '')}"
                env = Env(env_id=env_id, kind=str(e.get("env_kind") or "linux"),
                          label=f"{m.name} · {e.get('env_label', '')}", claude_dir=Path(), home=Path())
                here = local.get((str(e.get("tool")), sid.lower()))
                main = ((e.get("versions") or [{}])[0].get("main") or {})
                if here is None:
                    state = B_ONLY
                elif here + 2000 < int(main.get("mtime_ms") or 0):
                    state = B_NEWER
                else:
                    state = B_HERE
                c = Candidate(env=env, session_id=sid, state=state, cwd=str(e.get("cwd") or ""),
                              title=str(e.get("title") or ""), git_branch=str(e.get("git_branch") or ""),
                              last_prompt=str(e.get("last_prompt") or ""),
                              last_active_ms=int(e.get("last_active_ms") or 0), tool=str(e.get("tool") or "claude"))
                self._backup_cands.append(c)
                self.backup_entries[c.key] = e
        self.backup_marks = self._marks(machines, error)
        self._show_locked_bar()
        self.render(keep_scroll=True)  # type: ignore[attr-defined]  # the other views: the count on the switch

    def _marks(self, machines: list, error: str):
        from clai_reopen.backup import engine

        self.backup_settings = engine.Settings.of(config.load())
        if error or (self.backup_settings.folder is None and not self.demo):  # type: ignore[attr-defined]
            return None
        if any(m.locked and m.this_pc for m in machines):
            return None
        marks: dict[tuple[str, str], list[tuple[str, int, int]]] = {}
        for m in machines:
            for e in m.entries:
                vs = e.get("versions") or []
                if vs:
                    key = (str(e.get("tool") or ""), str(e.get("session_id") or "").lower())
                    marks.setdefault(key, []).append((str(e.get("env_id") or ""), backed_ms(e),
                                                      int(vs[0].get("at_ms") or 0)))
        return marks

    def backup_mark(self, c: Candidate) -> tuple[str, int, str] | None:
        """(BK_*, when the newest backup was made, why there is none) for a session on this PC; None: nothing to
        show. Its own environment's backup counts first (the same id can be in two, after a restore)."""
        marks = self.backup_marks
        if marks is None:
            return None
        got = marks.get((c.tool, c.session_id.lower()))
        if not got:
            s, why = self.backup_settings, ""
            if s is not None and c.tool not in s.tools:
                why = _("{tool} sessions aren't included in the backups (Settings > Backup)").format(
                    tool=tools_mod.get(c.tool).label)
            elif s is not None and c.env.kind == "wsl" and not s.wsl:
                why = _("Sessions inside WSL aren't included in the backups (Settings > Backup)")
            return BK_NONE, 0, why
        _env, source, at = next((g for g in got if g[0] == c.env.env_id), None) or max(got, key=lambda g: g[2])
        # 2 s: file times on some file systems (and through WSL) are rounded
        return (BK_STALE if c.last_active_ms > source + 2000 else BK_CURRENT), at, ""

    def _show_locked_bar(self):
        bar = getattr(self, "backup_bar", None)
        if bar is not None and bar.winfo_exists():
            bar.destroy()
        self.backup_bar = None
        locked = [m for m in (self.backups or []) if m.locked]
        if not locked or self.view != BACKUPS:  # type: ignore[attr-defined]
            return
        t, c, px, f = self.t, self.t.c, self.t.px, self.t.fonts  # type: ignore[attr-defined]
        bg = c["row_focus"]
        b = self.backup_bar = tk.Frame(self.root, bg=bg, highlightthickness=1,  # type: ignore[attr-defined]
                                       highlightbackground=c["border"])
        b.pack(fill="x", padx=px(28), pady=(px(4), px(4)), after=self.header)  # type: ignore[attr-defined]
        b.columnconfigure(0, weight=1)
        names = ", ".join(m.name for m in locked)
        tk.Label(b, text=ngettext("Backups from {names} are protected with a password.",
                                  "Backups from {names} are protected with a password.", len(locked)).format(
            names=names), font=f["body_bold"], fg=c["text"], bg=bg, anchor="w", justify="left").grid(
            row=0, column=0, sticky="w", padx=(px(14), px(10)), pady=px(10))
        from clai_reopen.gui.widgets import RoundButton

        RoundButton(b, t, _("Enter the password…"), lambda: self._unlock(locked), kind="primary", bg=bg,
                    height=32).grid(row=0, column=1, sticky="e", padx=(0, px(12)))

    def _unlock(self, locked: list):
        got = ask_password(self.root, self.t, _("Backup password"),  # type: ignore[attr-defined]
                           _("The password of the backups from {names}:").format(
                               names=", ".join(m.name for m in locked)), new=False, show_remember=False)
        if got is None:
            return
        for m in locked:
            self.backup_passwords[m.machine_id] = got[0]
        self.load_backups()

    # -- rows -----------------------------------------------------------------------------------
    def _items_backups(self) -> tuple[list, int, int]:
        from clai_reopen.gui.app import when_ago

        cands = self._backup_cands
        total = len(cands)
        shown = [c for c in cands if self._visible(c)]  # type: ignore[attr-defined]
        groups: dict[str, list[Candidate]] = {}
        for c in shown:
            groups.setdefault(c.env.env_id, []).append(c)
        mine = {m.machine_id for m in (self.backups or []) if m.this_pc}
        items: list = []
        order = sorted(groups, key=lambda g: (g.split(":")[1] not in mine, g))
        now = now_ms()
        for g in order:
            cs = sorted(groups[g], key=lambda c: -c.last_active_ms)
            label = cs[0].env.label
            if g.split(":")[1] in mine:
                label = _("This PC") + " · " + label.split(" · ", 1)[-1]
            items.append(Group(g, label, ngettext("{n} session", "{n} sessions", len(cs)).format(n=len(cs)),
                               icon="monitor"))
            for c in cs:
                e = self.backup_entries.get(c.key) or {}
                v = (e.get("versions") or [{}])[0]
                kind, long_label, short_label = backup_pill(c)
                n_ver = len(e.get("versions") or [])
                why = "  ·  ".join([
                    _("backed up {when}").format(when=when_ago(int(v.get("at_ms") or 0), now)),
                    fmt_size(int(v.get("size") or 0)),
                    ngettext("{n} version", "{n} versions", n_ver).format(n=n_ver)])
                tool = tools_mod.get(c.tool)
                items.append(Row(cand=c, pill_kind=kind, pill_text=long_label, pill_short=short_label,
                                 when=when_ago(c.last_active_ms, now), selectable=True, why=why,
                                 agent=tool.label, tile=self.t.agent_tile(c.tool)))  # type: ignore[attr-defined]
        return items, len(shown), total

    def _backups_empty(self) -> tuple[str, str, str, Callable[[], object]] | None:
        """(title, text, button, command) of the empty view, or None to show the list."""
        from clai_reopen.backup import engine

        folder = engine.Settings.of(config.load()).folder if not self.demo else Path("demo")  # type: ignore
        if folder is None:
            return (_("Keep a copy of every session"),
                    _("Choose a folder, for example in Google Drive or iCloud Drive, and clai-reopen saves your "
                      "sessions there. Restore them here or on another computer."),
                    _("Choose a folder…"), lambda: self.open_settings(page="backup"))  # type: ignore
        if self.backups_error:
            return (_("The backup folder can't be reached"), self.backups_error, _("Settings…"),
                    lambda: self.open_settings(page="backup"))  # type: ignore[attr-defined]
        if self.backups is not None and not self._backup_cands and not any(m.locked for m in self.backups):
            return (_("No backups yet"),
                    _("Back up your sessions to {folder} and they show up here, along with the ones from your "
                      "other computers.").format(folder=folder), _("Back up now"), self.back_up_now)
        return None

    def _backups_header(self) -> str:
        from clai_reopen.backup import engine

        if self.backups is None:
            return _("Reading the backups…")
        n = len(self._backup_cands)
        machines = len({c.env.env_id.split(":")[1] for c in self._backup_cands})
        text = ngettext("{n} session backed up", "{n} sessions backed up", n).format(n=n)
        if machines > 1:
            text += " · " + ngettext("from {n} computer", "from {n} computers", machines).format(n=machines)
        last = engine.last_result() if not self.demo else {"finished_ms": now_ms() - 3600_000}  # type: ignore
        if last.get("finished_ms"):
            from clai_reopen.util import fmt_time

            text += " · " + _("last backup {when}").format(when=fmt_time(int(last["finished_ms"]), now_ms()))
        if last.get("error"):
            text += " · " + _("the last automatic backup failed")
        return text

    # -- back up now ----------------------------------------------------------------------------
    def back_up_now(self):
        if self.demo:  # type: ignore[attr-defined]
            self.flash(_("Demo mode: nothing is backed up."))  # type: ignore[attr-defined]
            return
        if self.backup_runner is None:
            self.backup_runner = BackupRunner(self.root, self.t, self._backup_progress,  # type: ignore
                                              self._backup_done)
        if self.backup_runner.running:
            return
        self.backup_runner.start()
        self._update_footer()  # type: ignore[attr-defined]

    def back_up_selected(self, cands: list[Candidate] | None = None):
        """Back up: just these sessions, now (any CLI or environment, a scripted session too)."""
        from clai_reopen.backup import engine

        cands = self.list.selected() if cands is None else cands  # type: ignore[attr-defined]
        if not cands or self.busy or self.view == BACKUPS:  # type: ignore[attr-defined]
            return
        if self.demo:  # type: ignore[attr-defined]
            self.flash(_("Demo mode: nothing is backed up."))  # type: ignore[attr-defined]
            return
        if engine.Settings.of(config.load()).folder is None:
            self.flash(_("Choose a backup folder first (Settings > Backup)."), error=True)  # type: ignore
            self.open_settings(page="backup")  # type: ignore[attr-defined]
            return
        if self.backup_runner is None:
            self.backup_runner = BackupRunner(self.root, self.t, self._backup_progress,  # type: ignore
                                              self._backup_done)
        if self.backup_runner.running:
            return
        self.backup_runner.start(only={engine.entry_key(c.env.env_id, c.tool, c.session_id) for c in cands})
        self._update_footer()  # type: ignore[attr-defined]

    def _backup_progress(self, text: str):
        # a big session's copy shows here for minutes: an earlier result line's timer mustn't blank it
        if self.status_job:  # type: ignore[attr-defined]
            self.root.after_cancel(self.status_job)  # type: ignore[attr-defined]
            self.status_job = None
        self._status_full = text
        self.status.configure(text=self._fit_status(text), fg=self.t.c["muted"])  # type: ignore[attr-defined]

    def _backup_done(self, res, error: str):
        self._update_footer()  # type: ignore[attr-defined]
        if error:
            self.flash(_("Backup failed: {error}").format(error=error), error=True)  # type: ignore[attr-defined]
        elif res is None:
            self.status.configure(text="")  # type: ignore[attr-defined]
        else:
            parts = [ngettext("Backed up {n} session", "Backed up {n} sessions", res.backed_up).format(
                n=res.backed_up)]
            if res.unchanged and not res.backed_up:
                # picked sessions that haven't changed since their last backup
                parts = [ngettext("{n} session was backed up already", "{n} sessions were backed up already",
                                  res.unchanged).format(n=res.unchanged)]
            if res.failed:
                parts.append(_("{n} failed").format(n=len(res.failed)))
            self.flash(" · ".join(parts), error=bool(res.failed))  # type: ignore[attr-defined]
        self.load_backups()

    # -- restoring ------------------------------------------------------------------------------
    def restore_selected(self, as_copy: bool = False):
        self._restore(self.list.selected(), as_copy)  # type: ignore[attr-defined]

    def _restore(self, cands: list[Candidate], as_copy: bool = False):
        if not cands or self._restoring or self.busy:  # type: ignore[attr-defined]
            return
        entries = [self.backup_entries[c.key] for c in cands if c.key in self.backup_entries]
        if self.demo:  # type: ignore[attr-defined]
            self.flash(ngettext("Demo mode: {n} session would be restored",  # type: ignore[attr-defined]
                                "Demo mode: {n} sessions would be restored", len(entries)).format(n=len(entries)))
            return
        self._restoring = True
        self._set_busy(True, ngettext("Restoring {n} session…", "Restoring {n} sessions…",  # type: ignore
                                      len(entries)).format(n=len(entries)))
        threading.Thread(target=self._plan_thread, args=(entries, as_copy), name="clai-reopen-restore",
                         daemon=True).start()

    def _plan_thread(self, entries: list[dict], as_copy: bool):
        from clai_reopen.backup import engine, restore

        try:
            cfg = config.load()
            wsl = any(e.get("env_kind") == "wsl" for e in entries)
            sources = engine.local_sources(cfg, include_wsl=True, boot_stopped=wsl)
            plan = restore.plan(entries, sources)
            self.q.put(("restore_plan", (plan, as_copy)))  # type: ignore[attr-defined]
        except Exception as exc:
            log.exception("planning a restore failed")
            self.q.put(("restored", ([], str(exc))))  # type: ignore[attr-defined]

    def _on_restore_plan(self, plan: list, as_copy: bool):
        from clai_reopen.backup import restore

        newer = [p for p in plan if p.state == restore.NEWER_HERE]
        force = False
        if newer and not as_copy:
            force = messagebox.askyesno(
                APP_TITLE, ngettext("{n} session has more in it on this PC than in the backup. Replace it with "
                                    "the backup? (This PC's copy is kept in a .clai-reopen-restore folder.)",
                                    "{n} sessions have more in them on this PC than in the backup. Replace them "
                                    "with the backup? (This PC's copies are kept in a .clai-reopen-restore folder.)",
                                    len(newer)).format(n=len(newer)), parent=self.root)  # type: ignore
        from clai_reopen.backup import engine

        folder = engine.Settings.of(config.load()).folder

        def work():
            try:
                if folder is None:
                    raise RuntimeError(_("No backup folder is set."))
                results = restore.apply(plan, folder, force=force, as_copy=as_copy,
                                        passwords=dict(self.backup_passwords))
                self.q.put(("restored", (results, "")))  # type: ignore[attr-defined]
            except Exception as exc:
                log.exception("restore failed")
                self.q.put(("restored", ([], str(exc))))  # type: ignore[attr-defined]

        threading.Thread(target=work, name="clai-reopen-restore", daemon=True).start()

    def _on_restored(self, results: list, error: str):
        self._restoring = False
        self._set_busy(False)  # type: ignore[attr-defined]
        if error:
            self.flash(_("Restoring failed."), error=True)  # type: ignore[attr-defined]
            messagebox.showerror(APP_TITLE, _("Could not restore the sessions:") + f"\n{error}",
                                 parent=self.root)  # type: ignore[attr-defined]
            return
        ok = [r for r in results if r.ok]
        bad = [r for r in results if not r.ok]
        parts = []
        if ok:
            parts.append(ngettext("Restored {n} session", "Restored {n} sessions", len(ok)).format(n=len(ok)))
        if bad:
            parts.append(_("{n} not restored").format(n=len(bad)))
        self.flash(" · ".join(parts) or _("Nothing was restored."), error=not ok)  # type: ignore[attr-defined]
        self.load_backups()
        # asked once this handler has returned: worker results (the list reloaded above, so it says Also on
        # this PC) only come through between handlers, and these questions wait for an answer
        self.root.after(1, self._after_restore_questions, ok, bad)  # type: ignore[attr-defined]

    def _after_restore_questions(self, ok: list, bad: list):
        if self.closed:  # type: ignore[attr-defined]
            return
        if bad:
            lines = [f"{r.planned.entry.get('title') or r.planned.session_id[:8]}: {_(r.message)}" for r in bad]
            messagebox.showwarning(APP_TITLE, _("Not restored:") + "\n\n" + "\n".join(lines[:15]),
                                   parent=self.root)  # type: ignore[attr-defined]
        if ok and messagebox.askyesno(APP_TITLE, ngettext("Open the restored session now?",
                                                          "Open the {n} restored sessions now?", len(ok)).format(
                n=len(ok)), parent=self.root):  # type: ignore[attr-defined]
            self._open_after_scan = {(r.planned.tool, r.session_id.lower()) for r in ok}
        self.refresh()  # type: ignore[attr-defined]  # after the answer: opening them waits for this rescan

    def _open_restored(self):
        """After the rescan that follows a restore: open what was asked for."""
        if not self._open_after_scan:
            return
        want, self._open_after_scan = self._open_after_scan, set()
        cands = [c for s in self.scans for c in s.sessions  # type: ignore[attr-defined]
                 if (c.tool, c.session_id.lower()) in want]
        if cands:
            self._open(cands)  # type: ignore[attr-defined]
        else:
            self.flash(_("The restored sessions are older than the All sessions list shows: open them with "  # type: ignore
                         "clai-reopen open <id>."))

    # -- menu -----------------------------------------------------------------------------------
    def _backup_context_menu(self, c: Candidate, e: tk.Event):
        from clai_reopen.backup import layout
        from clai_reopen.backup.sessions import adapter

        m = self._popup_menu()  # type: ignore[attr-defined]
        busy = self.busy or self._restoring  # type: ignore[attr-defined]
        m.add_command(label=_("Restore this session"), command=lambda: self._restore([c]),
                      state="disabled" if busy else "normal")
        can_copy = adapter(c.tool).can_copy
        m.add_command(label=_("Restore as a copy") if can_copy else
                      _("Restore as a copy ({tool} can't)").format(tool=tools_mod.get(c.tool).label),
                      command=lambda: self._restore([c], as_copy=True),
                      state="normal" if can_copy and not busy else "disabled")
        m.add_separator()
        m.add_command(label=_("Copy folder path"), command=lambda: self._copy(c.cwd, _("Folder path copied.")))  # type: ignore
        m.add_command(label=_("Copy session ID"),
                      command=lambda: self._copy(c.session_id, _("Session ID copied.")))  # type: ignore
        entry = self.backup_entries.get(c.key) or {}
        from clai_reopen.backup import engine

        folder = engine.Settings.of(config.load()).folder
        if folder is not None and entry.get("versions") and not self.demo:  # type: ignore[attr-defined]
            arch = layout.machine_dir(folder, str(entry.get("machine_id"))) / str(entry["versions"][0]["file"])
            m.add_command(label=_("Show in the backup folder"), command=lambda: open_in_file_manager(arch.parent))
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()
