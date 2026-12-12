"""Settings tabs for each CLI's own session settings: Claude Code, Codex and Antigravity (the values are
read and written by clai_reopen.toolsettings). One environment at a time; a menu picks it when there are
several. Changes are written when Settings is saved, except Antigravity's cleanup, which runs (after a
question) when its button is pressed."""

from __future__ import annotations

import threading
import tkinter as tk
from collections.abc import Sequence
from tkinter import messagebox

from clai_reopen import hook, retention, tools
from clai_reopen import toolsettings as ts
from clai_reopen.gui.widgets import CheckRow, ChoiceButton, RoundButton
from clai_reopen.i18n import _, ngettext
from clai_reopen.model import Env, EnvScan

KEEP_DAYS = (30, 90, 365, 1825, retention.KEEP_DAYS)
CLAUDE_WINDOWS = (200_000, 300_000, 400_000, 500_000, 700_000, 1_000_000)
CODEX_LIMITS = (100_000, 150_000, 200_000, 250_000)
CODEX_PERCENTS = (50, 60, 70, 80, 90)
AGY_DAYS = (30, 90, 180, 365)


def tokens(n: int) -> str:
    """ "200K tokens", "1M tokens"."""
    if n % 1_000_000 == 0:
        amount = f"{n // 1_000_000}M"
    elif n % 1000 == 0:
        amount = f"{n // 1000}K"
    else:
        amount = f"{n:,}"
    # i18n: {count} is like "200K" or "1M" (K = thousand, M = million)
    return _("{count} tokens").format(count=amount)


def _with(choices: Sequence[tuple[object, str]], value: object, label) -> list[tuple[object, str]]:
    """The choices, plus the current value when it isn't one of them (a value set by hand)."""
    if value is None or any(v == value for v, _lbl in choices):
        return list(choices)
    return sorted([*choices, (value, label(value))], key=lambda c: (c[0] is not None, c[0] or 0))


