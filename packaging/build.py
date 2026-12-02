"""Build standalone executables with PyInstaller (run on each target OS).

    uv run --with pyinstaller python packaging/build.py

Windows: dist/claude-reopen.exe (console, CLI) + dist/claude-reopen-gui.exe (windowed, GUI/agent)
Linux/macOS: dist/claude-reopen (run `claude-reopen` for the window, `claude-reopen list` etc. for the CLI)
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = Path(__file__).resolve().parent


def pyinstaller(entry: str, name: str, windowed: bool) -> None:
    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--name", name,
           "--paths", str(ROOT / "src"), "--collect-submodules", "claude_reopen",
           "--distpath", str(ROOT / "dist"), "--workpath", str(ROOT / "build"), "--specpath", str(ROOT / "build")]
    if windowed:
        cmd.append("--windowed")
    cmd.append(str(PKG / entry))
    print(" ".join(cmd))
    subprocess.run(cmd, check=True)


def main() -> int:
    if sys.platform == "win32":
        pyinstaller("entry_cli.py", "claude-reopen", windowed=False)
        pyinstaller("entry_gui.py", "claude-reopen-gui", windowed=True)
    else:
        pyinstaller("entry_cli.py", "claude-reopen", windowed=False)
    print("built into", ROOT / "dist")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
