"""Small canvas-drawn widgets so the window looks the same on Windows, macOS and Linux."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from tkinter import font as tkfont

from clai_reopen.gui.theme import Theme


def round_rect(c: tk.Canvas, x1, y1, x2, y2, r, **kw):
    """A rounded rectangle as one smoothed polygon (fill and outline both work)."""
    r = max(0.0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
    if r < 1:
        return c.create_rectangle(x1, y1, x2, y2, **kw)
    pts = [x1 + r, y1, x1 + r, y1, x2 - r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y1 + r, x2, y2 - r,
           x2, y2 - r, x2, y2, x2 - r, y2, x2 - r, y2, x1 + r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y2 - r,
           x1, y1 + r, x1, y1 + r, x1, y1]
    return c.create_polygon(pts, smooth=True, **kw)


def has_focus(w: tk.Misc) -> bool:
    """Whether `w` has the keyboard focus. Not focus_get(): that raises KeyError while the focus is in a
    window tkinter did not create (Tk's own message box on Linux, a menu clone)."""
    try:
        return str(w.tk.call("focus")) == str(w)
    except tk.TclError:
        return False


_FIT_CACHE: dict = {}


def fit_text(text: str, font: tkfont.Font, width: int) -> str:
    """Truncate with an ellipsis so the text fits `width` pixels."""
    if width <= 0:
        return ""
    key = (text, str(font), width)
    hit = _FIT_CACHE.get(key)
    if hit is not None:
        return hit
    if font.measure(text) <= width:
        out = text
    else:
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if font.measure(text[:mid].rstrip() + "…") <= width:
                lo = mid
            else:
                hi = mid - 1
        out = (text[:lo].rstrip() + "…") if lo > 0 else ""
    if len(_FIT_CACHE) > 20000:
        _FIT_CACHE.clear()
    _FIT_CACHE[key] = out
    return out


def fit_middle(text: str, font: tkfont.Font, width: int) -> str:
    """Truncate in the middle (good for paths: keeps the drive/root and the last folder)."""
    if width <= 0:
        return ""
    if font.measure(text) <= width:
        return text
    keep_tail = max(8, len(text) // 3)
    tail = text[-keep_tail:]
    head = text[: len(text) - keep_tail]
    while head and font.measure(head + "…" + tail) > width:
        head = head[:-1]
    if not head:
        return fit_text(text, font, width)
    return head + "…" + tail


# -- icons (stroke drawings in a size x size box at x, y) -----------------------------------------
def icon(c: tk.Canvas, name: str, x: float, y: float, size: float, color: str, width: float = 1.6, tags=()):
    s = size / 24.0
    kw = {"fill": color, "width": max(1.0, width), "capstyle": "round", "joinstyle": "round", "tags": tags}

    def P(*pts):
        return [x + p * s if i % 2 == 0 else y + p * s for i, p in enumerate(pts)]

    if name == "refresh":
        c.create_arc(x + 3 * s, y + 3 * s, x + 21 * s, y + 21 * s, start=40, extent=290, style="arc",
                     outline=color, width=kw["width"], tags=tags)
        c.create_line(*P(21, 3, 21, 9, 15, 9), **kw)
    elif name == "gear":  # drawn as "sliders": reads as settings at small sizes on every platform
        for ly, kx in ((6, 15), (12, 8), (18, 13)):
            c.create_line(*P(3, ly, 21, ly), **kw)
            r = 2.6 * s
            c.create_oval(x + kx * s - r, y + ly * s - r, x + kx * s + r, y + ly * s + r, fill=color,
                          outline=color, tags=tags)
    elif name == "terminal":
        c.create_line(*P(4, 17, 10, 12, 4, 7), **kw)
        c.create_line(*P(12, 19, 20, 19), **kw)
    elif name == "search":
        c.create_oval(x + 4 * s, y + 4 * s, x + 18 * s, y + 18 * s, outline=color, width=kw["width"], tags=tags)
        c.create_line(*P(16.5, 16.5, 21, 21), **kw)
    elif name == "folder":
        c.create_line(*P(3, 7, 3, 18, 21, 18, 21, 9, 11, 9, 9, 6, 4, 6, 3, 7), **kw)
    elif name == "branch":
        r = 2 * s
        for cx, cy in ((6, 6), (6, 18), (18, 8)):
            c.create_oval(x + cx * s - r, y + cy * s - r, x + cx * s + r, y + cy * s + r, outline=color,
                          width=kw["width"], tags=tags)
        c.create_line(*P(6, 8, 6, 16), **kw)
        c.create_line(*P(18, 10, 18, 12, 9, 16, 8, 16), smooth=True, **kw)
    elif name == "info":
        c.create_oval(x + 3 * s, y + 3 * s, x + 21 * s, y + 21 * s, outline=color, width=kw["width"], tags=tags)
        c.create_line(*P(12, 11, 12, 16.5), **kw)
        c.create_line(*P(12, 7.6, 12, 7.8), **kw)
    elif name == "monitor":
        c.create_line(*P(4, 4, 20, 4, 20, 15, 4, 15, 4, 4), **kw)
        c.create_line(*P(9, 20, 15, 20), **kw)
        c.create_line(*P(12, 15, 12, 20), **kw)
    elif name == "check":
        c.create_line(*P(5, 12.5, 10, 17, 19, 7), **kw)
    elif name == "download":  # restore: an arrow into a tray
        c.create_line(*P(12, 4, 12, 15), **kw)
        c.create_line(*P(7.5, 10.5, 12, 15, 16.5, 10.5), **kw)
        c.create_line(*P(4, 15, 4, 20, 20, 20, 20, 15), **kw)
    elif name == "upload":  # back up: an arrow out of a tray
        c.create_line(*P(12, 15, 12, 4), **kw)
        c.create_line(*P(7.5, 8.5, 12, 4, 16.5, 8.5), **kw)
        c.create_line(*P(4, 15, 4, 20, 20, 20, 20, 15), **kw)
    elif name.startswith("cloud"):  # a session's backup: cloud_current (a check), cloud_stale (an arrow up),
        # cloud_none (struck through). Two arcs on a flat base: a big lobe left, a small one right.
        aw = {"style": "arc", "outline": color, "width": kw["width"], "tags": tags}
        c.create_arc(x + 2 * s, y + 5 * s, x + 16 * s, y + 19 * s, start=16.6, extent=253.4, **aw)
        c.create_arc(x + 13 * s, y + 10 * s, x + 22 * s, y + 19 * s, start=-90, extent=180, **aw)
        c.create_line(*P(15.7, 10, 17.5, 10), **kw)
        c.create_line(*P(9, 19, 17.5, 19), **kw)
        if name == "cloud_current":
            c.create_line(*P(8.6, 13.8, 11, 16.2, 15.4, 11.8), **kw)
        elif name == "cloud_stale":
            c.create_line(*P(12, 16.6, 12, 10.8), **kw)
            c.create_line(*P(9.6, 13.2, 12, 10.8, 14.4, 13.2), **kw)
        elif name == "cloud_none":
            c.create_line(*P(3, 3, 21, 21), **kw)


class RoundButton(tk.Canvas):
    """Button drawn on a canvas. kinds: primary | secondary | link | chip | chip_on | ghost."""

    def __init__(self, master, theme: Theme, text: str = "", command: Callable | None = None, kind: str = "secondary",
                 icon_name: str | None = None, font: tkfont.Font | None = None, height: int = 36,
                 bg: str | None = None, min_width: int = 0, tooltip: str | None = None,
                 tile: tuple[str, str] | None = None, closable: bool = False, dropdown: bool = False,
                 count: str = ""):
        self.t = theme
        self.parent_bg = bg or theme.c["window"]
        super().__init__(master, highlightthickness=0, bd=0, bg=self.parent_bg, cursor="hand2", takefocus=1)
        self.text, self.command, self.kind, self.icon_name = text, command, kind, icon_name
        self.tile, self.closable, self.dropdown, self.count = tile, closable, dropdown, count
        self.font = font or (theme.fonts["button"] if kind == "primary" else theme.fonts["button_small"])
        self.h = theme.px(height)
        self.min_w = theme.px(min_width)
        self.hover = self.pressed = False
        self.enabled = True
        self.slim = False  # just the icon (and the chevron): the name goes to the front of the tooltip
        self.tip = tooltip
        self.bind("<Enter>", lambda e: self._set(hover=True))
        self.bind("<Leave>", lambda e: self._set(hover=False, pressed=False))
        self.bind("<ButtonPress-1>", lambda e: self._set(pressed=True))
        self.bind("<ButtonRelease-1>", self._release)
        # "break": a dialog-level <Return> (e.g. Save) must not fire as well when a button has the focus
        self.bind("<Return>", self._key_invoke)
        self.bind("<space>", self._key_invoke)
        self.bind("<FocusIn>", lambda e: self.redraw())
        self.bind("<FocusOut>", lambda e: self.redraw())
        if tooltip:
            Tooltip(self, theme, lambda: f"{self.text}\n{self.tip}" if self.slim and self.text else self.tip)
        self.redraw()

    def set_slim(self, slim: bool):
        if slim != self.slim and self.icon_name:
            self.slim = slim
            self.redraw()

    def natural_width(self) -> int:
        """The width with its name shown, slim or not."""
        return self._width(self.text)

    def _width(self, text: str) -> int:
        t = self.t
        chip = self.kind in ("chip", "chip_on", "chip_off")
        pad = t.px(10 if chip else 14 if self.kind != "link" else 0)
        isz = t.px(16) if self.icon_name else 0
        gap = t.px(8) if (self.icon_name and text) else 0
        tile_w = (self.h - t.px(8)) if self.tile else 0
        tile_gap = t.px(6) if self.tile else 0
        tw = self.font.measure(text) if text else 0
        cw = (t.px(5) + t.fonts["chip"].measure(self.count)) if self.count else 0
        trail = t.px(16) if (self.dropdown or (self.closable and self.kind == "chip_on")) else 0
        left_pad = t.px(4) if self.tile else pad
        right_pad = t.px(7) if trail else pad
        if not text and self.icon_name and not trail:
            return self.h  # a square
        return max(self.min_w, left_pad + tile_w + tile_gap + isz + gap + tw + cw + trail + right_pad)

    def _key_invoke(self, _e=None) -> str:
        self._invoke()
        return "break"

    def configure_button(self, text: str | None = None, enabled: bool | None = None, kind: str | None = None):
        if text is not None:
            self.text = text
        if enabled is not None:
            self.enabled = enabled
            self.configure(cursor="hand2" if enabled else "arrow")
        if kind is not None:
            self.kind = kind
        self.redraw()

    def _set(self, hover=None, pressed=None):
        if hover is not None:
            self.hover = hover
        if pressed is not None:
            self.pressed = pressed
        self.redraw()

    def _release(self, e):
        was = self.pressed
        self._set(pressed=False)
        if was and 0 <= e.x <= self.winfo_width() and 0 <= e.y <= self.winfo_height():
            self._invoke()

    def _invoke(self):
        if self.enabled and self.command:
            self.command()

    def _colors(self):
        c = self.t.c
        if not self.enabled:
            if self.kind in ("link",):
                return None, None, c["disabled_text"]
            return c["disabled_bg"], c["disabled_bg"], c["disabled_text"]
        if self.kind == "primary":
            fill = c["accent_press"] if self.pressed else c["accent_hover"] if self.hover else c["accent"]
            return fill, fill, c["on_accent"]
        if self.kind == "link":
            return None, None, c["accent_hover"] if self.hover else c["link"]
        if self.kind == "ghost":
            return (c["btn_hover"] if self.hover else None), None, c["btn_text"]
        if self.kind == "chip_on":
            pb, pf, _ = self.t.pill("open")
            return pb, c["accent"], pf
        if self.kind == "chip":
            return (c["btn_hover"] if self.hover else c["btn_bg"]), c["btn_border"], c["text2"]
        if self.kind == "chip_off":  # a source switched off: dimmed, dashed feel
            return (c["btn_hover"] if self.hover else None), c["divider"], c["disabled_text"]
        fill = c["btn_hover"] if self.hover else c["btn_bg"]
        return fill, c["btn_border"], c["btn_text"]

    def redraw(self):
        self.delete("all")
        t = self.t
        text = "" if self.slim else self.text
        chip = self.kind in ("chip", "chip_on", "chip_off")
        pad = t.px(10 if chip else 14 if self.kind != "link" else 0)
        isz = t.px(16) if self.icon_name else 0
        gap = t.px(8) if (self.icon_name and text) else 0
        tile_w = (self.h - t.px(8)) if self.tile else 0
        tile_gap = t.px(6) if self.tile else 0
        tw = self.font.measure(text) if text else 0
        trail = t.px(16) if (self.dropdown or (self.closable and self.kind == "chip_on")) else 0
        left_pad = t.px(4) if self.tile else pad
        right_pad = t.px(7) if trail else pad
        w = self._width(text)
        self.configure(width=w, height=self.h)
        fill, outline, fg = self._colors()
        radius = self.h / 2 if chip else t.px(8)
        if fill or outline:
            round_rect(self, 1, 1, w - 1, self.h - 1, radius, fill=fill or self.parent_bg,
                       outline=outline or fill or self.parent_bg)
        focused = has_focus(self)
        if focused and self.kind != "link":
            round_rect(self, 0, 0, w, self.h, radius + 1, fill="", outline=t.c["accent"], width=2)
        if self.tile or trail or self.count:
            x = left_pad
        else:
            x = (w - (isz + gap + tw)) / 2
        if self.tile:
            letters, color = self.tile
            if self.kind == "chip_off":
                color = t.c["check_border"]
            d = tile_w
            self.create_oval(x, (self.h - d) / 2, x + d, (self.h + d) / 2, fill=color, outline=color)
            self.create_text(x + d / 2, self.h / 2, text=letters, font=t.fonts["tile_small"], fill="#FFFFFF")
            x += d + tile_gap
        if self.icon_name:
            icon(self, self.icon_name, x, (self.h - isz) / 2, isz, fg, width=t.px(1.7))
            x += isz + gap
        if text:
            self.create_text(x, self.h / 2, text=text, anchor="w", font=self.font, fill=fg)
            if focused and self.kind == "link":  # links have no box: underline them when tabbed to
                uy = min(self.h - 2, self.h / 2 + self.font.metrics("linespace") / 2)
                self.create_line(x, uy, x + tw, uy, fill=t.c["accent"], width=2)
            x += tw
        if self.count:
            self.create_text(x + t.px(5), self.h / 2, text=self.count, anchor="w", font=t.fonts["chip"],
                             fill=fg if self.kind == "chip_on" else t.c["faint"])
        if trail:
            cx, cy, s = w - right_pad - t.px(6), self.h / 2, t.px(3.5)
            lw = max(1.0, t.px(1.6))
            if self.dropdown:
                self.create_line([cx - s, cy - s / 2, cx, cy + s / 2, cx + s, cy - s / 2], fill=fg, width=lw,
                                 capstyle="round", joinstyle="round")
            else:
                self.create_line(cx - s, cy - s, cx + s, cy + s, fill=fg, width=lw, capstyle="round")
                self.create_line(cx - s, cy + s, cx + s, cy - s, fill=fg, width=lw, capstyle="round")


class Segmented(tk.Canvas):
    """Two or more tabs in a rounded track. Keyboard: Tab to it, then Left/Right (or Space) to switch."""

    def __init__(self, master, theme: Theme, labels: list[str], on_change: Callable[[int], None], bg: str | None = None):
        self.t = theme
        super().__init__(master, highlightthickness=0, bd=0, bg=bg or theme.c["window"], cursor="hand2", takefocus=1)
        self.labels = labels
        self.selected = 0  # not `index`: that would shadow Canvas.index()
        self.on_change = on_change
        self.fill_width = False
        self.h = theme.px(36)
        self._spans: list[tuple[float, float]] = []
        self.bind("<Button-1>", self._click)
        self.bind("<Configure>", lambda e: self.fill_width and self.redraw())
        self.bind("<Left>", lambda e: self._step(-1))
        self.bind("<Right>", lambda e: self._step(1))
        self.bind("<space>", lambda e: self._step(1, wrap=True))
        self.bind("<FocusIn>", lambda e: self.redraw())
        self.bind("<FocusOut>", lambda e: self.redraw())
        self.redraw()

    def set(self, index: int | None = None, labels: list[str] | None = None):
        if index is not None:
            self.selected = index
        if labels is not None:
            self.labels = labels
        self.redraw()

    def _select(self, i: int):
        if i != self.selected:
            self.selected = i
            self.redraw()
            self.on_change(i)

    def _step(self, delta: int, wrap: bool = False) -> str:
        n = len(self.labels)
        i = (self.selected + delta) % n if wrap else max(0, min(n - 1, self.selected + delta))
        self._select(i)
        return "break"

    def redraw(self):
        self.delete("all")
        t = self.t
        f_on, f_off = t.fonts["tab"], t.fonts["tab_off"]
        pad, inset = t.px(14), t.px(3)
        widths = [max(f_on.measure(lbl), f_off.measure(lbl)) + pad * 2 for lbl in self.labels]
        total = sum(widths) + inset * 2 + t.px(2) * (len(widths) - 1)
        if self.fill_width:
            avail = max(total, self.winfo_width())
            extra = (avail - total) / max(1, len(widths))
            widths = [w + extra for w in widths]
            total = avail
        else:
            self.configure(width=int(total))
        self.configure(height=self.h)
        round_rect(self, 0, 0, total, self.h, t.px(9), fill=t.c["seg_bg"], outline=t.c["seg_bg"])
        x = inset
        self._spans = []
        focused = has_focus(self)
        for i, (lbl, w) in enumerate(zip(self.labels, widths, strict=True)):
            on = i == self.selected
            if on:
                round_rect(self, x, inset, x + w, self.h - inset, t.px(7), fill=t.c["seg_on"],
                           outline=t.c["accent"] if focused else t.c["border"], width=2 if focused else 1)
            self.create_text(x + w / 2, self.h / 2, text=lbl, font=f_on if on else f_off,
                             fill=t.c["text"] if on else t.c["seg_text"])
            self._spans.append((x, x + w))
            x += w + t.px(2)

    def _click(self, e):
        for i, (a, b) in enumerate(self._spans):
            if a <= e.x <= b:
                self._select(i)
                return


class SideNav(tk.Canvas):
    """A window's pages listed down its left side, one row each: an icon (or a CLI's letter tile) and the name.
    items: (label, icon) where icon is an icon() name or "tile:<tool>". Keyboard: Tab to it, then Up/Down,
    Home/End. The same interface as Segmented: labels, selected, set(), on_change."""

    def __init__(self, master, theme: Theme, items: list[tuple[str, str]], on_change: Callable[[int], None],
                 bg: str | None = None, min_width: int = 0):
        self.t = theme
        self.bg = bg or theme.c["chrome"]
        super().__init__(master, highlightthickness=0, bd=0, bg=self.bg, cursor="hand2", takefocus=1)
        self.items = items
        self.selected = 0
        self.hover = -1
        self.on_change = on_change
        self.min_width = min_width
        self.row_h, self.gap = theme.px(36), theme.px(2)
        self.bind("<Button-1>", self._click)
        self.bind("<Motion>", lambda e: self._hover(self._at(e.y)))
        self.bind("<Leave>", lambda e: self._hover(None))
        self.bind("<Up>", lambda e: self._step(-1))
        self.bind("<Down>", lambda e: self._step(1))
        self.bind("<Home>", lambda e: self._step(-len(self.items)))
        self.bind("<End>", lambda e: self._step(len(self.items)))
        self.bind("<FocusIn>", lambda e: self.redraw())
        self.bind("<FocusOut>", lambda e: self.redraw())
        self.redraw()

    @property
    def labels(self) -> list[str]:
        return [lbl for lbl, _icon in self.items]

    def set(self, index: int | None = None, labels: list[str] | None = None):
        if index is not None:
            self.selected = index
        if labels is not None:
            self.items = [(lbl, ic) for lbl, (_old, ic) in zip(labels, self.items, strict=True)]
        self.redraw()

    def _at(self, y: int) -> int | None:
        i = int(y // (self.row_h + self.gap))
        return i if 0 <= i < len(self.items) and y % (self.row_h + self.gap) < self.row_h else None

    def _click(self, e):
        i = self._at(e.y)
        if i is not None:
            self._select(i)

    def _hover(self, i: int | None):
        i = -1 if i is None else i
        if i != self.hover:
            self.hover = i
            self.redraw()

    def _select(self, i: int):
        if i != self.selected:
            self.selected = i
            self.redraw()
            self.on_change(i)

    def _step(self, delta: int) -> str:
        self._select(max(0, min(len(self.items) - 1, self.selected + delta)))
        return "break"

    def redraw(self):
        self.delete("all")
        t, c, px = self.t, self.t.c, self.t.px
        f_on, f_off = t.fonts["tab"], t.fonts["tab_off"]
        pad, isz, gap = px(12), px(18), px(10)
        text_x = pad + isz + gap
        w = max(self.min_width, text_x + max((max(f_on.measure(lbl), f_off.measure(lbl)) for lbl in self.labels),
                                             default=0) + pad + px(8))
        h = len(self.items) * (self.row_h + self.gap) - self.gap
        self.configure(width=w, height=max(1, h))
        focused = has_focus(self)
        for i, (lbl, ic) in enumerate(self.items):
            y = i * (self.row_h + self.gap)
            on = i == self.selected
            if on:
                round_rect(self, 1, y + 1, w - 1, y + self.row_h - 1, px(8), fill=c["seg_on"],
                           outline=c["accent"] if focused else c["border"], width=2 if focused else 1)
                round_rect(self, px(4), y + px(9), px(7), y + self.row_h - px(9), px(1.5), fill=c["accent"],
                           outline=c["accent"])
            elif i == self.hover:
                round_rect(self, 1, y + 1, w - 1, y + self.row_h - 1, px(8), fill=c["divider"], outline=c["divider"])
            iy = y + (self.row_h - isz) / 2
            if ic.startswith("tile:"):
                letters, color = t.agent_tile(ic[5:])
                round_rect(self, pad, iy, pad + isz, iy + isz, px(5), fill=color, outline=color)
                self.create_text(pad + isz / 2, iy + isz / 2, text=letters, font=t.fonts["tile_small"],
                                 fill="#FFFFFF")
            else:
                icon(self, ic, pad, iy, isz, c["text"] if on else c["seg_text"], width=px(1.6))
            self.create_text(text_x, y + self.row_h / 2, text=lbl, anchor="w", font=f_on if on else f_off,
                             fill=c["text"] if on else c["seg_text"])


class SearchBox(tk.Frame):
    def __init__(self, master, theme: Theme, placeholder: str, on_change: Callable[[str], None], width: int = 320):
        self.t = theme
        c = theme.c
        super().__init__(master, bg=c["input_bg"], highlightthickness=1, highlightbackground=c["input_border"],
                         highlightcolor=c["accent"], width=theme.px(width), height=theme.px(36))
        self.pack_propagate(False)
        self.placeholder = placeholder
        self.on_change = on_change
        ic = tk.Canvas(self, width=theme.px(18), height=theme.px(18), bg=c["input_bg"], highlightthickness=0)
        icon(ic, "search", 0, 0, theme.px(16), c["faint"], width=theme.px(1.7))
        ic.pack(side="left", padx=(theme.px(10), theme.px(6)))
        self.var = tk.StringVar()
        self.entry = tk.Entry(self, textvariable=self.var, relief="flat", bd=0, bg=c["input_bg"], fg=c["faint"],
                              insertbackground=c["text"], font=theme.fonts["body"], highlightthickness=0)
        self.entry.pack(side="left", fill="both", expand=True, padx=(0, theme.px(8)))
        self.count = tk.Label(self, text="", bg=c["input_bg"], fg=c["faint"], font=theme.fonts["small"])
        self.count.pack(side="right", padx=(0, theme.px(10)))
        self._showing_placeholder = False
        self._show_placeholder()
        self.entry.bind("<FocusIn>", self._focus_in)
        self.entry.bind("<FocusOut>", lambda e: self._show_placeholder())
        self.entry.bind("<Escape>", self._escape)
        self.var.trace_add("write", lambda *a: self._changed())

    def _escape(self, _e=None) -> str:
        # "break": the window's own <Escape> (close) must not run too once the box has been cleared
        self.clear()
        return "break"

    def value(self) -> str:
        return "" if self._showing_placeholder else self.var.get().strip()

    def clear(self):
        self._showing_placeholder = False
        self.var.set("")
        self.master.focus_set()

    def set_count(self, text: str):
        self.count.configure(text=text)

    def focus(self):
        self.entry.focus_set()

    def _show_placeholder(self):
        if not self.var.get():
            self._showing_placeholder = True
            self.entry.configure(fg=self.t.c["faint"])
            self.var.set(self.placeholder)

    def _focus_in(self, _e):
        if self._showing_placeholder:
            self._showing_placeholder = False
            self.var.set("")
            self.entry.configure(fg=self.t.c["text"])

    def _changed(self):
        if not self._showing_placeholder:
            self.on_change(self.var.get().strip())


class Tooltip:
    """Hover tip. bind=False: the owner calls show()/hide() itself (the session list, per row)."""

    def __init__(self, widget: tk.Misc, theme: Theme, text_fn: Callable[[], str | None], delay: int = 500,
                 bind: bool = True):
        self.w, self.t, self.text_fn, self.delay = widget, theme, text_fn, delay
        self.tip: tk.Toplevel | None = None
        self.job = None
        if bind:
            widget.bind("<Enter>", self._schedule, add="+")
            widget.bind("<Leave>", self.hide, add="+")
            widget.bind("<ButtonPress>", self.hide, add="+")

    def _schedule(self, _e=None):
        self._cancel()
        self.job = self.w.after(self.delay, self.show)

    def _cancel(self):
        if self.job:
            self.w.after_cancel(self.job)
            self.job = None

    def show(self, text: str | None = None, x: int | None = None, y: int | None = None):
        self.hide()
        text = text if text is not None else self.text_fn()
        if not text:
            return
        c = self.t.c
        self.tip = tk.Toplevel(self.w)
        self.tip.wm_overrideredirect(True)
        self.tip.configure(bg=c["border"])
        tk.Label(self.tip, text=text, justify="left", bg=c["window"], fg=c["text"], font=self.t.fonts["small"],
                 padx=self.t.px(10), pady=self.t.px(6), wraplength=self.t.px(520)).pack(padx=1, pady=1)
        px = x if x is not None else self.w.winfo_rootx() + self.t.px(8)
        py = y if y is not None else self.w.winfo_rooty() + self.w.winfo_height() + self.t.px(4)
        if x is None and y is None:
            px, py = self._inside_window(px, py)
        self.tip.wm_geometry(f"+{px}+{py}")

    def _inside_window(self, px: int, py: int) -> tuple[int, int]:
        """For a widget low in its window (the footer's buttons), the tip goes above it, not off the
        window's bottom edge (or the screen's, when maximized); and it ends at the window's right edge."""
        assert self.tip is not None
        self.tip.update_idletasks()
        top = self.w.winfo_toplevel()
        tw, th = self.tip.winfo_reqwidth(), self.tip.winfo_reqheight()
        right = top.winfo_rootx() + top.winfo_width()
        if self.w.winfo_rooty() + self.w.winfo_height() > top.winfo_rooty() + top.winfo_height() * 3 // 4:
            py = self.w.winfo_rooty() - th - self.t.px(4)
        if px + tw > right:
            px = max(top.winfo_rootx(), right - tw - self.t.px(8))
        return px, py

    def hide(self, _e=None):
        self._cancel()
        if self.tip is not None:
            self.tip.destroy()
            self.tip = None


class LinkLabel(tk.Label):
    """A text link that opens `url` in the browser (or mail client, for mailto:) on click, Enter or Space.
    Underlined while hovered or focused; the tooltip shows where it goes."""

    def __init__(self, master, theme: Theme, text: str, url: str, font: tkfont.Font | None = None,
                 bg: str | None = None):
        self._plain = font or theme.fonts["body"]
        self._under = self._plain.copy()
        self._under.configure(underline=True)
        super().__init__(master, text=text, font=self._plain, fg=theme.c["link"], bg=bg or theme.c["window"],
                         cursor="hand2", takefocus=1, highlightthickness=0, bd=0, padx=0, pady=0)
        self.url = url
        for seq in ("<Enter>", "<FocusIn>"):
            self.bind(seq, lambda e: self.configure(font=self._under), add="+")
        for seq in ("<Leave>", "<FocusOut>"):
            self.bind(seq, lambda e: self.configure(font=self._plain), add="+")
        for seq in ("<Button-1>", "<Return>", "<space>"):
            self.bind(seq, self.open)
        Tooltip(self, theme, lambda: url.removeprefix("mailto:"))

    def open(self, _e=None) -> str:
        import webbrowser

        webbrowser.open(self.url)
        return "break"


class CheckRow(tk.Frame):
    """A checkbox drawn like the ones in the session list, with a label and an optional hint.
    Keyboard: Tab to it, Space to toggle. set_enabled(False) greys it out and ignores clicks."""

    def __init__(self, master, theme: Theme, text: str, value: bool, hint: str = "",
                 on_change: Callable[[bool], None] | None = None):
        c = theme.c
        super().__init__(master, bg=c["window"], cursor="hand2")
        self.t, self.value, self.on_change, self.enabled = theme, value, on_change, True
        self.box = tk.Canvas(self, width=theme.px(24), height=theme.px(24), bg=c["window"], highlightthickness=0,
                             takefocus=1)
        self.box.grid(row=0, column=0, sticky="n")
        self.label = tk.Label(self, text=text, font=theme.fonts["body"], fg=c["text"], bg=c["window"], anchor="w")
        self.label.grid(row=0, column=1, sticky="w", padx=(theme.px(8), 0))
        self.hint = None
        if hint:
            self.hint = tk.Label(self, text=hint, font=theme.fonts["small"], fg=c["muted"], bg=c["window"],
                                 anchor="w", justify="left", wraplength=theme.px(470))
            self.hint.grid(row=1, column=1, sticky="w", padx=(theme.px(8), 0))
        for w in (self, self.box, *self.winfo_children()):
            w.bind("<Button-1>", self._click)
        self.box.bind("<space>", self._key)
        self.box.bind("<FocusIn>", lambda e: self.draw())
        self.box.bind("<FocusOut>", lambda e: self.draw())
        self.draw()

    def _click(self, _e=None):
        if not self.enabled:
            return
        self.box.focus_set()
        self.toggle()

    def _key(self, _e=None) -> str:
        if self.enabled:
            self.toggle()
        return "break"

    def toggle(self):
        self.value = not self.value
        self.draw()
        if self.on_change:
            self.on_change(self.value)

    def set_value(self, value: bool):
        self.value = bool(value)
        self.draw()

    def set_enabled(self, enabled: bool):
        self.enabled = enabled
        c = self.t.c
        self.label.configure(fg=c["text"] if enabled else c["faint"])
        for w in (self, self.box, self.label, *([self.hint] if self.hint else [])):
            w.configure(cursor="hand2" if enabled else "arrow")
        self.box.configure(takefocus=1 if enabled else 0)
        self.draw()

    def draw(self):
        cv, t = self.box, self.t
        cv.delete("all")
        o, s = t.px(3), t.px(18)
        on = self.value
        accent = t.c["accent"] if self.enabled else t.c["faint"]
        if has_focus(cv) and self.enabled:
            round_rect(cv, 1, 1, o + s + t.px(2), o + s + t.px(2), t.px(6), fill="", outline=t.c["accent"], width=2)
        round_rect(cv, o, o, o + s, o + s, t.px(4), fill=accent if on else t.c["window"],
                   outline=accent if on else t.c["check_border"], width=max(1, t.px(1.3)))
        if on:
            icon(cv, "check", o + t.px(1), o + t.px(1), s - t.px(2), t.c["on_accent"], width=t.px(2.2))


class ChoiceButton(RoundButton):
    """A dropdown: the chosen label on a button, the choices in a menu under it. `.value` is the chosen
    value (any hashable, None too)."""

    def __init__(self, master, theme: Theme, choices: list[tuple[object, str]], value: object,
                 on_change: Callable[[object], None] | None = None, height: int = 34,
                 font: tkfont.Font | None = None, min_width: int = 0):
        self.choices, self.value, self.on_change = list(choices), value, on_change
        self._var: tk.StringVar | None = None
        super().__init__(master, theme, self._label(value), self._open, dropdown=True, height=height,
                         font=font or theme.fonts["body"], min_width=min_width)

    def _label(self, value: object) -> str:
        for v, label in self.choices:
            if v == value:
                return label
        return str(value)

    def set_value(self, value: object, choices: list[tuple[object, str]] | None = None):
        if choices is not None:
            self.choices = list(choices)
        self.value = value
        self.configure_button(text=self._label(value))

    def _open(self):
        c = self.t.c
        menu = tk.Menu(self, tearoff=0, font=self.t.fonts["body"], bg=c["window"], fg=c["text"],
                       activebackground=c["row_focus"], activeforeground=c["text"], selectcolor=c["accent"])
        self._var = tk.StringVar(master=self, value="")
        for i, (v, label) in enumerate(self.choices):
            if v == self.value:
                self._var.set(str(i))
            menu.add_radiobutton(label=label, value=str(i), variable=self._var, command=lambda v=v: self._chosen(v))
        try:
            menu.tk_popup(self.winfo_rootx(), self.winfo_rooty() + self.winfo_height() + self.t.px(4))
        finally:
            menu.grab_release()

    def _chosen(self, value: object):
        self.set_value(value)
        if self.on_change:
            self.on_change(value)
