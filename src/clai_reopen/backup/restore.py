"""Put backed-up sessions back, on this PC or another one.

First a plan (nothing written): for each session, where it goes (this PC, or a WSL distro), which folder it
belongs to here, and how it compares with what is here already:

  new            not on this PC
  same           this PC has the same files
  newer_here     this PC's copy has more in it: kept unless asked (`force`)
  newer_backup   the backup has more
  running        open in its CLI right now: never written to

Then the restore: the archive is checked (SHA-256 of the stored file, then of every file in it) and unpacked
next to the CLI's folder, and only then moved into place. Anything it replaces is moved to
<CLI folder>/.clai-reopen-restore/<time>/ first, so a restore can be undone by hand.

Folders: a session keeps its folder when that folder exists here. Otherwise the home folder it came from is
mapped to this one's (C:\\Users\\mike\\app -> /home/alice/app), after any mappings given (`--map OLD=NEW`).
"""

from __future__ import annotations

import logging
import os
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from clai_reopen.backup import archive, crypto, layout
from clai_reopen.backup.engine import (
    BackupError,
    NeedPassword,
    key_info,
    machine_masters,
    old_key_infos,
    read_machine,
)
from clai_reopen.backup.sessions import RestoreError, adapter, map_path
from clai_reopen.model import Env, now_ms

log = logging.getLogger(__name__)

NEW, SAME, NEWER_HERE, NEWER_BACKUP, RUNNING = "new", "same", "newer_here", "newer_backup", "running"
SAFETY_DIR = ".clai-reopen-restore"


@dataclass
class Planned:
    entry: dict  # the index entry (with "machine_id" and "key")
    version: dict  # the archive to restore (the newest unless chosen)
    src: object  # the Source of the target environment
    state: str
    cwd: str  # the session's folder here
    mappings: list[tuple[str, str]] = field(default_factory=list)
    note: str = ""

    @property
    def env(self) -> Env:
        return self.src.env  # type: ignore[attr-defined]

    @property
    def tool(self) -> str:
        return str(self.entry.get("tool"))

    @property
    def session_id(self) -> str:
        return str(self.entry.get("session_id"))


@dataclass
class Restored:
    planned: Planned
    ok: bool
    message: str
    session_id: str = ""  # the id it has now (a new one for a copy)


def _exists(src, native_path: str) -> bool:
    try:
        p = src.env.reachable_path(native_path)
        return bool(p and p.is_dir())
    except OSError:
        return False


def pick_target(entry: dict, sources: list, env_filter: str | None = None):
    """The environment a session goes back to: the one it came from if this PC has it (the same PC, or the
    same WSL distro), else this PC's own (the first source)."""
    from clai_reopen import tools
    from clai_reopen.sources import matches_env

    pool = [s for s in sources if matches_env(s.env.env_id, env_filter)] if env_filter else list(sources)
    if not pool:
        return None
    tool = tools.get(str(entry.get("tool")))
    same = next((s for s in pool if s.env.env_id == entry.get("env_id")), None)
    if same is not None:
        return same
    if env_filter:
        return next((s for s in pool if tool.present(s.env)), pool[0])
    return pool[0]


def _mappings(entry: dict, src, user_maps: list[tuple[str, str]]) -> list[tuple[str, str]]:
    maps = list(user_maps)
    old_home = str(entry.get("native_home") or "")
    new_home = src.env.native_home
    if old_home and new_home and old_home.rstrip("\\/") != new_home.rstrip("\\/"):
        maps.append((old_home, new_home))
    return maps


def _running(src) -> set[str]:
    from clai_reopen.detect.scan import _collect

    try:
        _epoch, _alive, data, _errors = _collect(src, now_ms(), live_only=True)
    except Exception:
        log.debug("liveness check before a restore failed", exc_info=True)
        return set()
    out = set()
    for td in data.values():
        for e in td.entries:
            if e.alive:
                out.add(e.session_id.lower())
    return out


def _local_state(entry: dict, version: dict, src) -> str:
    ad = adapter(str(entry.get("tool")))
    try:
        local = ad.find_local(src.env, str(entry.get("session_id")))
    except OSError:
        local = None
    if local is None:
        return NEW
    main = version.get("main") or {}
    try:
        st = local.stat()
    except OSError:
        return NEW
    size = int(main.get("size") or 0)
    if entry.get("tool") == "agy":  # a database: compare by time
        if abs(int(st.st_mtime * 1000) - int(main.get("mtime_ms") or 0)) < 2000:
            return SAME
        return NEWER_HERE if st.st_mtime * 1000 > int(main.get("mtime_ms") or 0) else NEWER_BACKUP
    if st.st_size == size:
        try:
            if archive.file_sha256(local) == main.get("sha256"):
                return SAME
        except OSError:
            pass
        return NEWER_HERE if st.st_mtime * 1000 > int(main.get("mtime_ms") or 0) else NEWER_BACKUP
    # transcripts only grow: the longer one has more in it
    return NEWER_HERE if st.st_size > size else NEWER_BACKUP


