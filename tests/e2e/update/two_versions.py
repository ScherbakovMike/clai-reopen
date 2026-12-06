"""Build and package two versions for the update tests: A (this version) and B (the next patch version, with
its own executables), as release files in <out>/A and <out>/B.

    python tests/e2e/update/two_versions.py --out e2e [--msi] [--linux-packages]

Prints the versions, and adds VERSION_A and VERSION_B to $GITHUB_ENV on CI. src/clai_reopen/__init__.py is
put back as it was.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
INIT = ROOT / "src" / "clai_reopen" / "__init__.py"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--msi", action="store_true", help="Windows: also the installer")
    ap.add_argument("--linux-packages", action="store_true", help="Linux: also the .deb and .rpm")
    args = ap.parse_args()
    original = INIT.read_text(encoding="utf-8")
    a = re.search(r'^__version__ = "([^"+]+)', original, re.M)[1]
    x, y, z = a.split(".")
    b = f"{x}.{y}.{int(z) + 1}"
    try:
        for label, version in (("A", a), ("B", b)):
            INIT.write_text(re.sub(r'^__version__ = "[^"]*"', f'__version__ = "{version}"', original, flags=re.M),
                            encoding="utf-8")
            print(f"== {label}: clai-reopen {version}", flush=True)
            # a fresh interpreter each time: the version is read when clai_reopen is imported
            subprocess.run([sys.executable, str(ROOT / "packaging" / "build.py"), *(["--msi"] if args.msi else [])],
                           check=True, cwd=ROOT)
            cli = ROOT / "dist" / ("clai-reopen.exe" if sys.platform == "win32" else "clai-reopen")
            got = subprocess.run([str(cli), "--version"], capture_output=True, text=True, timeout=120)
            if got.stdout.strip() != f"clai-reopen {version}":  # a broken build fails here, not in the test
                raise SystemExit(f"{cli} --version: {got.stdout.strip()!r} {got.stderr.strip()[-400:]}")
            subprocess.run([sys.executable, str(ROOT / "packaging" / "package.py"), "--out", str(args.out / label),
                            *(["--linux-packages"] if args.linux_packages else [])], check=True, cwd=ROOT)
    finally:
        INIT.write_text(original, encoding="utf-8")
    if os.environ.get("GITHUB_ENV"):
        with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as f:
            f.write(f"VERSION_A={a}\nVERSION_B={b}\n")
    print(f"VERSION_A={a} VERSION_B={b}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
