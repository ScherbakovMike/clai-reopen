"""End-to-end test of the two Windows programs: clai-reopen.exe for a terminal, clai-reopen-gui.exe for the
window.

  1. clai-reopen.exe typed in a terminal with no command prints the commands (first line: how to open the
     window) and opens nothing
  2. `clai-reopen.exe gui` typed in a terminal gives the prompt back at once, and the window that opens is
     clai-reopen-gui.exe's
  3. clai-reopen.exe double-clicked (a console of its own, no command) opens the window too, through
     clai-reopen-gui.exe, and doesn't stay around

"Typed in a terminal" is cmd.exe /c in a new hidden console; "double-clicked" is the program alone in a new
hidden console, as Explorer starts it. Each window is asked to quit at the end of its step.

Run from the repo root:  python tests/e2e/windows/e2e_programs.py PROGRAM_FOLDER
It opens real windows: run it on a CI runner or a test machine, not on a PC in use.
"""

from __future__ import annotations

import csv
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global failed
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""), flush=True)
    failed |= not ok


def hidden_console() -> dict:
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0  # SW_HIDE
    return {"creationflags": subprocess.CREATE_NEW_CONSOLE, "startupinfo": si}


def image_of(pid: int) -> str | None:
    r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True,
                       text=True, timeout=30)
    rows = [row for row in csv.reader(io.StringIO(r.stdout)) if len(row) > 1 and row[1] == str(pid)]
    return rows[0][0] if rows else None


def wait_for_window(state: Path, timeout: float = 60) -> dict | None:
    """window.json of a window whose process is alive."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            info = json.loads((state / "window.json").read_text("utf-8"))
            if info.get("pid") and image_of(int(info["pid"])):
                return info
        except (OSError, ValueError):
            pass
        time.sleep(0.5)
    return None


def close_window(state: Path, info: dict) -> None:
    from clai_reopen import instance

    pid = int(info["pid"])
    instance.ask_running_window_to_quit({"pid": pid, "port": int(info["port"]), "token": str(info["token"])})
    end = time.monotonic() + 20
    while time.monotonic() < end and image_of(pid):
        time.sleep(0.5)
    if image_of(pid):  # the window this test opened, nothing else
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    (state / "window.json").unlink(missing_ok=True)


def main() -> int:
    folder = Path(sys.argv[1]).resolve()
    cli, gui = folder / "clai-reopen.exe", folder / "clai-reopen-gui.exe"
    if not (cli.is_file() and gui.is_file()):
        print(f"no {cli} or {gui}")
        return 2
    work = Path(tempfile.mkdtemp(prefix="clai-reopen-e2e-programs-"))
    state = work / "state"
    for d in ("state", "config", ".claude", ".codex"):
        (work / d).mkdir()
    os.environ.update({  # inherited by every program started here, the handed-over window too
        "CLAI_REOPEN_STATE_DIR": str(state), "CLAI_REOPEN_CONFIG_DIR": str(work / "config"),
        "CLAUDE_CONFIG_DIR": str(work / ".claude"), "CODEX_HOME": str(work / ".codex"),
        "CLAI_REOPEN_UPDATE_API": "http://127.0.0.1:9/no-update-check",
    })
    from clai_reopen.cli import NO_COMMAND_HINT

    try:
        # 1. typed in a terminal, no command
        r = subprocess.run(["cmd", "/d", "/c", str(cli)], capture_output=True, text=True, timeout=120,
                           **hidden_console())
        check("typed with no command: exit code 0", r.returncode == 0, f"{r.returncode} {r.stderr[-300:]}")
        check("its first line says how to open the window", r.stdout.startswith(NO_COMMAND_HINT), r.stdout[:200])
        check("then the commands", "usage: clai-reopen" in r.stdout and "doctor" in r.stdout, r.stdout[:400])
        time.sleep(3)
        check("and no window opens", not (state / "window.json").exists())

        # 2. `clai-reopen gui` typed in a terminal
        started = time.monotonic()
        r = subprocess.run(["cmd", "/d", "/c", str(cli), "gui"], capture_output=True, text=True, timeout=120,
                           **hidden_console())
        took = time.monotonic() - started
        check("`clai-reopen gui` gives the prompt back at once", r.returncode == 0 and took < 30,
              f"exit {r.returncode} after {took:.1f} s {r.stderr[-300:]}")
        info = wait_for_window(state)
        check("a window opens", info is not None)
        if info:
            image = image_of(int(info["pid"]))
            check("it is clai-reopen-gui.exe's window", image == "clai-reopen-gui.exe", str(image))
            close_window(state, info)

        # 3. double-clicked: a console of its own, no command
        p = subprocess.Popen([str(cli)], cwd=folder, **hidden_console())
        try:
            code = p.wait(timeout=60)
        except subprocess.TimeoutExpired:
            code = None
        check("double-clicked clai-reopen.exe hands over and ends", code == 0, str(code))
        info = wait_for_window(state)
        check("double-clicked: the window opens", info is not None)
        if info:
            image = image_of(int(info["pid"]))
            check("double-clicked: it is clai-reopen-gui.exe's window", image == "clai-reopen-gui.exe", str(image))
            close_window(state, info)
        if p.poll() is None:  # the console program this test started
            p.kill()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("ALL PASSED" if not failed else "FAILED", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
