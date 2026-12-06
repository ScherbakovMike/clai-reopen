"""Draw the clai-reopen icon and write every format the project uses. Run after changing the design:

    uv run --with pillow python packaging/make_icons.py

The icon: a blue rounded square with a white terminal prompt (>_) inside a circular "reopen" arrow.
Sizes of 32 px and less get a simplified drawing (just a bigger >_), so the prompt stays readable.

Writes (all committed, so builds need no Pillow):
  packaging/icons/clai-reopen.ico     Windows executables (16-256 px)
  packaging/icons/clai-reopen.icns    macOS app bundle (16-1024 px, Apple icon grid with a shadow)
  packaging/icons/clai-reopen.png     512 px, for the README and Linux desktop files
  packaging/icons/clai-reopen.svg     the same drawing as a vector
  src/clai_reopen/gui/icons/icon-<n>.png   window/taskbar icon loaded by the GUI at runtime
  src/clai_reopen/gui/icons/clai-reopen.ico   the same .ico, for the tray icon (clai_reopen.tray)
  packaging/msi/banner.bmp, dialog.bmp       the Windows installer's banner and welcome/finish pictures
                                             (only these with --msi)
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "packaging" / "icons"
MSI = ROOT / "packaging" / "msi"
GUI = ROOT / "src" / "clai_reopen" / "gui" / "icons"

TOP, BOTTOM = (0x5B, 0x8C, 0xFF), (0x1D, 0x45, 0xC4)  # gradient, top-left -> bottom-right
WHITE = (255, 255, 255, 255)
SS = 4  # supersampling factor

# geometry on a 1024 grid -------------------------------------------------------------------------
ARC_R, ARC_W = 318, 74          # circular arrow: centre-line radius, stroke
ARC_TAIL, ARC_HEAD = 232, 322  # degrees clockwise from 3 o'clock (y down). The stroke runs the long way
                                # round, from the head (upper right) clockwise to the tail (upper left); the
                                # head points counter-clockwise, over the top: a "reopen" turn
HEAD_W, HEAD_L = 2.75, 1.9      # arrow head width/length as multiples of ARC_W
FULL_PROMPT = {"chev": [(392, 400), (502, 510), (392, 620)], "under": [(548, 620), (652, 620)], "w": 66}
SMALL_PROMPT = {"chev": [(262, 282), (492, 512), (262, 742)], "under": [(562, 742), (782, 742)], "w": 128}


def squircle_mask(size: int, margin: float, radius: float) -> Image.Image:
    m = Image.new("L", (size, size), 0)
    ImageDraw.Draw(m).rounded_rectangle([margin, margin, size - margin, size - margin], radius=radius, fill=255)
    return m


def gradient(size: int) -> Image.Image:
    small = Image.new("RGB", (64, 64))
    px = small.load()
    for y in range(64):
        for x in range(64):
            t = (x + y) / 126
            px[x, y] = tuple(round(a + (b - a) * t) for a, b in zip(TOP, BOTTOM, strict=True))
    return small.resize((size, size), Image.BICUBIC)


def stroke(d: ImageDraw.ImageDraw, pts: list, w: float) -> None:
    """Polyline with round caps and joins."""
    d.line(pts, fill=WHITE, width=round(w), joint="curve")
    for x, y in (pts[0], pts[-1]):
        d.ellipse([x - w / 2, y - w / 2, x + w / 2, y + w / 2], fill=WHITE)


def arrow_head(cx: float, cy: float, r: float, ang: float, w: float) -> list:
    """Triangle at angle `ang` on the circle, pointing counter-clockwise (the way the arrow turns)."""
    a = math.radians(ang)
    px, py = cx + r * math.cos(a), cy + r * math.sin(a)
    tx, ty = math.sin(a), -math.cos(a)        # counter-clockwise tangent (y down)
    nx, ny = math.cos(a), math.sin(a)         # outward normal
    hw, hl = HEAD_W * w / 2, HEAD_L * w
    return [(px + nx * hw, py + ny * hw), (px - nx * hw, py - ny * hw), (px + tx * hl, py + ty * hl)]


def draw(size: int, simple: bool, apple: bool = False) -> Image.Image:
    """The icon at `size` px. apple=True: Apple's grid (824 of 1024 used) plus a soft shadow."""
    S = size * SS
    k = S / 1024
    margin = (100 if apple else 40) * k
    radius = (185 if apple else 210) * k
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    if apple:
        sh = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        sh.putalpha(squircle_mask(S, margin, radius).point(lambda v: v * 0.35))
        sh = sh.transform(sh.size, Image.AFFINE, (1, 0, 0, 0, 1, -12 * k)).filter(ImageFilter.GaussianBlur(14 * k))
        img.alpha_composite(sh)
    body = gradient(S).convert("RGBA")
    body.putalpha(squircle_mask(S, margin, radius))
    img.alpha_composite(body)

    # glyphs, scaled into the square (the apple grid square is smaller)
    inner = (S - 2 * margin) / (1024 - 80)

    def p(x, y):
        return (margin + (x - 40) * inner, margin + (y - 40) * inner)

    d = ImageDraw.Draw(img)
    if not simple:
        c, r, w = p(512, 512), ARC_R * inner, ARC_W * inner
        # PIL draws clockwise from start to end; start 2 degrees inside the head so no square end shows
        d.arc([c[0] - r - w / 2, c[1] - r - w / 2, c[0] + r + w / 2, c[1] + r + w / 2],
              ARC_HEAD - 2, ARC_TAIL, fill=WHITE, width=round(w))
        a = math.radians(ARC_TAIL)
        tail = (c[0] + r * math.cos(a), c[1] + r * math.sin(a))
        d.ellipse([tail[0] - w / 2, tail[1] - w / 2, tail[0] + w / 2, tail[1] + w / 2], fill=WHITE)
        d.polygon(arrow_head(c[0], c[1], r, ARC_HEAD, w), fill=WHITE)
    g = SMALL_PROMPT if simple else FULL_PROMPT
    stroke(d, [p(*q) for q in g["chev"]], g["w"] * inner)
    stroke(d, [p(*q) for q in g["under"]], g["w"] * inner)
    return img.resize((size, size), Image.LANCZOS)


