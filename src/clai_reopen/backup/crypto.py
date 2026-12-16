"""Password protection for backups: AES-256-GCM in 1 MiB chunks (the `cryptography` package, an optional
extra: `pip install "clai-reopen[encryption]"`; the installers bundle it).

Keys: scrypt(password, salt) gives a master key once per backup folder and machine (`KeyInfo`, kept in
machine.json with a check value, so a wrong password is told at once). Each file gets its own subkey,
HMAC-SHA256(master, "clai-reopen/file/v1" + a random file salt), so the master key is derived once per run
however many files there are, and no two files share a key.

File layout:
    magic "CLAIENC1" | version 1 | scrypt log2(n), r, p | kdf salt (16) | file salt (16) | chunk log2 (1)
    then chunks: AES-GCM(subkey, nonce = 7 zero bytes + counter (4, big-endian) + last flag (1),
                         plaintext <= chunk size, aad = the header)
Every chunk is chunk size + 16 bytes except the last, which carries the last flag: a file cut short or with
chunks swapped fails to decrypt instead of giving shorter or reordered data. An empty file is one last chunk
of 16 bytes. The header is the AAD of every chunk, so it can't be changed either.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import struct
from collections.abc import Iterator
from dataclasses import dataclass
from typing import BinaryIO

MAGIC = b"CLAIENC1"
VERSION = 1
SCRYPT_LOG_N = 17  # n = 131072, r = 8: 128 MiB of memory, about half a second
SCRYPT_R = 8
SCRYPT_P = 1
CHUNK_LOG2 = 20  # 1 MiB
TAG = 16
_HEADER = struct.Struct(">8sBBBB16s16sB")
HEADER_SIZE = _HEADER.size
_CHECK = b"clai-reopen/check/v1"
_FILE = b"clai-reopen/file/v1"


class CryptoError(Exception):
    """A wrong password, a damaged or cut-short file, or no encryption support in this install."""


class WrongPassword(CryptoError):
    pass


def available() -> bool:
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401
    except ImportError:
        return False
    return True


def _aesgcm(key: bytes):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:
        import importlib.util

        if importlib.util.find_spec("cryptography") is not None:  # there, but broken: say why
            raise CryptoError(f"the 'cryptography' package didn't load: {exc}") from exc
        raise CryptoError("password protection needs the 'cryptography' package: "
                          "pipx inject clai-reopen cryptography") from exc
    return AESGCM(key)


def derive(password: str, salt: bytes, log_n: int = SCRYPT_LOG_N, r: int = SCRYPT_R, p: int = SCRYPT_P) -> bytes:
    n = 1 << log_n
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=32,
                          maxmem=256 * r * n + (1 << 20))


@dataclass(frozen=True)
class KeyInfo:
    """What is kept next to the backups (machine.json): enough to check a password, nothing to recover it."""

    salt: bytes
    check: bytes
    log_n: int = SCRYPT_LOG_N
    r: int = SCRYPT_R
    p: int = SCRYPT_P

    @property
    def key_id(self) -> str:
        return hashlib.sha256(self.salt + self.check).hexdigest()[:16]

    def to_json(self) -> dict:
        return {"kdf": "scrypt", "log_n": self.log_n, "r": self.r, "p": self.p,
                "salt": base64.b64encode(self.salt).decode(), "check": base64.b64encode(self.check).decode()}

    @staticmethod
    def from_json(d: object) -> KeyInfo | None:
        if not isinstance(d, dict) or d.get("kdf") != "scrypt":
            return None
        try:
            return KeyInfo(salt=base64.b64decode(d["salt"]), check=base64.b64decode(d["check"]),
                           log_n=int(d["log_n"]), r=int(d["r"]), p=int(d["p"]))
        except (KeyError, TypeError, ValueError):
            return None


def new_key(password: str) -> tuple[KeyInfo, bytes]:
    salt = os.urandom(16)
    master = derive(password, salt)
    return KeyInfo(salt=salt, check=hmac.new(master, _CHECK, hashlib.sha256).digest()), master


def unlock(info: KeyInfo, password: str) -> bytes:
    """The master key for this password; WrongPassword if it isn't the one the backups were made with."""
    master = derive(password, info.salt, info.log_n, info.r, info.p)
    if not hmac.compare_digest(hmac.new(master, _CHECK, hashlib.sha256).digest(), info.check):
        raise WrongPassword("wrong password")
    return master


