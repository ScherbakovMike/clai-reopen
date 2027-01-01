"""One session = one zip file:

    session.json      the manifest: tool, ids, title, folder, the machine and environment it came from, and
                      every file's relative path, size, SHA-256 and time
    native/<path>     the session's files exactly as the CLI wrote them (a JSONL file up to its last whole line,
                      a database as a consistent copy)
    extras/<name>     its lines of shared files (prompt history) and database rows, put back on restore

With a password the whole zip is encrypted (crypto.py) and the file ends in .zip.enc.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO, cast

from clai_reopen.backup import crypto
from clai_reopen.backup.layout import FORMAT, PARTIAL_SUFFIX
from clai_reopen.backup.sessions import JSONL, SQLITE, SessionSet, jsonl_cut, sqlite_snapshot

MANIFEST = "session.json"
NATIVE = "native/"
EXTRAS = "extras/"
_COPY = 1 << 20


class ArchiveError(Exception):
    pass


def _copy_into(zf: zipfile.ZipFile, arcname: str, path: Path, limit: int | None, mtime_ms: int,
               on_bytes: Callable[[int], None] | None = None) -> tuple[int, str]:
    """Stream a file (its first `limit` bytes) into the zip; returns (bytes, sha256). on_bytes(n) after each
    block: a session of gigabytes takes minutes."""
    h = hashlib.sha256()
    n = 0
    size = path.stat().st_size if limit is None else limit
    info = zipfile.ZipInfo(arcname, date_time=_zip_time(mtime_ms))
    info.compress_type = zipfile.ZIP_DEFLATED
    with open(path, "rb") as src, zf.open(info, "w", force_zip64=size > (1 << 31)) as dst:
        while limit is None or n < limit:
            block = src.read(_COPY if limit is None else min(_COPY, limit - n))
            if not block:
                break
            dst.write(block)
            h.update(block)
            n += len(block)
            if on_bytes is not None:
                on_bytes(len(block))
    return n, h.hexdigest()


def _zip_time(mtime_ms: int) -> tuple[int, int, int, int, int, int]:
    import time

    t = time.localtime(max(mtime_ms / 1000, 315532800))  # zip can't hold times before 1980
    return (t.tm_year, t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec)


def build(sset: SessionSet, manifest: dict, work: Path,
          on_bytes: Callable[[int], None] | None = None) -> tuple[Path, dict]:
    """Write the session's zip into the folder `work` (a local temporary folder); returns it and the final
    manifest. A side file that vanished meanwhile is left out; the main file must be there. on_bytes(n): n
    more bytes of the session's files read."""
    out = work / "session.zip"
    files = []
    snap_dir = work / "db"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as zf:
        for i, item in enumerate(sset.items):
            try:
                st = item.path.stat()
                mtime_ms = int(st.st_mtime * 1000)
                if item.kind == SQLITE:
                    snap_dir.mkdir(exist_ok=True)
                    snap = snap_dir / f"{i}.db"
                    sqlite_snapshot(item.path, snap)
                    size, sha = _copy_into(zf, NATIVE + item.rel, snap, None, mtime_ms, on_bytes)
                    snap.unlink(missing_ok=True)
                elif item.kind == JSONL:
                    size, sha = _copy_into(zf, NATIVE + item.rel, item.path, jsonl_cut(item.path), mtime_ms,
                                           on_bytes)
                else:
                    size, sha = _copy_into(zf, NATIVE + item.rel, item.path, None, mtime_ms, on_bytes)
            except (OSError, Exception) as exc:
                if i == 0:
                    raise ArchiveError(f"{item.rel}: {exc}") from exc
                continue  # a tool-result or snapshot file removed while we read
            files.append({"path": item.rel, "kind": item.kind, "size": size, "sha256": sha, "mtime_ms": mtime_ms})
        for name, data in sset.extras.items():
            zf.writestr(EXTRAS + name, data)
        manifest = {**manifest, "format": FORMAT, "main": files[0]["path"] if files else "", "files": files,
                    "extras": sorted(sset.extras)}
        zf.writestr(MANIFEST, json.dumps(manifest, indent=1, ensure_ascii=False))
    return out, manifest


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            block = f.read(_COPY)
            if not block:
                return h.hexdigest()
            h.update(block)


class _Counted:
    """A file being written, hashed and counted on the way: the stored archive's SHA-256 without reading it
    back from the (cloud) folder."""

    def __init__(self, f, on_bytes: Callable[[int], None] | None):
        self.f, self.on_bytes = f, on_bytes
        self.h = hashlib.sha256()
        self.n = 0

    def write(self, data) -> int:
        self.f.write(data)
        self.h.update(data)
        self.n += len(data)
        if self.on_bytes is not None:
            self.on_bytes(len(data))
        return len(data)