def svg() -> str:
    """The full drawing as SVG (same geometry as draw(), 1024 grid)."""
    cx = cy = 512
    r, w = ARC_R, ARC_W

    def pt(ang):
        a = math.radians(ang)
        return f"{cx + r * math.cos(a):.1f} {cy + r * math.sin(a):.1f}"

    head = " ".join(f"{x:.1f},{y:.1f}" for x, y in arrow_head(cx, cy, r, ARC_HEAD, w))
    large = 1 if (ARC_TAIL - ARC_HEAD + 2) % 360 > 180 else 0
    chev = " ".join(f"{x},{y}" for x, y in FULL_PROMPT["chev"])
    (ux1, uy1), (ux2, uy2) = FULL_PROMPT["under"]
    hex_ = "#{:02X}{:02X}{:02X}".format
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" width="1024" height="1024">
  <title>clai-reopen</title>
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="{hex_(*TOP)}"/>
      <stop offset="1" stop-color="{hex_(*BOTTOM)}"/>
    </linearGradient>
  </defs>
  <rect x="40" y="40" width="944" height="944" rx="210" fill="url(#bg)"/>
  <g fill="none" stroke="#FFFFFF" stroke-linecap="round" stroke-linejoin="round">
    <path d="M {pt(ARC_HEAD - 2)} A {r} {r} 0 {large} 1 {pt(ARC_TAIL)}" stroke-width="{w}"/>
    <polyline points="{chev}" stroke-width="{FULL_PROMPT['w']}"/>
    <line x1="{ux1}" y1="{uy1}" x2="{ux2}" y2="{uy2}" stroke-width="{FULL_PROMPT['w']}"/>
  </g>
  <polygon points="{head}" fill="#FFFFFF"/>
</svg>
"""


def msi_bitmaps() -> None:
    """WiX UI pictures. dialog.bmp (493x312) fills the welcome and finish pages, whose text starts 180 px
    from the left on white: a band of the icon's gradient with the icon on the left, white elsewhere.
    banner.bmp (493x58) heads the other pages, with black text on the left: white, the icon on the right."""
    MSI.mkdir(parents=True, exist_ok=True)
    dialog = Image.new("RGB", (493, 312), (255, 255, 255))
    band = gradient(312).resize((164, 312), Image.BICUBIC)
    dialog.paste(band, (0, 0))
    big = draw(112, simple=False)
    shadow = Image.new("RGBA", big.size, (0, 0, 0, 0))
    shadow.putalpha(big.getchannel("A").point(lambda a: a * 0.35))
    shadow = shadow.filter(ImageFilter.GaussianBlur(6))
    canvas = dialog.convert("RGBA")
    canvas.alpha_composite(shadow, (26, 104))
    canvas.alpha_composite(big, (26, 100))
    canvas.convert("RGB").save(MSI / "dialog.bmp")
    banner = Image.new("RGBA", (493, 58), (255, 255, 255, 255))
    banner.alpha_composite(draw(40, simple=False), (493 - 40 - 12, 9))
    banner.convert("RGB").save(MSI / "banner.bmp")


def main() -> None:
    if "--msi" in sys.argv[1:]:
        msi_bitmaps()
        print("installer pictures written to", MSI)
        return
    OUT.mkdir(parents=True, exist_ok=True)
    GUI.mkdir(parents=True, exist_ok=True)

    def icon(n, apple=False):
        return draw(n, simple=n <= 32, apple=apple)

    ico_sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    imgs = {n: icon(n) for n in ico_sizes}
    for ico in (OUT / "clai-reopen.ico", GUI / "clai-reopen.ico"):  # Pillow stores each size as a PNG
        imgs[256].save(ico, sizes=[(n, n) for n in ico_sizes], append_images=[imgs[n] for n in ico_sizes if n != 256])
    icns = [icon(n, apple=True) for n in (16, 32, 64, 128, 256, 512, 1024)]
    icns[-1].save(OUT / "clai-reopen.icns", append_images=icns[:-1])
    icon(512).save(OUT / "clai-reopen.png", optimize=True)
    (OUT / "clai-reopen.svg").write_text(svg(), encoding="utf-8")
    for n in (16, 32, 48, 64, 256):
        imgs[n].save(GUI / f"icon-{n}.png", optimize=True)
    preview = Image.new("RGBA", (16 + 32 + 48 + 64 + 128 + 256 + 7 * 16, 256 + 32), (240, 240, 240, 255))
    x = 16
    for n in (16, 32, 48, 64, 128, 256):
        preview.alpha_composite(imgs[n], (x, 16 + 256 - n))
        x += n + 16
    (ROOT / "build").mkdir(exist_ok=True)
    preview.save(ROOT / "build" / "icon-preview.png")  # every size side by side, to eyeball (git-ignored)
    msi_bitmaps()
    print("icons written to", OUT, "and", GUI)


if __name__ == "__main__":
    main()
