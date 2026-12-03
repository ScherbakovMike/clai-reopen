"""A small D-Bus client for the session bus: enough to export a tray icon (StatusNotifierItem) and its menu,
and to send a notification. Pure Python, as the app has no dependencies.

Messages follow the D-Bus specification: written little-endian, read in either byte order. One reader
thread receives everything: it answers method calls on exported objects (handlers must not block or make
calls themselves), hands replies to waiting `call()`s, and passes signals to `on_signal`.
"""

from __future__ import annotations

import itertools
import logging
import os
import socket
import struct
import sys
import threading
from collections.abc import Callable
from typing import Any, NamedTuple

log = logging.getLogger(__name__)

BUS_NAME, BUS_PATH, BUS_IFACE = "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus"
METHOD_CALL, METHOD_RETURN, ERROR, SIGNAL = 1, 2, 3, 4
NO_REPLY_EXPECTED = 0x1
F_PATH, F_INTERFACE, F_MEMBER, F_ERROR_NAME, F_REPLY_SERIAL, F_DESTINATION, F_SENDER, F_SIGNATURE = range(1, 9)
_FIELD_SIGS = {F_PATH: "o", F_INTERFACE: "s", F_MEMBER: "s", F_ERROR_NAME: "s", F_REPLY_SERIAL: "u",
               F_DESTINATION: "s", F_SENDER: "s", F_SIGNATURE: "g"}
MAX_MESSAGE = 128 * 1024 * 1024

_FIXED = {"y": "B", "b": "I", "n": "h", "q": "H", "i": "i", "u": "I", "x": "q", "t": "Q", "d": "d", "h": "I"}
_ALIGN = {"y": 1, "b": 4, "n": 2, "q": 2, "i": 4, "u": 4, "x": 8, "t": 8, "d": 8, "h": 4, "s": 4, "o": 4,
          "g": 1, "v": 1, "a": 4, "(": 8, "{": 8}


class Variant(NamedTuple):
    sig: str
    value: Any


class DBusError(Exception):
    def __init__(self, name: str, message: str = ""):
        super().__init__(f"{name}: {message}" if message else name)
        self.name = name


def split_types(sig: str) -> list[str]:
    """'sa{sv}(ii)' -> ['s', 'a{sv}', '(ii)']"""
    out, i = [], 0
    while i < len(sig):
        j = _type_end(sig, i)
        out.append(sig[i:j])
        i = j
    return out


def _type_end(sig: str, i: int) -> int:
    c = sig[i]
    if c == "a":
        return _type_end(sig, i + 1)
    if c in "({":
        close, depth, j = ")" if c == "(" else "}", 0, i
        while j < len(sig):
            if sig[j] in "({":
                depth += 1
            elif sig[j] in ")}":
                depth -= 1
                if depth == 0:
                    return j + 1
            j += 1
        raise ValueError(f"unbalanced signature {sig!r} (expected {close})")
    if c in _ALIGN:
        return i + 1
    raise ValueError(f"bad signature {sig!r}")


class Writer:
    def __init__(self):
        self.buf = bytearray()

    def pad(self, n: int) -> None:
        self.buf += b"\0" * (-len(self.buf) % n)

    def write(self, sig: str, args: tuple | list) -> None:
        """One value per complete type in `sig`."""
        for t, v in zip(split_types(sig), args, strict=True):
            self._one(t, v)

    def _one(self, t: str, v: Any) -> None:
        c = t[0]
        if c in _FIXED:
            self.pad(_ALIGN[c])
            self.buf += struct.pack("<" + _FIXED[c], int(v) if c == "b" else v)
        elif c in "so":
            b = v.encode()
            self.pad(4)
            self.buf += struct.pack("<I", len(b)) + b + b"\0"
        elif c == "g":
            b = v.encode()
            self.buf += bytes([len(b)]) + b + b"\0"
        elif c == "v":
            self._one("g", v.sig)
            self._one(v.sig, v.value)
        elif c == "(":
            self.pad(8)
            for st, sv in zip(split_types(t[1:-1]), v, strict=True):
                self._one(st, sv)
        elif c == "a":
            elem = t[1:]
            self.pad(4)
            at = len(self.buf)
            self.buf += b"\0\0\0\0"
            self.pad(_ALIGN[elem[0]])  # padding before the first element is not part of the length
            start = len(self.buf)
            if elem[0] == "{":
                kt, vt = split_types(elem[1:-1])
                for k, ev in v.items():
                    self.pad(8)
                    self._one(kt, k)
                    self._one(vt, ev)
            elif elem == "y":
                self.buf += bytes(v)
            else:
                for ev in v:
                    self._one(elem, ev)
            struct.pack_into("<I", self.buf, at, len(self.buf) - start)
        else:
            raise ValueError(f"cannot write {t!r}")


