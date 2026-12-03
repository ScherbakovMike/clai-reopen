"""One window per user: launching the app again brings the open (or hidden-in-the-tray) window forward
instead of opening a second one.

The process that owns a window listens on a localhost port and writes the port and a random token to
<state>/window.json (readable by this user only). A new launch sends "<token> show"; the token keeps
other local users out, and "show" is the only thing it can ask for.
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

from clai_reopen import paths

log = logging.getLogger(__name__)

FILE = "window.json"
SHOW = b"show"


def info_file() -> Path:
    return paths.state_dir() / FILE


class Server:
    """Answers "show" requests for this process's window; `on_show` runs on the server thread (queue it)."""

    def __init__(self, on_show: Callable[[], None]):
        self.on_show = on_show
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
            json.dump({"pid": os.getpid(), "port": self.port, "token": self.token}, f)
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
                    if hmac.compare_digest(data, self.token.encode() + b" " + SHOW):
                        self.on_show()
                        conn.sendall(b"ok\n")
                    else:
                        conn.sendall(b"no\n")
                except OSError:
                    continue
                except Exception:
                    log.exception("handling a show request failed")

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


def ask_running_window_to_show(timeout: float = 2.0) -> bool:
    """True if a running clai-reopen took the request (and shows its window)."""
    try:
        info = json.loads(info_file().read_text(encoding="utf-8"))
        port, token, pid = int(info["port"]), str(info["token"]), int(info.get("pid") or 0)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False
    if pid == os.getpid():
        return False
    if sys.platform == "win32" and pid:
        try:  # we were just started by the user, so we may hand the foreground to the window we wake up
            import ctypes

            ctypes.windll.user32.AllowSetForegroundWindow(pid)
        except (AttributeError, OSError):
            pass
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
            s.sendall(token.encode() + b" " + SHOW + b"\n")
            return s.recv(16).startswith(b"ok")
    except OSError:
        return False