class Panel:
    """One tool's tab: which environment, then that environment's settings."""

    tool = ""

    def __init__(self, dlg, page: tk.Frame, scans: list[EnvScan], demo: bool):
        self.d, self.t, self.page, self.demo = dlg, dlg.t, page, demo
        self.scans = scans
        self.denied: list[tuple[Env, hook.WriteDenied]] = []  # the last save's writes this user may not make
        self.envs = [s.env for s in scans] if demo else self.find_envs([s.env for s in scans])
        self.env: Env | None = self.envs[0] if self.envs else None
        c, px, f = self.t.c, self.t.px, self.t.fonts
        if self.envs:
            row = tk.Frame(page, bg=c["window"])
            row.pack(anchor="w", fill="x", pady=(px(6), px(2)))
            # i18n: before the environment's name (Windows, a WSL distro, ...)
            tk.Label(row, text=_("Environment"), font=f["body"], fg=c["text"], bg=c["window"]).pack(
                side="left", padx=(0, px(12)))
            self.picker: ChoiceButton | None = None
            if len(self.envs) > 1:
                self.picker = ChoiceButton(row, self.t, [(e.env_id, e.label) for e in self.envs],
                                           self.envs[0].env_id, self._switch)
                self.picker.pack(side="left")
            else:
                tk.Label(row, text=self.envs[0].label, font=f["body_bold"], fg=c["text"], bg=c["window"]).pack(
                    side="left")
            self.env_row = row
            self.error = tk.Label(page, text="", font=f["small"], fg=c["error"], bg=c["window"], justify="left",
                                  wraplength=px(500))

    def find_envs(self, envs: list[Env]) -> list[Env]:
        raise NotImplementedError

    def _switch(self, env_id):
        self.store()
        self.env = next(e for e in self.envs if e.env_id == env_id)
        if self.picker is not None and self.picker.value != env_id:
            self.picker.set_value(env_id)
        self.load()

    def show_error(self, text: str):
        """Why this environment's settings can't be changed, under its name (nothing when they can)."""
        self.error.configure(text=text)
        if text:
            self.error.pack(anchor="w", after=self.env_row, pady=(self.t.px(4), 0))
        else:
            self.error.pack_forget()

    def store(self):
        """Keep what the controls show for the current environment."""

    def load(self):
        """Show the current environment's values."""

    def save(self) -> list[str]:
        """Write the changes; the problems, one per environment."""
        return []

    # layout
    def heading(self, text: str, hint: str, top: int = 18) -> tk.Label:
        c, px, f = self.t.c, self.t.px, self.t.fonts
        tk.Label(self.page, text=text, font=f["body_bold"], fg=c["text"], bg=c["window"]).pack(
            anchor="w", pady=(px(top), 0))
        lbl = tk.Label(self.page, text=hint, font=f["small"], fg=c["muted"], bg=c["window"], justify="left",
                       wraplength=px(500))
        lbl.pack(anchor="w", pady=(px(2), px(8)))
        return lbl

    def grid(self) -> tk.Frame:
        g = tk.Frame(self.page, bg=self.t.c["window"])
        g.pack(anchor="w", fill="x")
        return g

    def field(self, g: tk.Frame, row: int, label: str, control: tk.Widget, hint: str = "") -> tk.Label:
        """A labelled control in a grid (labels in one column); returns the note label after the control."""
        c, px, f = self.t.c, self.t.px, self.t.fonts
        tk.Label(g, text=label, font=f["body"], fg=c["text"], bg=c["window"]).grid(
            row=2 * row, column=0, sticky="w", padx=(0, px(14)), pady=(px(6), 0))
        cell = tk.Frame(g, bg=c["window"])
        cell.grid(row=2 * row, column=1, sticky="w", pady=(px(6), 0))
        control.pack(in_=cell, side="left")
        tk.Misc.tkraise(control, cell)  # created before the cell: keep it above (Canvas.lift raises items)
        note = tk.Label(cell, text="", font=f["small"], fg=c["muted"], bg=c["window"], justify="left",
                        wraplength=px(260))
        note.pack(side="left", padx=(px(10), 0))
        if hint:
            tk.Label(g, text=hint, font=f["small"], fg=c["muted"], bg=c["window"], justify="left",
                     wraplength=px(440)).grid(row=2 * row + 1, column=1, sticky="w", pady=(px(2), 0))
        return note

    def none_found(self, text: str):
        c, px, f = self.t.c, self.t.px, self.t.fonts
        tk.Label(self.page, text=text, font=f["small"], fg=c["muted"], bg=c["window"], justify="left",
                 wraplength=px(500)).pack(anchor="w", pady=(px(6), 0))


def _org() -> str:
    return _("set by your organization")