def store(built: Path, dest: Path, key: tuple[crypto.KeyInfo, bytes] | None,
          on_bytes: Callable[[int], None] | None = None) -> tuple[int, str]:
    """Copy (or encrypt) a built zip into the backup folder under a temporary name, then rename it: a sync
    client never uploads half an archive under the real name. Returns (size, sha256) of the stored file.
    on_bytes(n): n more bytes written."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + PARTIAL_SUFFIX)
    try:
        with open(built, "rb") as src, open(tmp, "wb") as raw:
            dst = _Counted(raw, on_bytes)
            if key is None:
                shutil.copyfileobj(src, dst, _COPY)
            else:
                crypto.encrypt_stream(src, cast(BinaryIO, dst), key[1], key[0])  # it only calls write()
            raw.flush()
            os.fsync(raw.fileno())
        size, sha = dst.n, dst.h.hexdigest()
        if tmp.stat().st_size != size:
            raise ArchiveError(f"{dest.name}: {tmp.stat().st_size} bytes written, {size} expected")
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return size, sha


def fetch(stored: Path, work: Path, expected_sha: str | None, keys: dict[bytes, bytes]) -> Path:
    """A local, checked, decrypted copy of a stored archive (reading a cloud placeholder downloads it).
    keys: KDF salt -> master key, for encrypted archives."""
    local = work / "fetched.zip"
    try:
        if expected_sha:
            if file_sha256(stored) != expected_sha:
                raise ArchiveError(f"{stored.name} isn't the file that was backed up (its SHA-256 differs); "
                                   "it may still be syncing")
        if stored.name.endswith(".enc"):
            with open(stored, "rb") as src:
                salt = crypto.kdf_salt_of(src)
                master = keys.get(salt)
                if master is None:
                    raise crypto.WrongPassword("this backup needs its password")
                with open(local, "wb") as dst:
                    for block in crypto.decrypt_chunks(src, master):
                        dst.write(block)
        else:
            shutil.copyfile(stored, local)
    except BaseException:
        local.unlink(missing_ok=True)
        raise
    return local


def _safe(name: str) -> bool:
    p = Path(name)
    return bool(name) and not (p.is_absolute() or name.startswith(("/", "\\")) or ".." in p.parts
                               or ":" in name or "\\" in name)


def read_manifest(zf: zipfile.ZipFile) -> dict:
    try:
        m = json.loads(zf.read(MANIFEST))
    except (KeyError, ValueError, RecursionError) as exc:
        raise ArchiveError("the archive has no readable session.json") from exc
    if not isinstance(m, dict) or not isinstance(m.get("files"), list):
        raise ArchiveError("the archive's session.json is not a clai-reopen manifest")
    if int(m.get("format") or 0) > FORMAT:
        raise ArchiveError("this backup was made by a newer clai-reopen: update clai-reopen to restore it")
    return m


def unpack(zip_path: Path, dest: Path) -> tuple[dict, dict[str, Path], dict[str, bytes]]:
    """Check and unpack an archive into dest: (manifest, relative path -> unpacked file, extras). Every
    file's SHA-256 is checked against the manifest; a path that would leave dest is refused."""
    staged: dict[str, Path] = {}
    extras: dict[str, bytes] = {}
    try:
        zf = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as exc:
        raise ArchiveError("the archive is damaged") from exc
    with zf:
        manifest = read_manifest(zf)
        for name in zf.namelist():
            if not _safe(name):
                raise ArchiveError(f"the archive has an unsafe path: {name}")
        for f in manifest["files"]:
            rel = str(f.get("path") or "")
            if not _safe(rel):
                raise ArchiveError(f"the archive has an unsafe path: {rel}")
            target = dest.joinpath(*rel.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            h = hashlib.sha256()
            try:
                with zf.open(NATIVE + rel) as src, open(target, "wb") as dst:
                    while True:
                        block = src.read(_COPY)
                        if not block:
                            break
                        h.update(block)
                        dst.write(block)
            except (KeyError, zipfile.BadZipFile, OSError) as exc:
                raise ArchiveError(f"{rel} can't be read from the archive: {exc}") from exc
            if h.hexdigest() != f.get("sha256"):
                raise ArchiveError(f"{rel} is damaged in the archive (SHA-256 differs)")
            mtime = f.get("mtime_ms")
            if isinstance(mtime, int) and mtime > 0:
                try:
                    os.utime(target, (mtime / 1000, mtime / 1000))
                except OSError:
                    pass
            staged[rel] = target
        for name in manifest.get("extras") or []:
            if _safe(str(name)):
                try:
                    extras[str(name)] = zf.read(EXTRAS + str(name))
                except KeyError:
                    pass
    return manifest, staged, extras


def work_dir(prefix: str = "clai-reopen-backup-") -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix))