class Reader:
    def __init__(self, buf: bytes, pos: int = 0, endian: str = "<"):
        self.buf, self.pos, self.e = buf, pos, endian

    def align(self, n: int) -> None:
        self.pos += -self.pos % n

    def read(self, sig: str) -> list:
        return [self._one(t) for t in split_types(sig)]

    def _one(self, t: str) -> Any:
        c = t[0]
        if c in _FIXED:
            self.align(_ALIGN[c])
            (v,) = struct.unpack_from(self.e + _FIXED[c], self.buf, self.pos)
            self.pos += struct.calcsize(_FIXED[c])
            return bool(v) if c == "b" else v
        if c in "so":
            self.align(4)
            (n,) = struct.unpack_from(self.e + "I", self.buf, self.pos)
            s = bytes(self.buf[self.pos + 4:self.pos + 4 + n]).decode("utf-8", "replace")
            self.pos += 5 + n
            return s
        if c == "g":
            n = self.buf[self.pos]
            s = bytes(self.buf[self.pos + 1:self.pos + 1 + n]).decode("ascii")
            self.pos += 2 + n
            return s
        if c == "v":
            sig = self._one("g")
            return Variant(sig, self._one(sig))
        if c == "(":
            self.align(8)
            return tuple(self._one(st) for st in split_types(t[1:-1]))
        if c == "a":
            elem = t[1:]
            self.align(4)
            (n,) = struct.unpack_from(self.e + "I", self.buf, self.pos)
            self.pos += 4
            self.align(_ALIGN[elem[0]])
            end = self.pos + n
            if elem == "y":
                self.pos = end
                return bytes(self.buf[end - n:end])
            if elem[0] == "{":
                kt, vt = split_types(elem[1:-1])
                d = {}
                while self.pos < end:
                    self.align(8)
                    k = self._one(kt)
                    d[k] = self._one(vt)
                return d
            items = []
            while self.pos < end:
                items.append(self._one(elem))
            return items
        raise ValueError(f"cannot read {t!r}")


class Message(NamedTuple):
    type: int
    flags: int
    serial: int
    fields: dict[int, Any]
    body: list

    @property
    def path(self) -> str:
        return self.fields.get(F_PATH, "")

    @property
    def interface(self) -> str:
        return self.fields.get(F_INTERFACE, "")

    @property
    def member(self) -> str:
        return self.fields.get(F_MEMBER, "")

    @property
    def sender(self) -> str:
        return self.fields.get(F_SENDER, "")


def encode(mtype: int, serial: int, fields: dict[int, Any], sig: str = "", args: tuple | list = (),
           flags: int = 0) -> bytes:
    body = Writer()
    if sig:
        body.write(sig, args)
        fields = {**fields, F_SIGNATURE: sig}
    h = Writer()
    h.buf += struct.pack("<BBBBII", ord("l"), mtype, flags, 1, len(body.buf), serial)
    h._one("a(yv)", [(k, Variant(_FIELD_SIGS[k], v)) for k, v in fields.items()])
    h.pad(8)
    return bytes(h.buf + body.buf)


def decode(data: bytes) -> Message:
    e = "<" if data[0:1] == b"l" else ">"
    mtype, flags, _, blen, serial = struct.unpack_from(e + "BBBII", data, 1)
    r = Reader(data, 12, e)
    fields = {code: var.value for code, var in r._one("a(yv)")}
    r.align(8)
    sig = fields.get(F_SIGNATURE, "")
    body = Reader(data, r.pos, e).read(sig) if sig else []
    return Message(mtype, flags, serial, fields, body)