def matches(info: KeyInfo, master: bytes) -> bool:
    return hmac.compare_digest(hmac.new(master, _CHECK, hashlib.sha256).digest(), info.check)


def _subkey(master: bytes, file_salt: bytes) -> bytes:
    return hmac.new(master, _FILE + file_salt, hashlib.sha256).digest()


def _nonce(counter: int, last: bool) -> bytes:
    return b"\0" * 7 + struct.pack(">I", counter) + (b"\1" if last else b"\0")


def encrypt_stream(src: BinaryIO, dst: BinaryIO, master: bytes, info: KeyInfo) -> int:
    """Encrypt everything read from src into dst; returns the bytes written."""
    file_salt = os.urandom(16)
    header = _HEADER.pack(MAGIC, VERSION, info.log_n, info.r, info.p, info.salt, file_salt, CHUNK_LOG2)
    gcm = _aesgcm(_subkey(master, file_salt))
    size = 1 << CHUNK_LOG2
    dst.write(header)
    written = len(header)
    counter = 0
    chunk = src.read(size)
    while True:
        nxt = src.read(size) if len(chunk) == size else b""
        last = not nxt
        if counter >= 0xFFFFFFFF:
            raise CryptoError("file too large to encrypt")
        out = gcm.encrypt(_nonce(counter, last), chunk, header)
        dst.write(out)
        written += len(out)
        if last:
            return written
        counter += 1
        chunk = nxt


def read_header(src: BinaryIO) -> tuple[bytes, KeyInfo, bytes, int]:
    """(header bytes, the key's KDF settings (check value unknown here), file salt, chunk size)."""
    header = src.read(HEADER_SIZE)
    if len(header) != HEADER_SIZE:
        raise CryptoError("not a clai-reopen encrypted file (too short)")
    magic, version, log_n, r, p, salt, file_salt, chunk_log2 = _HEADER.unpack(header)
    if magic != MAGIC:
        raise CryptoError("not a clai-reopen encrypted file")
    if version != VERSION or not (10 <= log_n <= 22 and 1 <= r <= 32 and 1 <= p <= 16 and 12 <= chunk_log2 <= 26):
        raise CryptoError(f"unsupported encrypted file (version {version})")
    return header, KeyInfo(salt=salt, check=b"", log_n=log_n, r=r, p=p), file_salt, 1 << chunk_log2


def decrypt_chunks(src: BinaryIO, master: bytes) -> Iterator[bytes]:
    """The plaintext, chunk by chunk. Raises CryptoError on a wrong key or a damaged file (possibly after
    some chunks were yielded: write them somewhere temporary and keep them only when this finishes)."""
    from cryptography.exceptions import InvalidTag

    header, _info, file_salt, size = read_header(src)
    gcm = _aesgcm(_subkey(master, file_salt))
    counter = 0
    block = src.read(size + TAG)
    while True:
        nxt = src.read(size + TAG) if len(block) == size + TAG else b""
        last = not nxt
        if len(block) < TAG:
            raise CryptoError("the encrypted file is cut short")
        try:
            yield gcm.decrypt(_nonce(counter, last), block, header)
        except InvalidTag as exc:
            raise CryptoError("wrong password, or the file is damaged or cut short") from exc
        if last:
            return
        counter += 1
        block = nxt


def kdf_salt_of(src: BinaryIO) -> bytes:
    """The KDF salt an encrypted file was made with (to find which key opens it)."""
    pos = src.tell()
    try:
        return read_header(src)[1].salt
    finally:
        src.seek(pos)


def encrypt_bytes(data: bytes, master: bytes, info: KeyInfo) -> bytes:
    import io

    out = io.BytesIO()
    encrypt_stream(io.BytesIO(data), out, master, info)
    return out.getvalue()


def decrypt_bytes(data: bytes, master: bytes) -> bytes:
    import io

    return b"".join(decrypt_chunks(io.BytesIO(data), master))
