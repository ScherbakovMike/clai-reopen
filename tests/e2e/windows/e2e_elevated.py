"""End-to-end test of writing a settings file with administrator rights (clai_reopen.rights) on Windows.

  1. a folder that only administrators may change (inheritance off, the user may only read): when this
     process isn't elevated, writing settings.json there is refused as a denied write, and nothing is left
  2. the built program's hidden command, started like the window starts it (ShellExecuteEx, "runas"), writes
     settings.json and config.toml there from a job file, each after a backup, and reports them in result.json
  3. a job changed after it was made is refused; a file that isn't a settings file is refused

Run from the repo root:  python tests/e2e/windows/e2e_elevated.py PROGRAM_FOLDER [--denied-only]
(--denied-only: just step 1, no prompt)

When this process isn't elevated, step 2 shows Windows' UAC prompt: someone has to click Yes. GitHub's
Windows runners don't prompt (their account is an administrator without UAC), so CI runs it unattended.
"""

from __future__ import annotations

import ctypes
import getpass
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from clai_reopen import hook, rights  # noqa: E402

failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global failed
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""), flush=True)
    failed |= not ok


def elevated() -> bool:
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def protect(folder: Path) -> None:
    """Only administrators and SYSTEM may change the folder and what's in it; this user may read."""
    user = getpass.getuser()
    subprocess.run(["icacls", str(folder), "/inheritance:r", "/grant:r", "*S-1-5-32-544:(OI)(CI)F",
                    "*S-1-5-18:(OI)(CI)F", f"{user}:(OI)(CI)RX"], check=True, capture_output=True)


def unprotect(folder: Path) -> None:
    subprocess.run(["icacls", str(folder), "/reset", "/T", "/C"], capture_output=True)


def main() -> int:
    program = Path(sys.argv[1]) / "clai-reopen-gui.exe"
    denied_only = "--denied-only" in sys.argv
    if not program.is_file() and not denied_only:
        print(f"no {program}")
        return 2
    work = Path(tempfile.mkdtemp(prefix="clai-reopen-e2e-elevated-"))
    claude, codex = work / ".claude", work / ".codex"
    for d in (claude, codex):
        d.mkdir()
    settings = claude / "settings.json"
    settings.write_text('{"model": "opus"}\n', "utf-8")
    protect(claude)
    protect(codex)
    try:
        print(f"this process is {'elevated' if elevated() else 'not elevated'}", flush=True)
        if not elevated():
            try:
                hook.write_settings(settings, {"model": "opus", "cleanupPeriodDays": 36500})
                check("an administrators-only folder refuses the write", False, "it was written")
            except hook.WriteDenied as exc:
                check("an administrators-only folder refuses the write", exc.path == settings)
            check("nothing left behind after the refusal",
                  sorted(p.name for p in claude.iterdir()) == ["settings.json"]
                  and settings.read_text("utf-8") == '{"model": "opus"}\n')

        if denied_only:
            return 1 if failed else 0
        new_settings = '{\n  "model": "opus",\n  "cleanupPeriodDays": 36500\n}\n'
        jobdir = Path(tempfile.mkdtemp(prefix="clai-reopen-e2e-job-", dir=work))
        job, digest = rights.write_job(jobdir, [(settings, new_settings), (codex / "config.toml", "a = 1\n")])
        code = rights._shell_execute_elevated(str(program), [rights.JOB_COMMAND, str(job), digest], None)
        result = json.loads((jobdir / "result.json").read_text("utf-8"))
        check("the elevated program finished", code == 0, f"exit code {code}, {result}")
        check("it wrote both files", result["written"] == [str(settings), str(codex / "config.toml")], str(result))
        check("settings.json has the new text", settings.read_text("utf-8") == new_settings)
        check("config.toml was made", (codex / "config.toml").read_text("utf-8") == "a = 1\n")
        backups = list(claude.glob("settings.json.clai-reopen-*.bak"))
        check("settings.json was backed up first",
              len(backups) == 1 and backups[0].read_text("utf-8") == '{"model": "opus"}\n')

        job.write_text(json.dumps([{"path": str(settings), "text": "swapped"}]), "utf-8")  # after the "prompt"
        code = rights._shell_execute_elevated(str(program), [rights.JOB_COMMAND, str(job), digest], None)
        result = json.loads((jobdir / "result.json").read_text("utf-8"))
        check("a job changed afterwards is refused",
              code == 1 and result["written"] == [] and settings.read_text("utf-8") == new_settings, str(result))

        bad = [{"path": str(work / "notes.txt"), "text": "x"}]
        data = json.dumps(bad).encode()
        job.write_bytes(data)
        code = rights._shell_execute_elevated(str(program), [rights.JOB_COMMAND, str(job),
                                                             hashlib.sha256(data).hexdigest()], None)
        result = json.loads((jobdir / "result.json").read_text("utf-8"))
        check("other files are refused", code == 1 and not (work / "notes.txt").exists(), str(result))
    except rights.Cancelled:
        check("the UAC prompt was accepted", False, "it was declined")
    finally:
        unprotect(claude)
        unprotect(codex)
        shutil.rmtree(work, ignore_errors=True)
    print("ALL PASSED" if not failed else "SOME FAILED", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
