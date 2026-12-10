"""Build the website (GitHub Pages) into a folder.

    python site/build.py OUT_DIR [--tag vX.Y.Z] [--date YYYY-MM-DD] [--base URL]

The page links straight to the release files, so it is built for one release: --tag (default: the
version in the source) and its --date. The Pages workflow passes the latest published release.
Optional search-engine verification tags go in site/verification.html (one <meta> per line).
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"
BASE = "https://scherbakovmike.github.io/clai-reopen/"
COPY = {  # served name: source
    "icon.svg": ROOT / "packaging/icons/clai-reopen.svg",
    "icon.png": ROOT / "packaging/icons/clai-reopen.png",
    "social-preview.png": ROOT / "docs/images/social-preview.png",
    "demo-light.gif": ROOT / "docs/images/demo-light.gif",
    "demo-dark.gif": ROOT / "docs/images/demo-dark.gif",
}


def source_version() -> str:
    text = (ROOT / "src/clai_reopen/__init__.py").read_text("utf-8")
    m = re.search(r'^__version__ = "([^"]+)"', text, re.M)
    if not m:
        raise SystemExit("no __version__ in src/clai_reopen/__init__.py")
    return m.group(1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--tag", default="")
    ap.add_argument("--date", default="")
    ap.add_argument("--base", default=BASE)
    args = ap.parse_args()
    tag = args.tag or f"v{source_version()}"
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        raise SystemExit(f"not a release tag: {tag!r}")
    version = tag[1:]
    date = args.date or dt.date.today().isoformat()
    base = args.base if args.base.endswith("/") else args.base + "/"

    out = Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    verification = SITE / "verification.html"
    values = {
        "BASE": base,
        "VERSION": version,
        "RELEASE_DATE": date,
        "DL": f"https://github.com/ScherbakovMike/clai-reopen/releases/download/{tag}",
        "VERIFICATION": verification.read_text("utf-8").strip() if verification.exists() else "",
    }
    page = (SITE / "index.html").read_text("utf-8")
    for key, value in values.items():
        page = page.replace("{{" + key + "}}", value)
    left = re.findall(r"\{\{[A-Z_]+\}\}", page)
    if left:
        raise SystemExit(f"unfilled placeholders: {sorted(set(left))}")
    (out / "index.html").write_text(page, "utf-8", newline="\n")
    for name, src in COPY.items():
        shutil.copyfile(src, out / name)
    (out / "robots.txt").write_text(f"User-agent: *\nAllow: /\n\nSitemap: {base}sitemap.xml\n", "utf-8", newline="\n")
    (out / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"  <url><loc>{base}</loc><lastmod>{dt.date.today().isoformat()}</lastmod></url>\n"
        "</urlset>\n", "utf-8", newline="\n")
    (out / ".nojekyll").write_text("", "utf-8")
    print(f"built {out} for {tag} ({date}), base {base}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