class ClaudePanel(Panel):
    tool = "claude"

    def find_envs(self, envs):
        return retention.envs_with_claude(envs)

    def __init__(self, dlg, page, scans, demo):
        super().__init__(dlg, page, scans, demo)
        t, c, px = self.t, self.t.c, self.t.px
        self.read: dict[str, ts.ClaudeSettings] = {}
        self.wanted: dict[str, dict] = {}
        if self.envs:
            self.heading(_("Keep sessions"), _("Claude Code deletes sessions older than this. Deleted sessions "
                                               "can't be reopened."), 12)
            g = self.grid()
            self.keep = ChoiceButton(g, t, [], ts.CLAUDE_DEFAULTS[ts.CLEANUP])
            self.keep_note = self.field(g, 0, _("Keep for"), self.keep)
        dlg.c_retention_ask = CheckRow(page, t, _("Ask when clai-reopen starts"),
                                       bool(dlg.cfg.get("retention_ask", True)),
                                       _("When clai-reopen starts, offer to keep sessions for 100 years if Claude "
                                         "Code would delete them sooner."))
        dlg.c_retention_ask.pack(anchor="w", fill="x", pady=(px(10), 0))
        if not self.envs:
            self.none_found(_("Environments with Claude Code appear here once the first scan has finished."))
            return
        self.heading(_("Compaction"), _("Compacting replaces the older part of a long conversation with a "
                                        "summary, so the session can go on."))
        self.auto = CheckRow(page, t, _("Compact automatically"), True,
                             _("When the conversation reaches the size below."), on_change=lambda v: self._deps())
        self.auto.pack(anchor="w", fill="x")
        g = self.grid()
        tk.Frame(g, bg=c["window"], width=px(32)).grid(row=0, column=0)  # indent under the checkbox
        g2 = tk.Frame(g, bg=c["window"])
        g2.grid(row=0, column=1, sticky="w")
        self.window = ChoiceButton(g2, t, [], None)
        self.window_note = self.field(g2, 0, _("Compact at"), self.window)
        self.idle = CheckRow(page, t, _("Compact when idle"), True,
                             _("After about an hour without a message, a conversation of 200K tokens or more is "
                               "compacted, so your next message doesn't send it all again. Claude Code sets the "
                               "hour, and it needs the 1-hour prompt cache."))
        self.idle.pack(anchor="w", fill="x", pady=(px(12), 0))
        g = self.grid()
        self.ttl = ChoiceButton(g, t, [(None, _("Automatic")), ("5m", _("5 minutes")), ("1h", _("1 hour"))], None)
        self.ttl_note = self.field(g, 0, _("Prompt cache"), self.ttl,
                                   _("Automatic is 1 hour with a Claude subscription and 5 minutes with an API "
                                     "key. With an API key, the 1-hour cache costs more to write."))

        self.heading(_("Tracking hook"),
                     _("Optional. A small hook in Claude's settings records when sessions start and end, so a "
                       "session you closed yourself is never offered. Detection works without it."))
        hr = tk.Frame(page, bg=c["window"])
        hr.pack(fill="x")
        self.hook_label = tk.Label(hr, text="", font=self.t.fonts["small"], bg=c["window"])
        self.hook_label.pack(side="left")
        self.hook_btn = RoundButton(hr, t, "", self._hook, height=30, font=self.t.fonts["small"], min_width=84)
        self.hook_btn.pack(side="left", padx=(px(12), 0))
        self.load()

    def settings(self, env: Env) -> ts.ClaudeSettings:
        if env.env_id not in self.read:
            self.read[env.env_id] = ts.claude_read(env)
        return self.read[env.env_id]

    def store(self):
        if self.env is None:
            return
        self.wanted[self.env.env_id] = {ts.CLEANUP: self.keep.value, ts.AUTO_COMPACT: self.auto.value,
                                        ts.COMPACT_WINDOW: self.window.value, ts.IDLE_COMPACT: self.idle.value,
                                        ts.CACHE_TTL: self.ttl.value}

    def load(self):
        env = self.env
        assert env is not None
        s = self.settings(env)
        w = self.wanted.get(env.env_id) or {k: s.get(k) for k in ts.CLAUDE_KEYS}
        days = w[ts.CLEANUP]
        keep = [(d, _("{duration} (default)").format(duration=retention.describe(d)) if d == retention.DEFAULT_DAYS
                 else retention.describe(d)) for d in KEEP_DAYS]
        self.keep.set_value(days, _with(keep, days, retention.describe))
        self.auto.set_value(bool(w[ts.AUTO_COMPACT]))
        win = w[ts.COMPACT_WINDOW]
        self.window.set_value(win, _with([(None, _("Automatic")), *[(n, tokens(n)) for n in CLAUDE_WINDOWS]],
                                         win, tokens))
        self.idle.set_value(bool(w[ts.IDLE_COMPACT]))
        self.ttl.set_value(w[ts.CACHE_TTL])
        locked = bool(s.error) or self.demo
        self.show_error(s.error)
        for key, ctl, note in ((ts.CLEANUP, self.keep, self.keep_note), (ts.COMPACT_WINDOW, self.window,
                                                                         self.window_note),
                               (ts.CACHE_TTL, self.ttl, self.ttl_note)):
            note.configure(text=_org() if key in s.managed else "")
            ctl.configure_button(enabled=not locked and key not in s.managed)
        if not self.window_note.cget("text") and s.model_windows:
            # /autocompact writes a window per model, and that one wins for the model
            self.window_note.configure(text=_("/autocompact set {value} for {model}, which applies to it.").format(
                value=", ".join(sorted({tokens(v) if isinstance(v, int) else str(v)
                                        for v in s.model_windows.values()})),
                model=", ".join(sorted(s.model_windows))))
        self._locked = locked
        self._deps()
        installed = (not self.demo) and hook.is_installed(hook.settings_path_for(env))
        self._show_hook(installed)

    def _deps(self):
        """Compact at and idle compaction need automatic compaction on."""
        s = self.settings(self.env) if self.env else None
        if s is None:
            return
        self.auto.set_enabled(not self._locked and ts.AUTO_COMPACT not in s.managed)
        on = self.auto.value
        self.window.configure_button(enabled=on and not self._locked and ts.COMPACT_WINDOW not in s.managed)
        self.idle.set_enabled(on and not self._locked and ts.IDLE_COMPACT not in s.managed)

    def _show_hook(self, installed: bool):
        c = self.t.c
        # i18n: the state of the tracking hook in one environment
        self.hook_label.configure(text=_("installed") if installed else _("not installed"),
                                  fg=c["success"] if installed else c["muted"])
        self.hook_btn.configure_button(text=_("Remove") if installed else _("Install"), enabled=not self.demo)

    def _hook(self):
        env = self.env
        if self.demo or env is None:
            return
        p = hook.settings_path_for(env)
        installed = hook.is_installed(p)
        try:
            msg = hook.uninstall(p) if installed else hook.install(p, windows=env.kind == "windows")
        except hook.WriteDenied as exc:
            from clai_reopen.gui.rightsui import offer_more_rights

            done, problems = offer_more_rights(self.d, [(env, exc)])
            if problems:
                messagebox.showerror("clai-reopen", "\n\n".join(problems), parent=self.d)
            if not done:
                return
            msg = (_("removed from {path}") if installed else _("installed in {path}")).format(path=p)
        except (hook.HookError, OSError) as exc:
            messagebox.showerror("clai-reopen", str(exc), parent=self.d)
            return
        self.read.pop(env.env_id, None)  # the file changed: read it again before saving into it
        self._show_hook(hook.is_installed(p))
        messagebox.showinfo("clai-reopen", msg + "\n\n" + _("It applies to sessions started from now on."),
                            parent=self.d)

    def save(self) -> list[str]:
        if not self.envs:
            return []
        self.store()
        problems = []
        self.denied = []
        for env in self.envs:
            wanted = self.wanted.get(env.env_id)
            if not wanted:
                continue
            s = self.settings(env)
            if s.error:
                continue
            changes = ts.claude_changes(s, wanted)
            if not changes:
                continue
            try:
                ts.claude_apply(env, changes)
            except hook.WriteDenied as exc:
                self.denied.append((env, exc))
            except (hook.HookError, OSError, ValueError) as exc:
                problems.append(f"{env.label}: {exc}")
        return problems


