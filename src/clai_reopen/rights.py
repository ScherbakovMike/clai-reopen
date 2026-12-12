"""Changing a CLI's settings file that this user isn't allowed to change.

Windows: the file, or its folder, lets only administrators write. clai-reopen runs itself once more with
administrator rights for just those writes, and Windows asks first (UAC). The elevated copy gets a job file with
the paths and the texts, and the job's SHA-256 on its command line, so the job can't be swapped after you said
yes. It only writes files named settings.json or config.toml on a local drive, each after a backup, the same way
as without elevation (clai_reopen.hook.write_text).

WSL: a file that belongs to another user of the distro (root's, say) is written as root through wsl.exe, which
asks for no password. It keeps its owner and permission bits, and is backed up first.

Linux and macOS: nothing here; the error says which file it is.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path, PureWindowsPath

from clai_reopen.i18n import _

log = logging.getLogger(__name__)

# the only files the elevated copy writes: Claude Code's settings.json and Codex's config.toml
ALLOWED_NAMES = {"settings.json", "config.toml"}
JOB_COMMAND = "elevated-write"  # the hidden CLI command the elevated copy runs
ERROR_CANCELLED = 1223  # the user said no to the UAC prompt
WAIT_S = 120


class RightsError(Exception):
    pass


class Cancelled(RightsError):
    """The administrator prompt was declined (or closed)."""


def method(env, platform: str | None = None) -> str | None:
    """How a file of this environment can be written with more rights: "uac" (Windows), "wsl-root", or None."""
    if (platform or sys.platform) != "win32":
        return None
    if env.kind == "windows":
        return "uac"
    if env.kind == "wsl" and env.distro and env.fs_root is not None:
        return "wsl-root"
    return None


# --- Windows: run clai-reopen elevated ---------------------------------------------------------------

def allowed_target(path: str) -> str | None:
    """Why the elevated copy refuses this path, or None if it may write it."""
    p = PureWindowsPath(path)
    if not p.is_absolute() or str(p).startswith("\\\\"):
        return _("{path}: only files on a local drive are changed this way").format(path=path)
    if p.name.lower() not in ALLOWED_NAMES:
        return _("{path}: not a settings file that clai-reopen changes").format(path=path)
    return None


def elevated_program() -> tuple[str, list[str]]:
    """What to run elevated: the windowed program next to this one (so no console window opens), or this
    Python with -m clai_reopen."""
    exe = Path(sys.executable)
    if getattr(sys, "frozen", False):
        gui = exe.with_name("clai-reopen-gui.exe")
        return str(gui if gui.is_file() else exe), []
    pyw = exe.with_name("pythonw.exe")
    return str(pyw if pyw.is_file() else exe), ["-m", "clai_reopen"]


def write_job(folder: Path, items: list[tuple[Path, str]]) -> tuple[Path, str]:
    """The job file for the elevated copy, and its SHA-256."""
    data = json.dumps([{"path": str(p), "text": t} for p, t in items], ensure_ascii=False).encode("utf-8")
    job = folder / "job.json"
    job.write_bytes(data)
    return job, hashlib.sha256(data).hexdigest()


def write_elevated(items: list[tuple[Path, str]], hwnd: int | None = None, *,
                   runner=None) -> tuple[list[str], list[str]]:
    """Write the files with administrator rights (Windows asks first). Returns (the files written, what went
    wrong).

    Raises Cancelled when the prompt is declined, RightsError when the elevated copy didn't run or finish."""
    for p, _t in items:
        why = allowed_target(str(p))
        if why:
            raise RightsError(why)
    folder = Path(tempfile.mkdtemp(prefix="clai-reopen-elevated-"))
    try:
        job, digest = write_job(folder, items)
        program, prefix = elevated_program()
        args = [*prefix, JOB_COMMAND, str(job), digest]
        code = (runner or _shell_execute_elevated)(program, args, hwnd)
        result = folder / "result.json"
        try:
            done = json.loads(result.read_text("utf-8"))
        except (OSError, ValueError):
            raise RightsError(_("clai-reopen with administrator rights didn't finish (exit code {code})").format(
                code=code)) from None
        return [str(f) for f in done.get("written", [])], [str(m) for m in done.get("problems", [])]
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _shell_execute_elevated(program: str, args: list[str], hwnd: int | None) -> int:
    """ShellExecuteEx with the "runas" verb, wait for it, return its exit code."""
    if sys.platform != "win32":
        raise RightsError("administrator rights are asked for on Windows only")
    import ctypes
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE),
        ]

    SEE_MASK_NOCLOSEPROCESS, SEE_MASK_NOASYNC, SEE_MASK_FLAG_NO_UI = 0x40, 0x100, 0x400
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC | SEE_MASK_FLAG_NO_UI  # the UAC prompt still shows
    info.hwnd = hwnd or None
    info.lpVerb = "runas"
    info.lpFile = program
    info.lpParameters = subprocess.list2cmdline(args)
    info.nShow = 0  # SW_HIDE: python.exe's console, if that is what runs
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        err = ctypes.get_last_error()
        if err == ERROR_CANCELLED:
            raise Cancelled(_("The administrator prompt was cancelled, so nothing was changed."))
        raise RightsError(_("Couldn't start clai-reopen with administrator rights: {error}").format(
            error=ctypes.FormatError(err).strip()))
    if not info.hProcess:
        raise RightsError(_("Couldn't start clai-reopen with administrator rights: {error}").format(error="?"))
    try:
        if kernel32.WaitForSingleObject(info.hProcess, WAIT_S * 1000) != 0:
            raise RightsError(_("clai-reopen with administrator rights didn't finish (exit code {code})").format(
                code="timeout"))
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        return int(code.value)
    finally:
        kernel32.CloseHandle(info.hProcess)