def message_size(head: bytes) -> int:
    """Total size of a message from its first 16 bytes."""
    e = "<" if head[0:1] == b"l" else ">"
    blen, fields_len = struct.unpack_from(e + "I", head, 4)[0], struct.unpack_from(e + "I", head, 12)[0]
    return 16 + fields_len + (-(16 + fields_len) % 8) + blen


def session_bus_addresses() -> list[tuple[int, Any]]:
    """(family, address) pairs to try, from DBUS_SESSION_BUS_ADDRESS (unix transports only)."""
    if sys.platform == "win32":
        return []
    out: list[tuple[int, Any]] = []
    env = os.environ.get("DBUS_SESSION_BUS_ADDRESS", "")
    for addr in filter(None, env.split(";")):
        transport, _, params = addr.partition(":")
        if transport != "unix":
            continue
        kv = dict(p.split("=", 1) for p in params.split(",") if "=" in p)
        if "path" in kv:
            out.append((socket.AF_UNIX, _unescape(kv["path"])))
        elif "abstract" in kv:
            out.append((socket.AF_UNIX, "\0" + _unescape(kv["abstract"])))
    if not env:
        default = f"/run/user/{os.getuid()}/bus"
        if default and os.path.exists(default):
            out.append((socket.AF_UNIX, default))
    return out


def _unescape(s: str) -> str:
    out, i = bytearray(), 0
    while i < len(s):
        if s[i] == "%" and i + 2 < len(s):
            out.append(int(s[i + 1:i + 3], 16))
            i += 3
        else:
            out += s[i].encode()
            i += 1
    return out.decode()


Handler = Callable[[Message], tuple[str, Any] | None]


