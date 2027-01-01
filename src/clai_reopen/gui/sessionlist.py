"""The session list: one canvas, drawn by hand (rows of different heights, pills, ellipsis, hover).

Layout: per row a checkbox, then title / folder · path · branch / last
prompt (/ why, when focused), and on the right a status pill with the time under it. Below ~700 px
the row switches to a compact form: title / project · time, short pill.
"""

from __future__ import annotations

import sys
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass
from tkinter import ttk

from clai_reopen.gui.theme import Theme
from clai_reopen.gui.widgets import Tooltip, fit_middle, fit_text, icon, round_rect
from clai_reopen.i18n import _
from clai_reopen.model import Candidate


@dataclass
class Group:
    key: str
    label: str
    count_text: str
    icon: str | None = "monitor"
    selectable: bool = True


@dataclass
class Row:
    cand: Candidate
    pill_kind: str
    pill_text: str
    pill_short: str
    when: str
    selectable: bool
    why: str = ""
    env_badge: tuple[str, str] | None = None  # (label, env kind) in the "All sessions" view
    agent: str = ""  # "Claude Code" | "Codex" | "Antigravity"
    tile: tuple[str, str] | None = None  # (monogram, colour)
    backup: str = ""  # "current" | "stale" | "none": an icon left of the status; "": none drawn
    backup_tip: str = ""

    @property
    def key(self) -> tuple[str, str]:
        return self.cand.key


def project_name(cwd: str) -> str:
    p = cwd.replace("\\", "/").rstrip("/")
    return p.rsplit("/", 1)[-1] or cwd or _("(unknown folder)")


