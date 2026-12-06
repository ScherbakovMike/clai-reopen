"""Minimal Win32 process helpers via ctypes (Windows only; import-safe elsewhere)."""

from __future__ import annotations

import ctypes
import sys
from dataclasses import dataclass

FILETIME_UNIX_OFFSET = 116444736000000000  # 100ns intervals between 1601-01-01 and 1970-01-01

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x0001
STILL_ACTIVE = 259
TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


def filetime_to_unix_ms(ft: int) -> int:
    return (ft - FILETIME_UNIX_OFFSET) // 10_000


def unix_ms_to_filetime(ms: int) -> int:
    return ms * 10_000 + FILETIME_UNIX_OFFSET


@dataclass
class ProcInfo:
    pid: int
    ppid: int
    exe: str


if sys.platform == "win32":
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _FILETIME(ctypes.Structure):
        _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(_FILETIME)] * 4
    _k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _k32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _k32.GetTickCount64.restype = ctypes.c_ulonglong
    _k32.GetShortPathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    _k32.GetShortPathNameW.restype = wintypes.DWORD
    _k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
    _k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.TerminateProcess.restype = wintypes.BOOL

    def process_creation_filetime(pid: int) -> int | None:
        """Creation FILETIME of a *running* process, -1 if it runs but can't be queried, None if gone."""
        h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            err = ctypes.get_last_error()
            return -1 if err == 5 else None  # 5 = access denied -> exists
        try:
            code = wintypes.DWORD()
            if _k32.GetExitCodeProcess(h, ctypes.byref(code)) and code.value != STILL_ACTIVE:
                return None
            c, e, k, u = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
            if not _k32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
                return -1
            return (c.hi << 32) | c.lo
        finally:
            _k32.CloseHandle(h)

    def list_processes() -> list[ProcInfo]:
        snap = _k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == INVALID_HANDLE_VALUE:
            return []
        out: list[ProcInfo] = []
        try:
            pe = _PROCESSENTRY32W()
            pe.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = _k32.Process32FirstW(snap, ctypes.byref(pe))
            while ok:
                out.append(ProcInfo(pe.th32ProcessID, pe.th32ParentProcessID, pe.szExeFile))
                ok = _k32.Process32NextW(snap, ctypes.byref(pe))
        finally:
            _k32.CloseHandle(snap)
        return out

    def process_image_path(pid: int) -> str | None:
        """Full path of a running process's executable; None if it is gone or can't be queried."""
        h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return None
        try:
            buf = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(buf))
            if not _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return None
            return buf.value
        finally:
            _k32.CloseHandle(h)

    def terminate_process(pid: int) -> bool:
        h = _k32.OpenProcess(PROCESS_TERMINATE, False, pid)
        if not h:
            return False
        try:
            return bool(_k32.TerminateProcess(h, 1))
        finally:
            _k32.CloseHandle(h)

    def process_session_id(pid: int) -> int | None:
        sid = wintypes.DWORD()
        if _k32.ProcessIdToSessionId(pid, ctypes.byref(sid)):
            return sid.value
        return None

    def tick_count_ms() -> int:
        return int(_k32.GetTickCount64())

    def short_path(path: str) -> str:
        buf = ctypes.create_unicode_buffer(1024)
        n = _k32.GetShortPathNameW(path, buf, 1024)
        return buf.value if 0 < n < 1024 else path

    class _WTSINFOW(ctypes.Structure):
        _fields_ = [
            ("State", ctypes.c_int),
            ("SessionId", wintypes.DWORD),
            ("IncomingBytes", wintypes.DWORD),
            ("OutgoingBytes", wintypes.DWORD),
            ("IncomingFrames", wintypes.DWORD),
            ("OutgoingFrames", wintypes.DWORD),
            ("IncomingCompressedBytes", wintypes.DWORD),
            ("OutgoingCompressedBytes", wintypes.DWORD),
            ("WinStationName", wintypes.WCHAR * 32),  # WINSTATIONNAME_LENGTH
            ("Domain", wintypes.WCHAR * 17),  # DOMAIN_LENGTH
            ("UserName", wintypes.WCHAR * 21),  # USERNAME_LENGTH + 1
            ("ConnectTime", ctypes.c_longlong),
            ("DisconnectTime", ctypes.c_longlong),
            ("LastInputTime", ctypes.c_longlong),
            ("LogonTime", ctypes.c_longlong),
            ("CurrentTime", ctypes.c_longlong),
        ]

    _WTS_CURRENT_SESSION = 0xFFFFFFFF
    _WTS_SESSION_INFO = 24  # WTS_INFO_CLASS.WTSSessionInfo

    def session_logon_filetime() -> int | None:
        """Logon time (FILETIME, UTC) of this process's Windows session; None if unavailable.

        WTSQuerySessionInformationW on the current session needs no elevation (unlike winlogon.exe)."""
        try:
            wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
        except OSError:
            return None
        wts.WTSQuerySessionInformationW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
                                                    ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
        wts.WTSQuerySessionInformationW.restype = wintypes.BOOL
        wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]
        wts.WTSFreeMemory.restype = None
        buf = ctypes.c_void_p()
        size = wintypes.DWORD()
        if not wts.WTSQuerySessionInformationW(None, _WTS_CURRENT_SESSION, _WTS_SESSION_INFO,
                                               ctypes.byref(buf), ctypes.byref(size)):
            return None
        try:
            if not buf.value or size.value < ctypes.sizeof(_WTSINFOW):
                return None
            logon = int(_WTSINFOW.from_address(buf.value).LogonTime)
            return logon if logon > 0 else None
        finally:
            wts.WTSFreeMemory(buf)

else:  # pragma: no cover - non-Windows stubs

    def session_logon_filetime() -> int | None:
        return None

    def process_creation_filetime(pid: int) -> int | None:
        raise OSError("Windows only")

    def list_processes() -> list[ProcInfo]:
        return []

    def process_session_id(pid: int) -> int | None:
        return None

    def process_image_path(pid: int) -> str | None:
        return None

    def terminate_process(pid: int) -> bool:
        return False

    def tick_count_ms() -> int:
        raise OSError("Windows only")

    def short_path(path: str) -> str:
        return path