class Bus:
    """A connection to the session bus."""

    def __init__(self, timeout: float = 5.0):
        family_addrs = session_bus_addresses()
        if not family_addrs:
            raise OSError("no session bus (DBUS_SESSION_BUS_ADDRESS is not set)")
        err: OSError | None = None
        for family, addr in family_addrs:
            try:
                self.sock = socket.socket(family, socket.SOCK_STREAM)
                self.sock.settimeout(timeout)
                self.sock.connect(addr)
                break
            except OSError as exc:
                err = exc
        else:
            raise err or OSError("cannot connect to the session bus")
        self._auth()
        self.sock.settimeout(None)
        self._serial = itertools.count(1)
        self._send_lock = threading.Lock()
        self._pending: dict[int, list] = {}  # serial -> [event, reply]
        self._objects: dict[str, Handler] = {}
        self.on_signal: Callable[[Message], None] | None = None
        self.closed = False
        self._thread = threading.Thread(target=self._read_loop, name="clai-reopen-dbus", daemon=True)
        self._thread.start()
        self.unique_name = self.call(BUS_NAME, BUS_PATH, BUS_IFACE, "Hello")[0]

    def _auth(self):
        if sys.platform == "win32":
            raise OSError("no session bus on Windows")
        uid = str(os.getuid()).encode().hex()
        self.sock.sendall(b"\0AUTH EXTERNAL " + uid.encode() + b"\r\n")
        line = b""
        while not line.endswith(b"\r\n"):
            chunk = self.sock.recv(1)
            if not chunk:
                raise OSError("the session bus closed the connection during authentication")
            line += chunk
        if not line.startswith(b"OK "):
            raise OSError(f"session bus authentication failed: {line.strip().decode(errors='replace')}")
        self.sock.sendall(b"BEGIN\r\n")

    # -- sending -----------------------------------------------------------------------------------
    def _send(self, data: bytes) -> None:
        with self._send_lock:
            self.sock.sendall(data)

    def call(self, dest: str, path: str, iface: str, member: str, sig: str = "", args: tuple | list = (),
             timeout: float = 5.0) -> list:
        serial = next(self._serial)
        waiter: list = [threading.Event(), None]
        self._pending[serial] = waiter
        try:
            self._send(encode(METHOD_CALL, serial, {F_PATH: path, F_INTERFACE: iface, F_MEMBER: member,
                                                    F_DESTINATION: dest}, sig, args))
            if not waiter[0].wait(timeout):
                raise DBusError("org.freedesktop.DBus.Error.Timeout", f"{iface}.{member}")
        finally:
            self._pending.pop(serial, None)
        reply: Message | None = waiter[1]
        if reply is None:
            raise DBusError("org.freedesktop.DBus.Error.Disconnected", "the bus connection closed")
        if reply.type == ERROR:
            raise DBusError(reply.fields.get(F_ERROR_NAME, "error"), reply.body[0] if reply.body else "")
        return reply.body

    def emit(self, path: str, iface: str, member: str, sig: str = "", args: tuple | list = ()) -> None:
        self._send(encode(SIGNAL, next(self._serial), {F_PATH: path, F_INTERFACE: iface, F_MEMBER: member},
                          sig, args))

    def export(self, path: str, handler: Handler) -> None:
        """handler(msg) -> (signature, args) for the reply, or raises DBusError."""
        self._objects[path] = handler

    def add_match(self, rule: str) -> None:
        self.call(BUS_NAME, BUS_PATH, BUS_IFACE, "AddMatch", "s", (rule,))

    def close(self) -> None:
        self.closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()

    # -- receiving ---------------------------------------------------------------------------------
    def _recv_exact(self, n: int) -> bytes:
        out = bytearray()
        while len(out) < n:
            chunk = self.sock.recv(n - len(out))
            if not chunk:
                raise OSError("bus closed")
            out += chunk
        return bytes(out)

    def _read_loop(self):
        try:
            while True:
                head = self._recv_exact(16)
                size = message_size(head)
                if size > MAX_MESSAGE:
                    raise OSError("message too large")
                msg = decode(head + self._recv_exact(size - 16))
                self._dispatch(msg)
        except Exception as exc:
            if not self.closed:
                log.warning("session bus connection ended: %s", exc)
        finally:
            self.closed = True
            for waiter in list(self._pending.values()):
                waiter[0].set()

    def _dispatch(self, msg: Message) -> None:
        if msg.type in (METHOD_RETURN, ERROR):
            waiter = self._pending.get(msg.fields.get(F_REPLY_SERIAL, -1))
            if waiter:
                waiter[1] = msg
                waiter[0].set()
        elif msg.type == SIGNAL:
            if self.on_signal:
                try:
                    self.on_signal(msg)
                except Exception:
                    log.exception("signal handler failed")
        elif msg.type == METHOD_CALL:
            self._answer(msg)

    def _answer(self, msg: Message) -> None:
        sig, args = "", ()
        try:
            if msg.interface == "org.freedesktop.DBus.Peer":
                if msg.member == "GetMachineId":
                    sig, args = "s", (_machine_id(),)
            elif msg.path in self._objects:
                res = self._objects[msg.path](msg)
                if res:
                    sig, args = res
            else:
                raise DBusError("org.freedesktop.DBus.Error.UnknownObject", f"no object at {msg.path}")
        except DBusError as exc:
            if not msg.flags & NO_REPLY_EXPECTED:
                self._send(encode(ERROR, next(self._serial), {F_ERROR_NAME: exc.name, F_REPLY_SERIAL: msg.serial,
                                                              F_DESTINATION: msg.sender}, "s", (str(exc),)))
            return
        except Exception as exc:  # a bug here must not end the connection
            log.exception("D-Bus call %s.%s failed", msg.interface, msg.member)
            if not msg.flags & NO_REPLY_EXPECTED:
                self._send(encode(ERROR, next(self._serial), {F_ERROR_NAME: "org.freedesktop.DBus.Error.Failed",
                                                              F_REPLY_SERIAL: msg.serial,
                                                              F_DESTINATION: msg.sender}, "s", (str(exc),)))
            return
        if not msg.flags & NO_REPLY_EXPECTED:
            self._send(encode(METHOD_RETURN, next(self._serial), {F_REPLY_SERIAL: msg.serial,
                                                                  F_DESTINATION: msg.sender}, sig, args))


def _machine_id() -> str:
    for p in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        try:
            with open(p) as f:
                return f.read().strip()
        except OSError:
            continue
    return ""
