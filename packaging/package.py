"""The release files, from what packaging/build.py made in dist/, named for the version:

    python packaging/package.py --out pkg
    python packaging/package.py --out pkg --linux-packages     # Linux: also the .deb and .rpm

    clai-reopen-<version>-windows-x64.zip     clai-reopen.exe, clai-reopen-gui.exe, README.md, LICENSE
    clai-reopen-<version>-windows-x64.msi     the installer (if build.py made one)
    clai-reopen-<version>-macos-<arch>.zip    clai-reopen.app, the clai-reopen command, README.md, LICENSE
    clai-reopen-<version>-linux-x64.tar.gz    clai-reopen, its icon, README.md, LICENSE
    clai-reopen-<version>-linux-x64.deb/.rpm  see packaging/linux_packages.py

A branch build's version 0.2.0+dev.abc1234 is written 0.2.0-dev.abc1234. The folder inside an archive is
always clai-reopen, so unzipping an update over the old one keeps the path that startup at sign-in remembers.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "packaging"))
from clai_reopen import __version__  # noqa: E402
from clai_reopen.update import platform_id  # noqa: E402


def _zip(folder: Path, out: Path) -> None:
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(folder.rglob("*")):
            z.write(f, f.relative_to(folder.parent).as_posix())


def _owned_by_root(info: tarfile.TarInfo) -> tarfile.TarInfo:
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    return info


def package(out: Path, platform: str, linux_packages: bool = False) -> list[Path]:
    name = f"clai-reopen-{__version__.replace('+', '-')}-{platform}"
    stage = Path(tempfile.mkdtemp(prefix="clai-reopen-stage-"))
    folder = stage / "clai-reopen"
    folder.mkdir()
    for f in ("README.md", "LICENSE"):
        shutil.copyfile(ROOT / f, folder / f)
    out.mkdir(parents=True, exist_ok=True)
    made = []
    try:
        if platform.startswith("windows"):
            for exe in ("clai-reopen.exe", "clai-reopen-gui.exe"):
                shutil.copy2(DIST / exe, folder / exe)
            made.append(out / f"{name}.zip")
            _zip(folder, made[-1])
            if (DIST / "clai-reopen.msi").exists():
                made.append(out / f"{name}.msi")
                shutil.copyfile(DIST / "clai-reopen.msi", made[-1])
        elif platform.startswith("macos"):  # ditto keeps the app bundle's links, modes and signature
            shutil.copy2(DIST / "clai-reopen", folder / "clai-reopen")
            subprocess.run(["ditto", str(DIST / "clai-reopen.app"), str(folder / "clai-reopen.app")], check=True)
            made.append(out / f"{name}.zip")
            subprocess.run(["ditto", "-c", "-k", "--keepParent", str(folder), str(made[-1])], check=True)
        else:
            shutil.copy2(DIST / "clai-reopen", folder / "clai-reopen")
            (folder / "clai-reopen").chmod(0o755)
            shutil.copyfile(ROOT / "packaging" / "icons" / "clai-reopen.png", folder / "clai-reopen.png")
            made.append(out / f"{name}.tar.gz")
            with tarfile.open(made[-1], "w:gz") as t:
                t.add(folder, arcname="clai-reopen", filter=_owned_by_root)
            if linux_packages:
                import linux_packages as lp

                work = stage / "linux-packages"  # on a Linux file system: file modes must stick
                made.append(lp.build_deb(DIST / "clai-reopen", out / f"{name}.deb", work))
                made.append(lp.build_rpm(DIST / "clai-reopen", out / f"{name}.rpm", work))
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return made


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", type=Path, required=True, help="folder for the release files")
    ap.add_argument("--platform", default=platform_id(), help="default: this system's")
    ap.add_argument("--linux-packages", action="store_true", help="Linux: also the .deb and .rpm")
    args = ap.parse_args()
    if not args.platform:
        ap.error("no release platform for this system")
    for f in package(args.out, args.platform, args.linux_packages):
        print(f"{f}  ({f.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