class CodexPanel(Panel):
    tool = "codex"

    def find_envs(self, envs):
        out = []
        for env in envs:
            try:
                if tools.get("codex").data_dir(env).is_dir():
                    out.append(env)
            except OSError:
                continue
        return out

    def __init__(self, dlg, page, scans, demo):
        super().__init__(dlg, page, scans, demo)
        t = self.t
        self.read: dict[str, ts.CodexSettings] = {}
        self.wanted: dict[str, dict] = {}
        if not self.envs:
            self.none_found(_("Environments with Codex appear here once the first scan has finished."))
            return
        self.heading(_("Keep sessions"), _("Codex keeps sessions until you delete them (codex delete) or archive "
                                           "them (codex archive), so there's nothing to set."), 12)
        self.heading(_("Compaction"), _("Codex compacts a conversation by its size only, never because the "
                                        "session is idle."))
        g = self.grid()
        self.limit = ChoiceButton(g, t, [], None)
        self.limit_note = self.field(g, 0, _("Compact at"), self.limit,
                                     _("Automatic is 90% of the model's context. Codex never waits longer than "
                                       "that."))
        self.after_reply = ChoiceButton(g, t, [], None)
        self.after_note = self.field(g, 1, _("Compact after a reply"), self.after_reply,
                                     _("When a reply leaves the context at least this full, Codex compacts it "
                                       "before your next message."))
        self.load()

    def settings(self, env: Env) -> ts.CodexSettings:
        if env.env_id not in self.read:
            self.read[env.env_id] = ts.codex_read(env)
        return self.read[env.env_id]

    def store(self):
        if self.env is not None:
            self.wanted[self.env.env_id] = {ts.CODEX_COMPACT_AT: self.limit.value,
                                            ts.CODEX_AFTER_REPLY: self.after_reply.value}

    def load(self):
        env = self.env
        assert env is not None
        s = self.settings(env)
        w = self.wanted.get(env.env_id) or {k: s.values.get(k) for k in ts.CODEX_KEYS}
        lim = w[ts.CODEX_COMPACT_AT]
        self.limit.set_value(lim, _with([(None, _("Automatic")), *[(n, tokens(n)) for n in CODEX_LIMITS]], lim,
                                        tokens))
        pct = w[ts.CODEX_AFTER_REPLY]
        self.after_reply.set_value(pct, _with([(None, _("Off")), *[(n, f"{n}%") for n in CODEX_PERCENTS]], pct,
                                        lambda n: f"{n}%"))
        self.show_error(s.error)
        enabled = not s.error and not self.demo
        self.limit.configure_button(enabled=enabled)
        self.after_reply.configure_button(enabled=enabled)
        note = _("Your Codex profile “{name}” sets its own value, and that one applies.").format(
            name=s.profile) if s.profile else ""
        self.limit_note.configure(text=note)

    def save(self) -> list[str]:
        if not self.envs:
            return []
        self.store()
        problems = []
        self.denied = []
        for env in self.envs:
            wanted = self.wanted.get(env.env_id)
            s = self.settings(env)
            if not wanted or s.error:
                continue
            changes = ts.codex_changes(s, wanted)
            if not changes:
                continue
            try:
                ts.codex_apply(env, changes)
            except hook.WriteDenied as exc:
                self.denied.append((env, exc))
            except (hook.HookError, OSError, ValueError) as exc:
                problems.append(f"{env.label}: {exc}")
        return problems