class SessionList(tk.Frame):
    COMPACT_BELOW = 700

    def __init__(self, master, theme: Theme, on_change: Callable[[], None], on_activate: Callable[[Candidate], None],
                 on_context: Callable[[Candidate, tk.Event], None]):
        self.t = theme
        c = theme.c
        super().__init__(master, bg=c["window"])
        self.on_change, self.on_activate, self.on_context = on_change, on_activate, on_context
        self.canvas = tk.Canvas(self, bg=c["window"], highlightthickness=0, bd=0, takefocus=1)
        style = ttk.Style(self)
        if "clam" in style.theme_names() and style.theme_use() != "clam":
            style.theme_use("clam")  # native Windows/macOS scrollbars ignore colours (no dark mode)
        style.configure("Reopen.Vertical.TScrollbar", troughcolor=c["window"], background=c["scroll"],
                        bordercolor=c["window"], lightcolor=c["scroll"], darkcolor=c["scroll"],
                        arrowcolor=c["faint"], gripcount=0)
        style.map("Reopen.Vertical.TScrollbar", background=[("active", c["faint"])])
        self.sb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview, style="Reopen.Vertical.TScrollbar")
        self.canvas.configure(yscrollcommand=self._on_scroll)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.sb_visible = False

        self.items: list[Group | Row] = []
        self.checked: set[tuple[str, str]] = set()
        self.focused: tuple[str, str] | None = None
        self.hover_index: int | None = None
        self.geom: list[tuple[float, float, int]] = []  # (y1, y2, item index)
        self.row_meta: dict[int, dict] = {}
        self.width = 0
        self.compact = False
        self._redraw_job = None
        self.tooltip = Tooltip(self.canvas, theme, lambda: None, bind=False)  # shown per row by _motion
        self._tip_target: tuple[int | None, bool] = (None, False)  # (row, over its backup icon)
        self._tip_job = None
        self._wheel_acc = 0

        cv = self.canvas
        cv.bind("<Configure>", self._on_configure)
        cv.bind("<Button-1>", self._click)
        cv.bind("<Double-Button-1>", self._double)
        cv.bind("<Button-3>", self._context)
        if sys.platform == "darwin":
            cv.bind("<Button-2>", self._context)
            cv.bind("<Control-Button-1>", self._context)
        cv.bind("<Motion>", self._motion)
        cv.bind("<Leave>", self._leave)
        cv.bind("<Enter>", lambda e: self._bind_wheel(True))
        for key, fn in (("<Up>", lambda e: self._move(-1)), ("<Down>", lambda e: self._move(1)),
                        ("<Prior>", lambda e: self._move(-8)), ("<Next>", lambda e: self._move(8)),
                        ("<Home>", lambda e: self._move(-10**6)), ("<End>", lambda e: self._move(10**6)),
                        ("<space>", lambda e: self._toggle_focused()), ("<Return>", lambda e: self._activate_focused())):
            cv.bind(key, fn)

    # -- data -------------------------------------------------------------------------------------
    def set_items(self, items: list[Group | Row], checked: set[tuple[str, str]] | None = None,
                  keep_scroll: bool = False):
        self.items = items
        keys = {it.key for it in items if isinstance(it, Row) and it.selectable}
        if checked is not None:
            self.checked = {k for k in checked if k in keys}
        else:
            self.checked &= keys
        if self.focused not in {it.key for it in items if isinstance(it, Row)}:
            self.focused = None
        self.hover_index = None
        if not keep_scroll:
            self.canvas.yview_moveto(0)
        self.redraw()

    def rows(self) -> list[Row]:
        return [it for it in self.items if isinstance(it, Row)]

    def selected(self) -> list[Candidate]:
        return [r.cand for r in self.rows() if r.key in self.checked]

    def set_all(self, on: bool):
        self.checked = {r.key for r in self.rows() if r.selectable} if on else set()
        self.redraw()
        self.on_change()

    def update_rows(self, keys: set[tuple[str, str]], pill_kind: str, pill_text: str, pill_short: str,
                    selectable: bool = False):
        for r in self.rows():
            if r.key in keys:
                r.pill_kind, r.pill_text, r.pill_short, r.selectable = pill_kind, pill_text, pill_short, selectable
                self.checked.discard(r.key)
        self.redraw()
        self.on_change()

    # -- layout -----------------------------------------------------------------------------------
    def _on_configure(self, e):
        if abs(e.width - self.width) > 1:
            self.width = e.width
            if self._redraw_job:
                self.after_cancel(self._redraw_job)
            self._redraw_job = self.after(40, self.redraw)

    def _on_scroll(self, first, last):
        self.sb.set(first, last)
        need = not (float(first) <= 0.0 and float(last) >= 1.0)
        if need and not self.sb_visible:
            self.sb.pack(side="right", fill="y")
            self.sb_visible = True
        elif not need and self.sb_visible:
            self.sb.pack_forget()
            self.sb_visible = False

    def _row_height(self, r: Row) -> int:
        px = self.t.px
        focused = r.key == self.focused and bool(r.why)
        if self.compact:
            return px(10 + 20 + 3 + 18 + 10) + (px(4 + 18) if focused else 0)
        h = px(12 + 21 + 5 + 18 + 12)
        if r.cand.last_prompt:
            h += px(5 + 19)
        if focused:
            h += px(6 + 18)
        return h

    def redraw(self):
        self._redraw_job = None
        cv, px = self.canvas, self.t.px
        cv.delete("all")
        W = max(cv.winfo_width(), px(300))
        self.width = W
        self.compact = W < px(self.COMPACT_BELOW)
        padx = px(18 if self.compact else 28)
        y = px(4)
        self.geom = []
        self.row_meta = {}
        # the backup icons stand in one column, left of the widest status pill
        pf = self.t.fonts["pill"]
        self._pill_col = max((pf.measure(it.pill_short if self.compact else it.pill_text) + px(10) * 2 + px(7 + 6)
                              for it in self.items if isinstance(it, Row) and it.backup), default=0)
        for i, it in enumerate(self.items):
            if isinstance(it, Group):
                h = px(40)
                self._draw_group(it, i, y, W, padx)
            else:
                h = self._row_height(it)
                self._draw_row(it, i, y, h, W, padx)
            self.geom.append((y, y + h, i))
            y += h
        total = y + px(10)
        cv.configure(scrollregion=(0, 0, W, total))

    def _draw_group(self, g: Group, i: int, y: float, W: int, padx: int):
        cv, t = self.canvas, self.t
        px, c, f = t.px, t.c, t.fonts
        cy = y + px(24)
        x = padx
        if g.icon and not self.compact:
            icon(cv, g.icon, x, cy - px(8), px(16), c["muted"], width=t.px(1.6))
            x += px(24)
        label = g.label.upper()
        cv.create_text(x, cy, text=label, anchor="w", font=f["group"], fill=c["group"])
        x += f["group"].measure(label) + px(8)
        cv.create_text(x, cy, text=g.count_text, anchor="w", font=f["small"], fill=c["faint"])
        if g.selectable:
            rows = [r for r in self._group_rows(i) if r.selectable]
            if rows:
                all_on = all(r.key in self.checked for r in rows)
                txt = _("Clear group") if all_on else _("Select all in group")
                cv.create_text(W - padx, cy, text=txt, anchor="e", font=f["small_bold"], fill=c["link"],
                               tags=(f"grouplink:{i}",))
                cv.tag_bind(f"grouplink:{i}", "<Enter>", lambda e: cv.configure(cursor="hand2"))
                cv.tag_bind(f"grouplink:{i}", "<Leave>", lambda e: cv.configure(cursor=""))

    def _group_rows(self, gi: int) -> list[Row]:
        out = []
        for it in self.items[gi + 1:]:
            if isinstance(it, Group):
                break
            out.append(it)
        return out

    def _row_bg(self, i: int, r: Row) -> str:
        c = self.t.c
        if r.key == self.focused:
            return c["row_focus"]
        if i == self.hover_index:
            return c["row_hover"]
        return c["window"]

    def _draw_checkbox(self, i: int, r: Row, x: float, y: float):
        cv, t = self.canvas, self.t
        px, c = t.px, t.c
        tag = f"chk:{i}"
        cv.delete(tag)
        if not r.selectable:
            return
        s = px(18)
        on = r.key in self.checked
        round_rect(cv, x, y, x + s, y + s, px(4), fill=c["accent"] if on else c["window"],
                   outline=c["accent"] if on else c["check_border"], width=max(1, px(1.3)), tags=(tag,))
        if on:
            icon(cv, "check", x + px(1), y + px(1), s - px(2), c["on_accent"], width=px(2.2), tags=(tag,))

    def _draw_row(self, r: Row, i: int, y: float, h: float, W: int, padx: int):
        cv, t = self.canvas, self.t
        px, c, f = t.px, t.c, t.fonts
        cand = r.cand
        cv.create_rectangle(0, y, W, y + h, fill=self._row_bg(i, r), outline="", tags=(f"bg:{i}",))
        cv.create_line(0, y, W, y, fill=c["divider"])
        compact = self.compact
        top = y + px(10 if compact else 12)
        check_x = padx
        self._draw_checkbox(i, r, check_x, top + px(2))
        tile_x = check_x + px(24 + 10 if compact else 28 + 12)
        mid_x = tile_x
        if r.tile:
            ts = px(24 if compact else 26)
            letters, color = r.tile
            if not r.selectable and r.pill_kind in ("running", "reopened"):
                color = c["check_border"]
            round_rect(cv, tile_x, top - px(1), tile_x + ts, top - px(1) + ts, px(7), fill=color, outline=color)
            cv.create_text(tile_x + ts / 2, top - px(1) + ts / 2, text=letters, font=f["tile"], fill="#FFFFFF")
            mid_x = tile_x + ts + px(10 if compact else 12)

        # right column: pill + time
        pill_text = r.pill_short if compact else r.pill_text
        pf = f["pill"]
        ph = px(22 if compact else 24)
        pw = pf.measure(pill_text) + px(10) * 2 + px(7 + 6)
        right = W - padx
        bgc, fgc, dot = t.pill(r.pill_kind)
        round_rect(cv, right - pw, top, right, top + ph, ph / 2, fill=bgc, outline=bgc)
        dx = right - pw + px(10)
        cv.create_oval(dx, top + ph / 2 - px(3.5), dx + px(7), top + ph / 2 + px(3.5), fill=dot, outline=dot)
        cv.create_text(dx + px(13), top + ph / 2, text=pill_text, anchor="w", font=pf, fill=fgc)
        right_w = pw
        backup_box = None
        if r.backup:  # the backup: up to date, changed since, or none
            isz = px(18)
            col = max(pw, getattr(self, "_pill_col", 0))
            bx, by = right - col - px(8) - isz, top + (ph - isz) / 2
            color = {"current": c["success"], "stale": c["warning"]}.get(r.backup, c["faint"])
            icon(cv, f"cloud_{r.backup}", bx, by, isz, color, width=px(1.6))
            backup_box = (bx - px(4), by - px(4), bx + isz + px(4), by + isz + px(4))
            right_w = col + px(8) + isz
        if not compact:
            cv.create_text(right, top + ph + px(8), text=r.when, anchor="ne", font=f["small"], fill=c["muted"])
            right_w = max(right_w, f["small"].measure(r.when))
        mid_w = max(px(60), right - right_w - px(16) - mid_x)

        # title (+ environment badge in the "All sessions" view)
        tf = f["title_compact" if compact else "title"]
        title_y = top
        badge = r.env_badge if not compact else None
        badge_w = (f["small_bold"].measure(badge[0]) + px(14)) if badge else 0
        agent_w = 0
        if r.agent and not r.env_badge and not compact:
            agent_w = f["small"].measure(r.agent) + px(8)
        title = fit_text(cand.title or cand.session_id[:8], tf,
                         mid_w - (badge_w + px(8) if badge_w else 0) - agent_w)
        title_fg = c["muted"] if not r.selectable and r.pill_kind in ("running", "reopened") else c["text"]
        cv.create_text(mid_x, title_y, text=title, anchor="nw", font=tf, fill=title_fg)
        truncated = title != (cand.title or cand.session_id[:8])
        if badge:
            bx = mid_x + tf.measure(title) + px(8)
            bb, bf = t.env_badge(badge[1])
            round_rect(cv, bx, title_y + px(1), bx + badge_w, title_y + px(21), px(5), fill=bb, outline=bb)
            cv.create_text(bx + badge_w / 2, title_y + px(11), text=badge[0], font=f["small_bold"], fill=bf)
        if agent_w:
            cv.create_text(mid_x + tf.measure(title) + px(8), title_y + px(3), text=r.agent, anchor="nw",
                           font=f["small"], fill=c["faint"])

        line_y = title_y + px(20 + 3 if compact else 21 + 5)
        project = project_name(cand.cwd)
        if compact:
            pb = f["body_bold"]
            ptxt = fit_text(project, pb, mid_w)
            cv.create_text(mid_x, line_y, text=ptxt, anchor="nw", font=pb, fill=c["text2"])
            rest = fit_text(" · " + r.when, f["body"], mid_w - pb.measure(ptxt))
            cv.create_text(mid_x + pb.measure(ptxt), line_y, text=rest, anchor="nw", font=f["body"], fill=c["muted"])
            next_y = line_y + px(18)
        else:
            x = mid_x
            icon(cv, "folder", x, line_y + px(1), px(15), c["text2"], width=px(1.6))
            x += px(20)
            pb = f["body_bold"]
            ptxt = fit_text(project, pb, int(mid_w * 0.45))
            cv.create_text(x, line_y, text=ptxt, anchor="nw", font=pb, fill=c["text2"])
            x += pb.measure(ptxt) + px(10)
            remaining = mid_x + mid_w - x
            branch = cand.git_branch
            chip_w = (f["mono_small"].measure(branch) + px(14 + 14)) if branch else 0
            path_w = remaining - (chip_w + px(10) if chip_w else 0)
            path_text = ""
            if path_w >= px(70):
                path_text = fit_middle(cand.cwd, f["mono"], path_w)
                cv.create_text(x, line_y + px(1), text=path_text, anchor="nw", font=f["mono"], fill=c["muted"])
                x += f["mono"].measure(path_text) + px(10)
            if branch and (mid_x + mid_w - x) >= chip_w:
                round_rect(cv, x, line_y - px(1), x + chip_w, line_y + px(19), px(5), fill=c["chip_bg"],
                           outline=c["chip_bg"])
                icon(cv, "branch", x + px(6), line_y + px(3), px(12), c["chip_fg"], width=px(1.4))
                cv.create_text(x + px(22), line_y + px(9), text=branch, anchor="w", font=f["mono_small"],
                               fill=c["chip_fg"])
            truncated = truncated or path_text != cand.cwd
            next_y = line_y + px(18)
            if cand.last_prompt:
                ptext = fit_text("“" + cand.last_prompt + "”", f["body"], mid_w)
                cv.create_text(mid_x, next_y + px(5), text=ptext, anchor="nw", font=f["body"], fill=c["muted"])
                next_y += px(5 + 19)
        if r.key == self.focused and r.why:
            wy = next_y + px(6 if not compact else 4)
            icon(cv, "info", mid_x, wy + px(1), px(14), c["muted"], width=px(1.5))
            cv.create_text(mid_x + px(20), wy, text=fit_text(r.why, f["small"], mid_w - px(20)), anchor="nw",
                           font=f["small"], fill=c["muted"])
        self.row_meta[i] = {"mid_x": mid_x, "truncated": truncated, "backup_box": backup_box}

    # -- hit testing & events ---------------------------------------------------------------------
    def _hit(self, y_screen: int) -> int | None:
        y = self.canvas.canvasy(y_screen)
        for y1, y2, i in self.geom:
            if y1 <= y < y2:
                return i
        return None

    def _row_at(self, y_screen: int) -> tuple[int, Row] | None:
        i = self._hit(y_screen)
        if i is None:
            return None
        it = self.items[i]
        return (i, it) if isinstance(it, Row) else None

    def _click(self, e):
        self._cancel_tip()
        self.canvas.focus_set()
        tags = self.canvas.gettags("current")
        for tg in tags:
            if tg.startswith("grouplink:"):
                gi = int(tg.split(":")[1])
                rows = [r for r in self._group_rows(gi) if r.selectable]
                all_on = all(r.key in self.checked for r in rows)
                for r in rows:
                    (self.checked.discard if all_on else self.checked.add)(r.key)
                self.redraw()
                self.on_change()
                return
        hit = self._row_at(e.y)
        if hit is None:
            return
        i, r = hit
        if e.x < self.row_meta.get(i, {}).get("mid_x", 0) - self.t.px(6):
            self._toggle(i)
            return
        self.focused = None if self.focused == r.key else r.key
        self.redraw()

    def _double(self, e):
        self._cancel_tip()
        hit = self._row_at(e.y)
        if hit is not None and (hit[1].selectable or hit[1].pill_kind == "reopened"):  # reopened: closed since?
            i, r = hit
            if e.x >= self.row_meta.get(i, {}).get("mid_x", 0) - self.t.px(6):
                self.on_activate(r.cand)

    def _context(self, e):
        self._cancel_tip()
        hit = self._row_at(e.y)
        if hit is not None:
            r = hit[1]
            self.focused = r.key
            self.redraw()
            self.on_context(r.cand, e)

    def _toggle(self, i: int):
        r = self.items[i]
        if not isinstance(r, Row) or not r.selectable:
            return
        if r.key in self.checked:
            self.checked.discard(r.key)
        else:
            self.checked.add(r.key)
        y1 = next((g[0] for g in self.geom if g[2] == i), None)
        if y1 is not None:
            top = y1 + self.t.px(10 if self.compact else 12)
            self._draw_checkbox(i, r, self.t.px(18 if self.compact else 28), top + self.t.px(2))
        # group link text may change
        self.after_idle(self.redraw)
        self.on_change()

    def _repaint_bg(self, j: int | None):
        if j is not None and j < len(self.items):
            it = self.items[j]
            if isinstance(it, Row):
                self.canvas.itemconfigure(f"bg:{j}", fill=self._row_bg(j, it))

    def _cancel_tip(self):
        if self._tip_job:
            self.after_cancel(self._tip_job)
            self._tip_job = None
        self.tooltip.hide()

    def _motion(self, e):
        hit = self._row_at(e.y)
        i = hit[0] if hit else None
        box = self.row_meta.get(i, {}).get("backup_box") if i is not None else None
        on_icon = bool(box) and box[0] <= self.canvas.canvasx(e.x) <= box[2] and \
            box[1] <= self.canvas.canvasy(e.y) <= box[3]
        if (i, on_icon) == self._tip_target:
            return
        self._tip_target = (i, on_icon)
        if i != self.hover_index:
            prev, self.hover_index = self.hover_index, i
            self._repaint_bg(prev)
            self._repaint_bg(i)
        self._cancel_tip()
        x, y = e.x_root + self.t.px(12), e.y_root + self.t.px(16)
        if hit is not None and on_icon and hit[1].backup_tip:
            text = hit[1].backup_tip
            self._tip_job = self.after(300, lambda: self.tooltip.show(text, x, y))
        elif hit is not None and self.row_meta.get(hit[0], {}).get("truncated"):
            cand = hit[1].cand
            text = f"{cand.title}\n{cand.cwd}"
            self._tip_job = self.after(700, lambda: self.tooltip.show(text, x, y))

    def _leave(self, _e):
        self._bind_wheel(False)
        self._motion_clear()

    def _motion_clear(self):
        self._tip_target = (None, False)
        self._cancel_tip()
        prev, self.hover_index = self.hover_index, None
        self._repaint_bg(prev)

    def _bind_wheel(self, on: bool):
        if on:
            self.canvas.bind_all("<MouseWheel>", self._wheel)
            self.canvas.bind_all("<Button-4>", lambda e: self.canvas.yview_scroll(-3, "units"))
            self.canvas.bind_all("<Button-5>", lambda e: self.canvas.yview_scroll(3, "units"))
        else:
            self.canvas.unbind_all("<MouseWheel>")
            self.canvas.unbind_all("<Button-4>")
            self.canvas.unbind_all("<Button-5>")

    def _wheel(self, e):
        if sys.platform == "darwin":
            steps = -e.delta
        else:
            # 120 per notch = 3 units. Precision touchpads send small deltas: keep the remainder rather
            # than truncating each event to 0 (which made slow two-finger scrolling do nothing).
            self._wheel_acc += e.delta
            steps = int(self._wheel_acc / 40)
            self._wheel_acc -= steps * 40
            steps = -steps
        if steps:
            self.canvas.yview_scroll(steps, "units")
        self._motion_clear()

    # -- keyboard ---------------------------------------------------------------------------------
    def _row_indices(self) -> list[int]:
        return [i for i, it in enumerate(self.items) if isinstance(it, Row)]

    def _move(self, delta: int):
        idx = self._row_indices()
        if not idx:
            return
        keys = [r.key for r in self.rows()]  # same order as idx
        pos = keys.index(self.focused) if self.focused in keys else (-1 if delta > 0 else len(keys))
        pos = max(0, min(len(keys) - 1, pos + delta))
        self.focused = keys[pos]
        self.redraw()
        self._ensure_visible(idx[pos])

    def _ensure_visible(self, i: int):
        g = next((g for g in self.geom if g[2] == i), None)
        if not g:
            return
        y1, y2, _index = g
        total = float(self.canvas.cget("scrollregion").split()[3] or 1)
        top = self.canvas.canvasy(0)
        bottom = top + self.canvas.winfo_height()
        if y1 < top:
            self.canvas.yview_moveto(max(0.0, (y1 - self.t.px(40)) / total))
        elif y2 > bottom:
            self.canvas.yview_moveto(max(0.0, (y2 - self.canvas.winfo_height() + self.t.px(8)) / total))

    def _toggle_focused(self):
        for i, it in enumerate(self.items):
            if isinstance(it, Row) and it.key == self.focused:
                self._toggle(i)
                return

    def _activate_focused(self):
        for it in self.items:
            if isinstance(it, Row) and it.key == self.focused and (it.selectable or it.pill_kind == "reopened"):
                self.on_activate(it.cand)
                return
