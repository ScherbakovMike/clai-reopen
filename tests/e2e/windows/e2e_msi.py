"""End-to-end test of the Windows installer on a clean Windows machine (GitHub's windows-latest runner).

Two MSIs of different versions, A (older) and B (newer, built from different executables):

  1. install A: the program, Start menu shortcut, user PATH and Apps & features entry are there
  2. turn startup at sign-in on and start the agent from the installed program
  3. install B over it: one entry left (version B), the program reports B, no reboot needed; the running
     agent was closed before the files were replaced and started again afterwards; startup still points
     at the installed program. With --assets, the installed A does it itself: `clai-reopen update` finds B
     at a local stand-in for GitHub, downloads B's .msi, checks its SHA-256 and runs it
  4. point startup at another copy, then repair B: startup points at the installed program again
  5. installing A again is refused (no downgrade), B stays
  6. uninstall: program, shortcut, PATH entry, Apps & features entry and startup are gone, nothing runs

Run from the repo root:  python tests/e2e/windows/e2e_msi.py A.msi A_VERSION B.msi B_VERSION [--assets DIR]

Only on a throwaway Windows machine (CI does this): it installs into the real user profile, changes the
user's PATH and startup entry, and stops any clai-reopen running from the installed folder. It refuses to
run unless $CI is set or --i-know-this-is-a-throwaway-machine is given.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import time
import winreg
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
from clai_reopen.sysinfo import winapi  # noqa: E402

OUT = ROOT / "tests" / "e2e" / "out"
FOLDER = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "clai-reopen"
GUI, CLI = FOLDER / "clai-reopen-gui.exe", FOLDER / "clai-reopen.exe"
SHORTCUT = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "clai-reopen.lnk"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# the one code every version of the package shares (a newer one replaces the installed one by it)
_WXS = (ROOT / "packaging" / "msi" / "clai-reopen.wxs").read_text("utf-8")
UPGRADE_CODE = "{" + re.search(r'UpgradeCode="([0-9A-Fa-f-]{36})"', _WXS)[1] + "}"

results: list[tuple[bool, str]] = []


def check(ok: bool, what: str, detail: str = "") -> bool:
    results.append((bool(ok), what))
    print(f"{'PASS' if ok else 'FAIL'} {what}" + (f"  ({detail})" if detail else ""), flush=True)
    return bool(ok)


def msiexec(*args: str, log: str) -> int:
    cmd = ["msiexec", *args, "/qn", "/norestart", "/l*v", str(OUT / log)]
    print("$", " ".join(cmd), flush=True)
    return subprocess.run(cmd).returncode


def arp_entries(verbose: bool = True) -> list[str]:
    """The version of every installed product with clai-reopen's upgrade code. A per-user MSI isn't listed
    under HKCU\\...\\Uninstall: Windows Installer keeps it, and Settings > Apps asks Windows Installer."""
    msi = ctypes.WinDLL("msi")
    out, i = [], 0
    while True:
        product = ctypes.create_unicode_buffer(39)
        if msi.MsiEnumRelatedProductsW(UPGRADE_CODE, 0, i, product) != 0:  # 259: no more
            return out
        version, n = ctypes.create_unicode_buffer(64), ctypes.c_uint32(64)
        msi.MsiGetProductInfoW(product.value, "VersionString", version, ctypes.byref(n))
        name, m = ctypes.create_unicode_buffer(128), ctypes.c_uint32(128)
        msi.MsiGetProductInfoW(product.value, "ProductName", name, ctypes.byref(m))
        if verbose:
            print(f"  installed: {product.value} {name.value} {version.value}", flush=True)
        out.append(version.value)
        i += 1


def run_value() -> str | None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return str(winreg.QueryValueEx(k, "clai-reopen")[0])
    except OSError:
        return None


def run_exe() -> str | None:
    """The program startup at sign-in runs (the first, quoted part of the command)."""
    v = run_value()
    if not v:
        return None
    return v.split('"')[1] if v.startswith('"') else v.split()[0]


def set_run_value(value: str) -> None:
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "clai-reopen", 0, winreg.REG_SZ, value)


def user_path() -> str:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return str(winreg.QueryValueEx(k, "PATH")[0])
    except OSError:
        return ""


def in_folder(exe: str | None) -> bool:
    return bool(exe) and os.path.normcase(str(Path(exe).parent)) == os.path.normcase(str(FOLDER))


def running() -> dict[int, str]:
    out = {}
    for p in winapi.list_processes():
        exe = winapi.process_image_path(p.pid)
        if in_folder(exe):
            out[p.pid] = exe or ""
    return out


def wait_for(cond, timeout: float, step: float = 0.5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = cond()
        if v:
            return v
        time.sleep(step)
    return cond()


def version_of_installed() -> str:
    r = subprocess.run([str(CLI), "--version"], capture_output=True, text=True, timeout=60)
    return r.stdout.strip()


def read_log(path: Path) -> str:
    try:
        data = path.read_bytes()
    except OSError:
        return ""
    for enc in ("utf-16", "utf-8", "mbcs"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return ""


def log_has(log: str, text: str) -> bool:
    return text in read_log(OUT / log)


def update_by_the_app(assets: Path, a: str, b: str) -> None:
    """Step 3 the way a user gets it: the installed program downloads and runs B's installer."""
    sys.path.insert(0, str(ROOT / "tests" / "e2e" / "update"))
    from fake_github import FakeGitHub

    from clai_reopen import paths

    files = {p.name: p for p in assets.iterdir() if p.name.startswith(f"clai-reopen-{b}-")}
    msi_log = paths.state_dir() / "updates" / "msi-update.log"
    with FakeGitHub(b, files) as gh:
        env = {**os.environ, "CLAI_REOPEN_UPDATE_API": gh.api_url}

        def cli(*args: str) -> subprocess.CompletedProcess:
            r = subprocess.run([str(CLI), *args], capture_output=True, text=True, env=env, timeout=600)
            print(f"$ clai-reopen {' '.join(args)}  -> exit {r.returncode}\n{r.stdout}{r.stderr}", flush=True)
            return r

        r = cli("update")
        check(f"clai-reopen {b} is available (this is {a})" in r.stdout and "update --install" in r.stdout,
              "the installed A finds B")
        r = cli("update", "--install", "--yes", "--quiet")
        check(r.returncode == 0 and "installer is running" in r.stdout, "update --install starts B's installer")
        check(any(path.endswith(f"/clai-reopen-{b}-windows-x64.msi") for path, _ in gh.requests),
              "... after downloading the .msi (the zip is for portable copies)")
        done = wait_for(lambda: "Installation success or error status" in read_log(msi_log), 300, step=2)
        shutil.copy(msi_log, OUT / "msi-2-update-to-b.log") if msi_log.exists() else None
        check(done and log_has("msi-2-update-to-b.log", "Installation success or error status: 0"),
              "B's installer finished successfully")
        check(not log_has("msi-2-update-to-b.log", "requires a system restart"), "... and needs no reboot")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("msi_a")
    ap.add_argument("version_a")
    ap.add_argument("msi_b")
    ap.add_argument("version_b")
    ap.add_argument("--assets", help="B's release files: the installed A updates itself from a stand-in GitHub")
    ap.add_argument("--i-know-this-is-a-throwaway-machine", action="store_true")
    args = ap.parse_args()
    if not os.environ.get("CI") and not args.i_know_this_is_a_throwaway_machine:
        print("refusing: this installs into the real user profile (see the docstring)", file=sys.stderr)
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    a, b = str(Path(args.msi_a).resolve()), str(Path(args.msi_b).resolve())
    own_session = winapi.process_session_id(os.getpid())

    check(not arp_entries() and not FOLDER.exists(), "nothing installed before the test")

    # 1. install A
    code = msiexec("/i", a, log="msi-1-install-a.log")
    check(code == 0, "install A", f"exit {code}")
    check(GUI.exists() and CLI.exists(), "both programs are in %LOCALAPPDATA%\\Programs\\clai-reopen")
    check(version_of_installed() == f"clai-reopen {args.version_a}", "the installed program is version A",
          version_of_installed())
    check(arp_entries() == [args.version_a], "Apps & features lists version A", str(arp_entries()))
    check(SHORTCUT.exists(), "Start menu shortcut")
    check(str(FOLDER).lower() in user_path().lower(), "the folder is on the user's PATH")

    # 2. startup on, agent running from the installed program
    subprocess.run([str(CLI), "autostart", "enable"], check=True, timeout=60)
    check(in_folder(run_exe()), "startup at sign-in starts the installed program", run_value() or "")
    subprocess.Popen([str(GUI), "agent", "--background"], close_fds=True)
    before = wait_for(running, 60)
    check(bool(before), "the agent runs from the installed folder", str(sorted(before)))
    time.sleep(5)  # let it finish starting (window, tray, window.json)

    # 3. update to B
    if args.assets:
        update_by_the_app(Path(args.assets), args.version_a, args.version_b)
    else:
        code = msiexec("/i", b, log="msi-2-update-to-b.log")
        check(code == 0, "install B over A (no reboot needed)", f"exit {code}")
    check(arp_entries() == [args.version_b], "Apps & features lists only version B", str(arp_entries()))
    check(version_of_installed() == f"clai-reopen {args.version_b}", "the installed program is version B",
          version_of_installed())
    check(log_has("msi-2-update-to-b.log", "Doing action: CloseRunningApp"), "the update closed the running app")
    check(not any(pid in running() for pid in before), "the old agent processes are gone")
    after = wait_for(running, 60)
    check(bool(after) and not set(after) & set(before), "the agent was started again", str(sorted(after)))
    check(all(winapi.process_session_id(pid) == own_session for pid in after),
          "... in the user's session (not the installer service's)")
    from clai_reopen import instance  # the new agent runs B's code, not a copy of the finishing step's
    info = wait_for(lambda: (p := instance.info_file()).exists() and json.loads(p.read_text("utf-8")), 30) or {}
    check(info.get("version") == args.version_b, "... and runs B's code", str(info.get("version")))
    # the installer's last step runs on its own (it may start the watcher, which keeps running)
    check(wait_for(lambda: in_folder(run_exe()), 30), "startup still starts the installed program", run_value() or "")

    from clai_reopen import paths

    updates = paths.state_dir() / "updates"
    if args.assets:  # Windows Installer repairs from the .msi it installed from: B's start must not delete it
        kept = updates / f"clai-reopen-{args.version_b}-windows-x64.msi"
        check(kept.exists(), "B's installer is kept for repairs", str(sorted(p.name for p in updates.glob("*"))))

    # 4. repair points startup back at the installed program (an update by the app: from its kept .msi)
    set_run_value(r'"C:\Somewhere\else\clai-reopen-gui.exe" agent --autostart')
    code = msiexec("/fa", b, log="msi-3-repair.log")
    check(code == 0, "repair B", f"exit {code}")
    check(wait_for(lambda: in_folder(run_exe()), 30), "repair pointed startup at the installed program",
          run_value() or "")
    check(bool(wait_for(running, 60)), "the agent runs after the repair")

    # 5. no downgrade
    code = msiexec("/i", a, log="msi-4-downgrade.log")
    check(code != 0, "installing the older A over B is refused", f"exit {code}")
    check(arp_entries() == [args.version_b] and version_of_installed() == f"clai-reopen {args.version_b}",
          "B is still installed")

    # 6. uninstall
    code = msiexec("/x", b, log="msi-5-uninstall.log")
    check(code == 0, "uninstall", f"exit {code}")
    check(wait_for(lambda: not running(), 30), "nothing runs from the folder", str(running()))
    check(not GUI.exists() and not CLI.exists(), "the programs are removed",
          str(list(FOLDER.iterdir())) if FOLDER.exists() else "")
    check(not arp_entries(), "no Apps & features entry")
    check(not SHORTCUT.exists(), "no Start menu shortcut")
    check(str(FOLDER).lower() not in user_path().lower(), "the folder is off the user's PATH")
    check(run_value() is None, "startup at sign-in is off")
    if args.assets:
        check(not updates.exists(), "the downloaded updates are deleted",
              str(sorted(p.name for p in updates.glob("*"))))

    # the app's own log says what `installer close/finish/remove` did

    for f in paths.log_file().parent.glob(paths.log_file().name + "*"):
        shutil.copy(f, OUT / f"app-{f.name}")

    failed = [w for ok, w in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed" + (f"; failed: {failed}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
