"""The tray icon's pixels: the app's own .ico (the one the executables carry), read without Pillow.

The .ico holds PNG images at 16-256 px (packaging/make_icons.py writes it); each platform takes the sizes
it needs from it, so the tray shows exactly the app icon.
"""

from __future__ import annotations

import struct
import zlib
from importlib.resources import files
from pathlib import Path

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def ico_path() -> Path:
    """The app icon file shipped with the package (also in the PyInstaller builds)."""
    return Path(str(files("clai_reopen.gui") / "icons" / "clai-reopen.ico"))


def ico_pngs(data: bytes) -> dict[int, bytes]:
    """The PNG images of an .ico by size (square icons). BMP entries are skipped."""
    out: dict[int, bytes] = {}
    if len(data) < 6:
        return out
    _, kind, count = struct.unpack_from("<HHH", data, 0)
    if kind != 1:
        raise ValueError("not an icon file")
    for i in range(count):
        at = 6 + 16 * i
        if at + 16 > len(data):
            break
        w, _h, _, _, _, _, size, off = struct.unpack_from("<BBBBHHII", data, at)
        img = data[off:off + size]
        if img.startswith(PNG_MAGIC):
            out[w or 256] = img
    return out


def png_rgba(png: bytes) -> tuple[int, int, bytes]:
    """Decode an 8-bit RGBA or RGB, non-interlaced PNG (what Pillow writes for our icons) to RGBA bytes."""
    if not png.startswith(PNG_MAGIC):
        raise ValueError("not a PNG")
    pos, idat = 8, []
    width = height = depth = ctype = interlace = -1
    while pos + 8 <= len(png):
        n, typ = struct.unpack_from(">I4s", png, pos)
        chunk = png[pos + 8:pos + 8 + n]
        pos += 12 + n
        if typ == b"IHDR":
            width, height, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", chunk)
        elif typ == b"IDAT":
            idat.append(chunk)
        elif typ == b"IEND":
            break
    if depth != 8 or ctype not in (2, 6) or interlace != 0:
        raise ValueError(f"unsupported PNG (bit depth {depth}, colour type {ctype}, interlace {interlace})")
    bpp = 4 if ctype == 6 else 3
    raw = zlib.decompress(b"".join(idat))
    stride = width * bpp
    out = bytearray()
    prev = bytearray(stride)
    for y in range(height):
        start = y * (stride + 1)
        f, line = raw[start], bytearray(raw[start + 1:start + 1 + stride])
        for x in range(stride):
            a = line[x - bpp] if x >= bpp else 0
            b = prev[x]
            if f == 1:
                line[x] = (line[x] + a) & 0xFF
            elif f == 2:
                line[x] = (line[x] + b) & 0xFF
            elif f == 3:
                line[x] = (line[x] + ((a + b) >> 1)) & 0xFF
            elif f == 4:
                c = prev[x - bpp] if x >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 0xFF
            elif f != 0:
                raise ValueError(f"bad PNG filter {f}")
        out += line if bpp == 4 else b"".join(bytes(line[i:i + 3]) + b"\xff" for i in range(0, stride, 3))
        prev = line
    return width, height, bytes(out)


def argb32(png: bytes) -> tuple[int, int, bytes]:
    """(width, height, pixels) with each pixel as A, R, G, B bytes: the StatusNotifierItem pixmap format."""
    w, h, rgba = png_rgba(png)
    out = bytearray(len(rgba))
    out[0::4], out[1::4], out[2::4], out[3::4] = rgba[3::4], rgba[0::4], rgba[1::4], rgba[2::4]
    return w, h, bytes(out)
