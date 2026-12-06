"""One window per user: launching the app again brings the open (or hidden-in-the-tray) window forward
instead of opening a second one.

The process that owns a window listens on a localhost port and writes the port and a random token to
<state>/window.json (readable by this user only). A new launch sends "<token> show"; the Windows
installer sends "<token> quit" before it replaces the program files, and `clai-reopen update` sends
"<token> restart" after it has (the process then starts the new version and exits). The token keeps other
local users out, and these three are the only things it can ask for.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import secrets
import socket
import sys
import threading
from collections.abc import Callable
from pathlib import Path

from clai_reopen import __version__, paths

log = logging.getLogger(__name__)

FILE = "window.json"
SHOW, QUIT, RESTART = b"show", b"quit", b"restart"


def info_file() -> Path:
    return paths.state_dir() / FILE


class Server:
    """Answers "show", "quit" and "restart" requests for this process's window; the callbacks run on the
    server thread (queue them). `agent`: the window belongs to the sign-in agent, which the installer
    starts again."""

    def __init__(self, on_show: Callable[[], None], on_quit: Callable[[], None] | None = None,
                 agent: bool = False, on_restart: Callable[[], None] | None = None):
        self.on_show = on_show
        self.on_quit = on_quit
        self.on_restart = on_restart
        self.agent = agent
        self.token = secrets.token_hex(16)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.sock.settimeout(0.5)  # lets close() end the loop on every OS
        self.port = self.sock.getsockname()[1]
        self._stop = threading.Event()
        self._write_info()
        self._thread = threading.Thread(target=self._serve, name="clai-reopen-instance", daemon=True)
        self._thread.start()

    def _write_info(self):
        p = info_file()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{FILE}.{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "port": self.port, "token": self.token, "agent": self.agent,
                       "version": __version__}, f)
        tmp.replace(p)

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with conn:
                try:
                    conn.settimeout(2)
                    data = conn.recv(256).strip()
                    token = self.token.encode() + b" "
                    if hmac.compare_digest(data, token + SHOW):
                        self.on_show()
                        conn.sendall(b"ok\n")
                    elif self.on_quit is not None and hmac.compare_digest(data, token + QUIT):
                        conn.sendall(b"ok\n")
                        self.on_quit()
                    elif self.on_restart is not None and hmac.compare_digest(data, token + RESTART):
                        conn.sendall(b"ok\n")
                        self.on_restart()
                    else:
                        conn.sendall(b"no\n")
                except OSError:
                    continue
                except Exception:
                    log.exception("handling a request failed")

    def close(self):
        if self._stop.is_set():
            return
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        try:  # only our own file: a newer window may have taken over
            p = info_file()
            if json.loads(p.read_text(encoding="utf-8")).get("token") == self.token:
                p.unlink()
        except (OSError, ValueError, AttributeError):
            pass


def running_window() -> dict | None:
    """What <state>/window.json says about the process that owns a window: pid, port, token, agent (and
    its version, for a look from outside)."""
    try:
        info = json.loads(info_file().read_text(encoding="utf-8"))
        return {"pid": int(info.get("pid") or 0), "port": int(info["port"]), "token": str(info["token"]),
                "agent": bool(info.get("agent"))}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _send(info: dict, what: bytes, timeout: float) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", info["port"]), timeout=timeout) as s:
            s.sendall(info["token"].encode() + b" " + what + b"\n")
            return s.recv(16).startswith(b"ok")
    except OSError:
        return False


def ask_running_window_to_quit(info: dict, timeout: float = 2.0) -> bool:
    """True if the window's process took the request; it then quits (an agent stops too)."""
    return info.get("pid") != os.getpid() and _send(info, QUIT, timeout)


def ask_running_window_to_restart(timeout: float = 2.0) -> bool:
    """After an update: True if a running clai-reopen took the request (it starts the new version)."""
    info = running_window()
    return info is not None and info["pid"] != os.getpid() and _send(info, RESTART, timeout)


def ask_running_window_to_show(timeout: float = 2.0) -> bool:
    """True if a running clai-reopen took the request (and shows its window)."""
    info = running_window()
    if info is None or info["pid"] == os.getpid():
        return False
    if sys.platform == "win32" and info["pid"]:
        try:  # we were just started by the user, so we may hand the foreground to the window we wake up
            import ctypes

            ctypes.windll.user32.AllowSetForegroundWindow(info["pid"])
        except (AttributeError, OSError):
            pass
    return _send(info, SHOW, timeout)