def run_job(job: str, digest: str) -> int:
    """The elevated copy's work: check the job, write each file, leave result.json next to the job."""
    from clai_reopen import hook

    job_path = Path(job)
    problems: list[str] = []
    written: list[str] = []
    try:
        data = job_path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest.lower():
            raise RightsError("the job file changed after it was made")
        items = json.loads(data.decode("utf-8"))
        if not isinstance(items, list):
            raise RightsError("the job file isn't a list")
    except (OSError, ValueError, RightsError) as exc:
        problems.append(_("nothing was changed: {error}").format(error=exc))
        items = []
    for item in items:
        path, text = str(item.get("path", "")), item.get("text")
        why = allowed_target(path) if isinstance(text, str) else f"{path}: no text"
        if why is None and not Path(path).parent.is_dir():
            why = _("{path}: its folder doesn't exist").format(path=path)
        if why:
            problems.append(why)
            continue
        try:
            hook.write_text(Path(path), text)
            written.append(path)
        except (hook.HookError, OSError) as exc:
            problems.append(f"{path}: {getattr(exc, 'cause', exc)}")
    try:
        (job_path.parent / "result.json").write_text(json.dumps({"written": written, "problems": problems}),
                                                     "utf-8")
    except OSError:
        log.exception("could not write the result next to %s", job_path)
        return 2
    return 1 if problems else 0


# --- WSL: write as root ------------------------------------------------------------------------------

# $1 the file, $2 a time stamp; the new text comes on stdin. Written next to the file and moved over it, with the
# file's owner and permission bits (or the folder's owner, for a new file); a symlink is written through.
WSL_ROOT_SCRIPT = r"""set -e
t="$1"
[ -L "$t" ] && t=$(readlink -f "$t")
d=$(dirname "$t")
[ -d "$d" ] || { echo "the folder $d doesn't exist" >&2; exit 3; }
tmp="$t.clai-reopen.tmp"
cat > "$tmp"
if [ -e "$t" ]; then
  cp -p "$t" "$t.clai-reopen-$2.bak"
  chown "$(stat -c %u:%g "$t")" "$tmp"
  chmod "$(stat -c %a "$t")" "$tmp"
else
  chown "$(stat -c %u:%g "$d")" "$tmp"
fi
mv -f "$tmp" "$t"
"""


def native_path(env, path: Path) -> str:
    """The path inside the distro for a path under its \\\\wsl.localhost\\<distro>\\ share."""
    rel = PureWindowsPath(path).relative_to(PureWindowsPath(env.fs_root))
    return "/" + "/".join(rel.parts)


def write_as_root(env, path: Path, text: str, *, run=None) -> None:
    """Write a WSL distro's file as root (see WSL_ROOT_SCRIPT). Raises RightsError."""
    if path.name.lower() not in ALLOWED_NAMES:
        raise RightsError(_("{path}: not a settings file that clai-reopen changes").format(path=path))
    try:
        target = native_path(env, path)
    except ValueError:
        raise RightsError(_("{path}: not in the {distro} distro").format(path=path, distro=env.distro)) from None
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    if run is None:
        from clai_reopen.sources.wsl import _run_wsl as run
    try:
        cp = run(["-d", env.distro, "-u", "root", "-e", "sh", "-c", WSL_ROOT_SCRIPT, "sh", target, stamp],
                 input_text=text, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RightsError(f"{path}: {exc}") from exc
    if cp.returncode != 0:
        err = (cp.stderr or b"").decode("utf-8", "replace").strip() if isinstance(cp.stderr, bytes) else str(
            cp.stderr or "").strip()
        raise RightsError(f"{path}: {err or f'exit code {cp.returncode}'}")


def hwnd_of(widget) -> int | None:
    """The Windows handle of a Tk window's frame (for the UAC prompt's owner)."""
    if os.name != "nt":
        return None
    try:
        return int(widget.winfo_toplevel().wm_frame(), 16)
    except Exception:
        return None
