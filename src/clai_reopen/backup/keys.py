"""'Remember on this computer': the key derived from the backup password (never the password itself) is kept
where only this user can read it, so automatic backups can run without asking.

  Windows  protected with DPAPI (CryptProtectData: only this Windows user on this PC can unprotect it), in
           the state folder
  macOS    the login Keychain (`security`, fed through its standard input so the key never shows in a
           process list)
  Linux    the Secret Service (`secret-tool`, GNOME Keyring or KWallet), or a file only this user can read
           in the state folder where there is none (Claude Code and Codex keep their sign-in the same way)
"""

from __future__ import annotations

import base64
import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

from clai_reopen import paths

log = logging.getLogger(__name__)

SERVICE = "clai-reopen backups"
_FILE = "backup-keys.json"
# tests: "file" keeps keys in the (temporary) state folder, never in this machine's Keychain or Secret Service
STORE_ENV = "CLAI_REOPEN_KEY_STORE"


def _file_only() -> bool:
    return os.environ.get(STORE_ENV) == "file"


def _file() -> Path:
    return paths.state_dir() / _FILE


def _read_file() -> dict:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_file(data: dict) -> None:
    p = _file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(data))
    os.replace(tmp, p)


# -- Windows: DPAPI -----------------------------------------------------------------------------------------
def _dpapi(data: bytes, protect: bool) -> bytes:
    if sys.platform != "win32":  # also tells the type checker the rest is Windows-only
        raise OSError("DPAPI is Windows only")
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    inp = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = Blob()
    crypt32 = ctypes.windll.crypt32
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    ok = fn(ctypes.byref(inp), None if not protect else "clai-reopen backups", None, None, None, 0x1,
            ctypes.byref(out))  # 0x1: CRYPTPROTECT_UI_FORBIDDEN
    if not ok:
        raise OSError(ctypes.GetLastError(), "DPAPI failed")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


# -- macOS: Keychain ----------------------------------------------------------------------------------------
def _mac_store(key_id: str, secret: str) -> None:
    # `security -i` reads commands from stdin: the key isn't on any command line
    cmd = f'add-generic-password -U -a "{key_id}" -s "{SERVICE}" -w "{secret}"\n'
    subprocess.run(["security", "-i"], input=cmd, text=True, capture_output=True, timeout=30, check=True)


def _mac_load(key_id: str) -> str | None:
    r = subprocess.run(["security", "find-generic-password", "-a", key_id, "-s", SERVICE, "-w"],
                       capture_output=True, text=True, timeout=30)
    return r.stdout.strip() or None if r.returncode == 0 else None


def _mac_forget(key_id: str) -> None:
    subprocess.run(["security", "delete-generic-password", "-a", key_id, "-s", SERVICE],
                   capture_output=True, timeout=30)


# -- Linux: Secret Service ----------------------------------------------------------------------------------
def _secret_tool() -> str | None:
    return shutil.which("secret-tool")


def _st_store(key_id: str, secret: str) -> bool:
    tool = _secret_tool()
    if not tool:
        return False
    r = subprocess.run([tool, "store", f"--label={SERVICE}", "service", SERVICE, "key", key_id],
                       input=secret, text=True, capture_output=True, timeout=60)
    return r.returncode == 0


def _st_load(key_id: str) -> str | None:
    tool = _secret_tool()
    if not tool:
        return None
    r = subprocess.run([tool, "lookup", "service", SERVICE, "key", key_id], capture_output=True, text=True,
                       timeout=60)
    return r.stdout.strip() or None if r.returncode == 0 else None


def _st_forget(key_id: str) -> None:
    tool = _secret_tool()
    if tool:
        subprocess.run([tool, "clear", "service", SERVICE, "key", key_id], capture_output=True, timeout=60)


# -- the interface ------------------------------------------------------------------------------------------
def remember(key_id: str, master: bytes) -> str:
    """Keep the key; returns where ("dpapi", "keychain", "secret-service", "file")."""
    secret = base64.b64encode(master).decode()
    if sys.platform == "win32" and not _file_only():
        data = _read_file()
        data[key_id] = {"dpapi": base64.b64encode(_dpapi(master, True)).decode()}
        _write_file(data)
        return "dpapi"
    if sys.platform == "darwin" and not _file_only():
        _mac_store(key_id, secret)
        return "keychain"
    try:
        if not _file_only() and _st_store(key_id, secret):
            return "secret-service"
    except (OSError, subprocess.SubprocessError):
        log.debug("secret-tool store failed", exc_info=True)
    data = _read_file()
    data[key_id] = {"plain": secret}
    _write_file(data)
    return "file"


def load(key_id: str) -> bytes | None:
    try:
        if _file_only():
            rec = _read_file().get(key_id)
            return base64.b64decode(rec["plain"]) if isinstance(rec, dict) and rec.get("plain") else None
        if sys.platform == "win32":
            rec = _read_file().get(key_id)
            if isinstance(rec, dict) and rec.get("dpapi"):
                return _dpapi(base64.b64decode(rec["dpapi"]), False)
            return None
        if sys.platform == "darwin":
            s = _mac_load(key_id)
            return base64.b64decode(s) if s else None
        s = _st_load(key_id)
        if s:
            return base64.b64decode(s)
        rec = _read_file().get(key_id)
        if isinstance(rec, dict) and rec.get("plain"):
            return base64.b64decode(rec["plain"])
    except (OSError, ValueError, subprocess.SubprocessError):
        log.debug("loading the remembered backup key failed", exc_info=True)
    return None


def forget(key_id: str) -> None:
    try:
        if _file_only():
            pass
        elif sys.platform == "darwin":
            _mac_forget(key_id)
        elif sys.platform != "win32":
            _st_forget(key_id)
    except (OSError, subprocess.SubprocessError):
        pass
    data = _read_file()
    if data.pop(key_id, None) is not None:
        _write_file(data)