def plan(entries: list[dict], sources: list, env_filter: str | None = None,
         user_maps: list[tuple[str, str]] | None = None, version_files: dict[str, str] | None = None) -> list[Planned]:
    """What restoring these entries would do. version_files: entry key -> archive file, to pick an older
    version (default: the newest)."""
    out = []
    running_by_env: dict[str, set[str]] = {}
    for entry in entries:
        versions = entry.get("versions") or []
        want = (version_files or {}).get(str(entry.get("key")))
        version = next((v for v in versions if v.get("file") == want), versions[0] if versions else {})
        src = pick_target(entry, sources, env_filter)
        if src is None:
            out.append(Planned(entry, version, None, NEW, "", note="no environment here to restore it into"))
            continue
        maps = _mappings(entry, src, user_maps or [])
        cwd = str(entry.get("cwd") or "")
        if cwd and not _exists(src, cwd) or user_maps:
            cwd = map_path(cwd, maps)
        if src.env.env_id not in running_by_env:
            running_by_env[src.env.env_id] = _running(src)
        if str(entry.get("session_id")).lower() in running_by_env[src.env.env_id]:
            state = RUNNING
        else:
            state = _local_state(entry, version, src)
        p = Planned(entry, version, src, state, cwd, maps if cwd != entry.get("cwd") else list(user_maps or []))
        if cwd and not _exists(src, cwd):
            p.note = "its folder doesn't exist here"
        out.append(p)
    return out


def _keys_for(folder: Path, machine: str, passwords: dict[str, str] | None) -> dict[bytes, bytes]:
    info = read_machine(layout.machine_dir(folder, machine))
    if key_info(info) is None and not old_key_infos(info):
        return {}
    found = machine_masters(info, (passwords or {}).get(machine))
    if not found:
        raise NeedPassword("the backups are protected with a password")
    return {k.salt: m for k, m in found.values()}


def apply(planned: list[Planned], folder: Path, *, force: bool = False, as_copy: bool = False,
          passwords: dict[str, str] | None = None) -> list[Restored]:
    """Restore what the plan allows. force: also replace sessions that are newer here."""
    results = []
    key_cache: dict[str, dict[bytes, bytes]] = {}
    stamp = layout.stamp()
    for p in planned:
        if p.src is None:
            results.append(Restored(p, False, p.note or "nowhere to restore it"))
            continue
        if p.state == RUNNING:
            results.append(Restored(p, False, "it's open right now: close it first"))
            continue
        if p.state == SAME and not as_copy:
            results.append(Restored(p, True, "already here", p.session_id))
            continue
        if p.state == NEWER_HERE and not (force or as_copy):
            results.append(Restored(p, False, "this PC has a newer copy (restore it as a copy, or force it)"))
            continue
        ad = adapter(p.tool)
        if as_copy and not ad.can_copy:
            results.append(Restored(p, False, "this CLI's sessions can't be restored as a copy"))
            continue
        machine = str(p.entry.get("machine_id"))
        try:
            if machine not in key_cache:
                key_cache[machine] = _keys_for(folder, machine, passwords)
            results.append(_restore_one(p, folder, key_cache[machine], stamp, as_copy))
        except (crypto.CryptoError, BackupError, archive.ArchiveError, RestoreError, OSError) as exc:
            log.warning("restoring %s %s failed", p.tool, p.session_id[:8], exc_info=True)
            results.append(Restored(p, False, str(exc)))
    return results


def _restore_one(p: Planned, folder: Path, keys: dict[bytes, bytes], stamp: str, as_copy: bool) -> Restored:
    ad = adapter(p.tool)
    data_dir = ad.data_dir(p.env)
    stored = layout.machine_dir(folder, str(p.entry.get("machine_id"))) / str(p.version.get("file"))
    if not stored.exists():
        raise RestoreError(f"the archive is missing from the backup folder: {stored.name}")
    work = archive.work_dir("clai-reopen-restore-")
    staging_root = data_dir / SAFETY_DIR / f"staging-{os.getpid()}-{uuid.uuid4().hex[:6]}"
    try:
        local = archive.fetch(stored, work, str(p.version.get("sha256") or ""), keys)
        manifest, staged, extras = archive.unpack(local, staging_root)
        new_id = str(uuid.uuid4()) if as_copy else None
        if new_id and p.tool == "codex":
            new_id = _uuid7()
        maps = p.mappings

        def mapper(path: str) -> str:
            return map_path(path, maps) if maps else path

        safety = data_dir / SAFETY_DIR / stamp
        notes = ad.restore(p.env, manifest, staged, extras, mapper, safety, new_id)
    finally:
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(staging_root, ignore_errors=True)
    msg = "restored" + (" as a copy" if new_id else "") + (f" ({'; '.join(notes)})" if notes else "")
    return Restored(p, True, msg, new_id or p.session_id)


def _uuid7() -> str:
    """Codex's thread ids are UUID version 7 (time-ordered)."""
    import time

    ms = int(time.time() * 1000)
    rnd = int.from_bytes(os.urandom(10), "big")
    value = (ms << 80) | (0x7 << 76) | ((rnd >> 62) & 0xFFF) << 64 | (0b10 << 62) | (rnd & ((1 << 62) - 1))
    return str(uuid.UUID(int=value))