class AgyPanel(Panel):
    tool = "agy"

    def find_envs(self, envs):
        agy = tools.get("agy")
        return [e for e in envs if agy.present(e)]

    def __init__(self, dlg, page, scans, demo):
        super().__init__(dlg, page, scans, demo)
        t, c, px, f = self.t, self.t.c, self.t.px, self.t.fonts
        self._job: list | None = None
        if not self.envs:
            self.none_found(_("Environments with Antigravity appear here once the first scan has finished."))
            return
        self.kept = self.heading(_("Keep conversations"), "", 12)
        g = self.grid()
        self.days = ChoiceButton(g, t, [(d, retention.describe(d)) for d in AGY_DAYS], 90)
        # i18n: followed by a choice like "90 days" and a Delete… button
        self.delete_btn = RoundButton(g, t, _("Delete…"), self._delete, height=34, font=f["body"])
        self.field(g, 0, _("Delete conversations not used in"), self.days)
        self.delete_btn.grid(row=0, column=2, sticky="w", padx=(px(10), 0), pady=(px(6), 0))
        tk.Label(page, text=_("Uses Antigravity's own cleanup (agy conversations clean). Conversations open in "
                              "Antigravity are skipped. Deleted conversations can't be reopened."),
                 font=f["small"], fg=c["muted"], bg=c["window"], justify="left", wraplength=px(500)).pack(
            anchor="w", pady=(px(6), 0))
        box = tk.Frame(page, bg=c["window"])  # keeps the status line's place; empty, it takes no room
        box.pack(anchor="w", fill="x")
        self.status = tk.Label(box, text="", font=f["small"], fg=c["text"], bg=c["window"], justify="left",
                               wraplength=px(500))
        self.heading(_("Compaction"), _("Antigravity compacts a conversation when it nears the model's context "
                                        "limit, and /compact does it at once. There's no setting for it."))
        self.load()

    def _say(self, **kw):
        """Set the status line; shown only while it has text, so it leaves no gap."""
        self.status.configure(**kw)
        if self.status.cget("text"):
            self.status.pack(anchor="w", pady=(self.t.px(4), 0))
        else:
            self.status.pack_forget()

    def agy_cmd(self, env: Env) -> str:
        for s in self.scans:
            if s.env.env_id == env.env_id:
                return s.tool_cmds.get("agy") or "agy"
        return "agy"

    def load(self):
        env = self.env
        assert env is not None
        n = None if self.demo else ts.agy_count(env)
        text = _("Antigravity keeps every conversation until you delete it.")
        if n is not None:
            text += " " + ngettext("{n} conversation is kept here.", "{n} conversations are kept here.", n).format(n=n)
        self.kept.configure(text=text)
        self._say(text="")
        runnable = ts.agy_runnable(env)
        self.delete_btn.configure_button(enabled=not self.demo and runnable and self._job is None)
        if not runnable:
            self._say(text=_("Run clai-reopen in {env} to delete its conversations.").format(
                env=env.label), fg=self.t.c["muted"])

    def _run(self, env: Env, days: int, dry_run: bool, then):
        """agy's cleanup on a worker thread; then(result or error) back on the Tk thread."""
        out: list = []
        self._job = out
        cmd = self.agy_cmd(env)

        def work():
            try:
                out.append(ts.agy_clean(env, cmd, days, dry_run))
            except (ts.AgyError, ValueError) as exc:
                out.append(exc)

        threading.Thread(target=work, name="clai-reopen-agy-clean", daemon=True).start()

        def poll():
            if not self.page.winfo_exists():
                return
            if not out:
                self.page.after(150, poll)
                return
            self._job = None
            self.delete_btn.configure_button(enabled=True)
            then(out[0])

        self.page.after(150, poll)

    def _delete(self):
        env, days = self.env, self.days.value
        if env is None or self._job is not None or self.demo:
            return
        c = self.t.c
        duration = retention.describe(int(days))  # type: ignore[arg-type]
        self.delete_btn.configure_button(enabled=False)
        self._say(text=_("Checking…"), fg=c["muted"])

        def checked(res):
            if isinstance(res, Exception):
                self._say(text=str(res), fg=c["error"])
                return
            if res.count == 0:
                self._say(text=_("Nothing to delete: every conversation was used in the last "
                                             "{duration}.").format(duration=duration), fg=c["muted"])
                return
            self._say(text="")
            question = ngettext("Delete {n} conversation not used in {duration} ({size}) in {env}?",
                                "Delete {n} conversations not used in {duration} ({size}) in {env}?",
                                res.count).format(n=res.count, duration=duration, size=res.size, env=env.label)
            if not messagebox.askyesno("clai-reopen", question + "\n\n" + _("Deleted conversations can't be "
                                                                              "reopened."), parent=self.d):
                return
            self.delete_btn.configure_button(enabled=False)
            self._say(text=_("Deleting…"), fg=c["muted"])
            self._run(env, int(days), False, deleted)  # type: ignore[arg-type]

        def deleted(res):
            if isinstance(res, Exception):
                self.load()  # some may be gone even so: count again
                self._say(text=str(res), fg=c["error"])
                return
            self.load()
            self._say(text=ngettext("Deleted {n} conversation.", "Deleted {n} conversations.",
                                                res.count).format(n=res.count), fg=c["success"])

        self._run(env, int(days), True, checked)  # type: ignore[arg-type]
