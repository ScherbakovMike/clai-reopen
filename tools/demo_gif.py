"""Dev tool (Windows): record the README/website demo of the window as an animated GIF (+ MP4).

    python tools/demo_gif.py OUT_DIR [--theme light|dark] [--scale 2] [--width 0]

The window runs in demo mode (made-up sessions) and is captured frame by frame with PrintWindow, so only
this app's own window is recorded and the screen may even be locked. A drawn pointer shows the clicks.
Reopen goes through the window's real code path with the launcher stubbed out: nothing is launched and
nothing is written outside a temporary folder; the window shows what it shows after a real Reopen.
The window is drawn at --scale (2 = 200%, whatever this screen uses), so the GIF stays sharp on 4K
screens; --width scales the result (0 = as drawn).
Needs Pillow; the MP4 also needs ffmpeg on PATH.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "src"))

_tmp = tempfile.mkdtemp(prefix="clai-reopen-demo-")
os.environ["CLAI_REOPEN_CONFIG_DIR"] = str(Path(_tmp) / "config")
os.environ["CLAI_REOPEN_STATE_DIR"] = str(Path(_tmp) / "state")
os.environ.setdefault("CLAI_REOPEN_LANGUAGE", "en")

from capture_window import capture  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

import clai_reopen.gui.app as app_mod  # noqa: E402
import clai_reopen.launch as launch_mod  # noqa: E402
from clai_reopen.gui.app import App, _dpi_aware  # noqa: E402

user32 = ctypes.WinDLL("user32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
DWMWA_EXTENDED_FRAME_BOUNDS = 9

# the captions, one per scene
CAPTIONS = [
    "After a restart, clai-reopen shows the sessions that were open",
    "Uncheck the ones you don't need",
    "Click Reopen. Each session opens in its own terminal tab, in its folder",
]


def frame_bounds(hwnd) -> tuple[int, int]:
    r = wintypes.RECT()
    dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r),
                                 ctypes.sizeof(r))
    return r.left, r.top


class Recorder:
    def __init__(self, root: tk.Tk, app: App, out: Path, width: int, dark: bool):
        self.root, self.app, self.out, self.width, self.dark = root, app, out, width, dark
        self.hwnd = user32.GetParent(root.winfo_id())
        self.frames: list[tuple[Image.Image, int]] = []
        self.pointer = (0.0, 0.0)
        self.caption = ""
        self._shot = out / "_frame.png"
        self._last: Image.Image | None = None

    def settle(self, n=6):
        for _ in range(n):
            self.root.update()
            time.sleep(0.02)

    def at(self, widget, fx=0.5, fy=0.5) -> tuple[float, float]:
        """A point on a widget, in the recorded image's pixels (the window's inside, from its top left)."""
        return (widget.winfo_rootx() - self.root.winfo_rootx() + widget.winfo_width() * fx,
                widget.winfo_rooty() - self.root.winfo_rooty() + widget.winfo_height() * fy)

    def row_check(self, title_part: str) -> tuple[float, float]:
        lst = self.app.list
        i = next(i for i, r in enumerate(lst.items) if getattr(r, "cand", None) and title_part in r.cand.title)
        y1, y2, _ = next(g for g in lst.geom if g[2] == i)
        px = self.app.t.px
        cx, cy = self.at(lst.canvas, 0, 0)
        return cx + px(28 + 9), cy + (y1 - lst.canvas.canvasy(0)) + px(12 + 2 + 9)

    def grab(self) -> Image.Image:
        """The window's inside: the title bar is cut off (Windows tints it with whatever is behind it)."""
        capture(self.hwnd, str(self._shot))
        left, top = frame_bounds(self.hwnd)
        x, y = self.root.winfo_rootx() - left, self.root.winfo_rooty() - top
        img = Image.open(self._shot).convert("RGB")
        self._last = img.crop((x, y, x + self.root.winfo_width(), y + self.root.winfo_height()))
        return self._last

    def compose(self, img: Image.Image, click: float = 0.0) -> Image.Image:
        s = self.app.t.scale
        band = int(64 * s)
        bg = (24, 26, 31) if self.dark else (244, 245, 247)
        fg = (236, 238, 242) if self.dark else (28, 31, 38)
        line = (58, 62, 70) if self.dark else (214, 217, 223)
        out = Image.new("RGB", (img.width + 2, img.height + band + 1), bg)
        out.paste(img, (1, band))
        d = ImageDraw.Draw(out)
        d.rectangle((0, band - 1, out.width - 1, out.height - 1), outline=line)
        font = ImageFont.truetype("segoeuib.ttf", int(19 * s))
        tw = d.textlength(self.caption, font=font)
        d.text(((img.width - tw) / 2, band / 2), self.caption, font=font, fill=fg, anchor="lm")
        x, y = self.pointer
        x, y = x + 1, y + band
        if click:
            r = 18 * s * click
            d.ellipse((x - r, y - r, x + r, y + r), outline=(37, 99, 235), width=max(2, int(3 * s)))
        k = 1.15 * s
        arrow = [(0, 0), (0, 17), (4.5, 13), (7.5, 20), (10, 19), (7, 12.2), (12.5, 12.2)]
        d.polygon([(x + ax * k, y + ay * k) for ax, ay in arrow], fill=(255, 255, 255), outline=(0, 0, 0),
                  width=max(1, int(1.2 * s)))
        if not self.width or self.width == out.width:
            return out
        h = round(out.height * self.width / out.width)
        return out.resize((self.width, h), Image.LANCZOS)

    def hold(self, ms: int, click: float = 0.0, fresh: bool = True):
        img = self.grab() if fresh or self._last is None else self._last
        self.frames.append((self.compose(img, click), ms))

    def glide(self, to: tuple[float, float], ms: int = 700, steps: int = 12):
        x0, y0 = self.pointer
        img = self.grab()
        for k in range(1, steps + 1):
            t = k / steps
            e = t * t * (3 - 2 * t)  # ease in and out
            self.pointer = (x0 + (to[0] - x0) * e, y0 + (to[1] - y0) * e)
            self.frames.append((self.compose(img), ms // steps))

    def save(self, name: str) -> Path:
        gif = self.out / f"{name}.gif"
        imgs = [f for f, _ in self.frames]
        pal = imgs[0].quantize(colors=256, method=Image.Quantize.MEDIANCUT)
        q = [im.quantize(palette=pal, dither=Image.Dither.NONE) for im in imgs]
        q[0].save(gif, save_all=True, append_images=q[1:], duration=[d for _, d in self.frames], loop=0,
                  optimize=True, disposal=1)
        self._shot.unlink(missing_ok=True)
        if shutil.which("ffmpeg"):
            tmp = self.out / "_mp4"
            tmp.mkdir(exist_ok=True)
            lines = []
            for i, (im, d) in enumerate(self.frames):
                p = tmp / f"{i:04d}.png"
                im.save(p)
                lines += [f"file '{p.name}'", f"duration {d / 1000:.3f}"]
            lines.append(f"file '{len(self.frames) - 1:04d}.png'")
            (tmp / "list.txt").write_text("\n".join(lines) + "\n", "utf-8")
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", "list.txt",
                            "-vf", "fps=30,scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p", "-movflags", "+faststart", "-c:v", "libx264",
                            "-crf", "24", str((self.out / f"{name}.mp4").resolve())], cwd=tmp, check=True)
            shutil.rmtree(tmp)
        return gif


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--theme", default="light", choices=["light", "dark"])
    ap.add_argument("--scale", type=float, default=2.0)
    ap.add_argument("--width", type=int, default=0)
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    # Reopen without launching: the launcher and the pre-launch re-check are stubbed out
    launch_mod.open_sessions = lambda cands, cfg, cmds, **kw: [f"opened {c.session_id[:8]}" for c in cands]
    app_mod.recheck_before_launch = lambda cands, epochs: {}

    _dpi_aware()
    root = tk.Tk(className="clai-reopen")
    root.tk.call("tk", "scaling", args.scale * 96 / 72)  # the window's scale is 1 inch / 96 px
    app = App(root, demo=True, theme=args.theme, view=0)
    for _ in range(300):
        root.update()
        if not app.scanning and app.scans:
            break
        time.sleep(0.02)
    w, h = (int(v * app.t.scale) for v in (1000, 760))
    root.geometry(f"{w}x{h}+40+40")
    rec = Recorder(root, app, out, args.width, args.theme == "dark")
    rec.settle(20)

    rec.pointer = rec.at(app.list.canvas, 0.62, 0.35)
    rec.caption = CAPTIONS[0]
    rec.hold(3200)

    rec.caption = CAPTIONS[1]
    target = rec.row_check("onboarding guide")
    rec.glide(target, 800)
    rec.hold(250, click=0.6, fresh=False)
    row = next(r for r in app.list.items if getattr(r, "cand", None) and "onboarding guide" in r.cand.title)
    app.list._toggle(app.list.items.index(row))
    rec.settle()
    rec.hold(150, click=1.0)
    rec.hold(1400)

    rec.caption = CAPTIONS[2]
    btn = app.open_btn
    rec.glide(rec.at(btn, 0.5, 0.55), 900)
    btn._set(hover=True)
    rec.settle(3)
    rec.hold(400)
    btn._set(pressed=True)
    rec.settle(3)
    rec.hold(160, click=0.6)
    btn._set(pressed=False)
    app.demo = False  # from here the window's real Reopen path runs (with the launcher stubbed out)
    app.open_selected()
    rec.settle(3)
    rec.hold(500, click=1.0)
    for _ in range(200):
        root.update()
        if not app.busy:
            break
        time.sleep(0.02)
    btn._set(hover=False)
    rec.settle(8)
    rec.pointer = (rec.pointer[0] - 60 * app.t.scale, rec.pointer[1] - 90 * app.t.scale)
    rec.hold(4200)

    gif = rec.save(f"demo-{args.theme}")
    root.destroy()
    shutil.rmtree(_tmp, ignore_errors=True)
    print(gif, f"{gif.stat().st_size / 1e6:.2f} MB", len(rec.frames), "frames")
    return 0


if __name__ == "__main__":
    sys.exit(main())
