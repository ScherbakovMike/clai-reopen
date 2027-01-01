"""Back up every session on this PC (and in running WSL distros) into the chosen folder, and read the
backups there (this PC's and other PCs').

A run is incremental: a session whose files haven't changed since its last archive (same names, sizes and
times) is skipped, so a daily backup writes only what was used that day. Older archives of a session are
kept up to `keep_older`; a session deleted from the PC (Claude Code deletes old ones) keeps its archives.
"""

from __future__ import annotations

import contextlib
import json
import logging
import shutil
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from clai_reopen import __version__, config
from clai_reopen.backup import archive, crypto, keys, layout
from clai_reopen.backup.sessions import adapter, signature
from clai_reopen.model import Env, TranscriptFile, now_ms

log = logging.getLogger(__name__)

TOOLS = ("claude", "codex", "agy")
INDEX_SAVE_EVERY_S = 30


class BackupError(Exception):
    pass


class NeedPassword(BackupError):
    """Encrypted backups, and no remembered key: ask for the password."""


@dataclass
class Settings:
    folder: Path | None
    auto: bool = False
    every_hours: int = 24
    tools: tuple[str, ...] = TOOLS
    wsl: bool = True
    keep_older: int = 3
    encrypt: bool = False
    remember: bool = True
    scripted: bool = False  # also sessions started by scripts (claude -p, codex exec)

    @staticmethod
    def of(cfg: dict) -> Settings:
        raw = cfg.get("backup")
        b: dict = raw if isinstance(raw, dict) else {}
        folder = str(b.get("folder") or "").strip()
        tools = tuple(t for t in (b.get("tools") or TOOLS) if t in TOOLS)
        return Settings(folder=Path(folder).expanduser() if folder else None, auto=bool(b.get("auto")),
                        every_hours=max(1, int(b.get("every_hours") or 24)), tools=tools or TOOLS,
                        wsl=bool(b.get("wsl", True)), keep_older=max(0, int(b.get("keep_older", 3))),
                        encrypt=bool(b.get("encrypt")), remember=bool(b.get("remember", True)),
                        scripted=bool(b.get("scripted")))


@dataclass
class Result:
    sessions: int = 0  # sessions found
    backed_up: int = 0  # new archives written
    unchanged: int = 0
    skipped: int = 0  # not interactive / empty
    failed: list[str] = field(default_factory=list)
    bytes_written: int = 0
    bytes_source: int = 0  # what the changed sessions hold on disk (the estimate, with dry_run)
    started_ms: int = 0
    finished_ms: int = 0
    machine_id: str = ""
    dry_run: bool = False

    def to_json(self) -> dict:
        return {"sessions": self.sessions, "backed_up": self.backed_up, "unchanged": self.unchanged,
                "skipped": self.skipped, "failed": self.failed[:20], "failed_count": len(self.failed),
                "bytes_written": self.bytes_written, "bytes_source": self.bytes_source,
                "started_ms": self.started_ms, "finished_ms": self.finished_ms}


# -- this PC's identity in the folder -----------------------------------------------------------------------
def machine_id(store=None) -> str:
    from clai_reopen.detect.store import Store

    store = store or Store()
    got: dict = {}

    def fn(data):
        b = data.setdefault("backup", {})
        if not b.get("machine_id"):
            b["machine_id"] = layout.new_machine_id()
        got["id"] = b["machine_id"]

    store.update(fn)
    return got["id"]


def read_machine(mdir: Path) -> dict:
    return layout.read_json(mdir / layout.MACHINE_FILE) or {}


def key_info(machine: dict) -> crypto.KeyInfo | None:
    return crypto.KeyInfo.from_json(machine.get("key"))


def master_key(info: crypto.KeyInfo, password: str | None) -> bytes:
    """The key for a machine's encrypted backups: remembered here, or from the password."""
    if password:
        return crypto.unlock(info, password)
    master = keys.load(info.key_id)
    if master is not None and crypto.matches(info, master):
        return master
    raise NeedPassword("the backups are protected with a password")


OLD_KEYS = "old_keys"  # machine.json: earlier keys (salt and check only) whose archives aren't rewritten yet


def old_key_infos(machine: dict) -> list[crypto.KeyInfo]:
    out = []
    for raw in machine.get(OLD_KEYS) or []:
        try:
            out.append(crypto.KeyInfo.from_json(raw))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def machine_masters(machine: dict, password: str | None = None) -> dict[str, tuple[crypto.KeyInfo, bytes]]:
    """key id -> (key, master) for a machine's backups that this PC can open: remembered here, or opened by
    the password. Besides the current key, the earlier ones whose archives aren't rewritten yet."""
    out: dict[str, tuple[crypto.KeyInfo, bytes]] = {}
    current = key_info(machine)
    for info in ([current] if current else []) + old_key_infos(machine):
        master = keys.load(info.key_id)
        if master is not None and crypto.matches(info, master):
            out[info.key_id] = (info, master)
        elif password:
            try:
                out[info.key_id] = (info, crypto.unlock(info, password))
            except crypto.CryptoError:
                continue
    return out


def _retire_key(machine: dict, info: crypto.KeyInfo, master: bytes) -> None:
    """The password changes or goes: its key becomes an old one. The next backup rewrites what it protected
    (with the new password, or none), which needs this key, so it is kept here until then."""
    keys.remember(info.key_id, master)
    olds = machine.setdefault(OLD_KEYS, [])
    if info.to_json() not in olds:
        olds.append(info.to_json())
    machine.pop("key", None)


# -- index --------------------------------------------------------------------------------------------------
def read_index(mdir: Path, master: bytes | list[bytes] | None) -> dict | None:
    """A machine's index; None when it is encrypted and none of the keys opens it."""
    enc = mdir / (layout.INDEX_FILE + layout.ENC_SUFFIX)
    if enc.exists():
        masters = [master] if isinstance(master, bytes) else list(master or [])
        data = None
        for m in masters:
            try:
                data = json.loads(crypto.decrypt_bytes(enc.read_bytes(), m))
                break
            except (OSError, ValueError, crypto.CryptoError):
                continue
        if data is None:
            return None
    else:
        data = layout.read_json(mdir / layout.INDEX_FILE)
    if not isinstance(data, dict) or not isinstance(data.get("sessions"), dict):
        return {"format": layout.FORMAT, "sessions": {}, "skipped": {}}
    data.setdefault("skipped", {})
    return data


def write_index(mdir: Path, index: dict, key: tuple[crypto.KeyInfo, bytes] | None) -> None:
    index["updated_ms"] = now_ms()
    raw = json.dumps(index, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    plain, enc = mdir / layout.INDEX_FILE, mdir / (layout.INDEX_FILE + layout.ENC_SUFFIX)
    if key is None:
        layout.write_atomic(plain, raw)
        enc.unlink(missing_ok=True)
    else:
        layout.write_atomic(enc, crypto.encrypt_bytes(raw, key[1], key[0]))
        plain.unlink(missing_ok=True)


def entry_key(env_id: str, tool: str, session_id: str) -> str:
    return f"{env_id}|{tool}|{session_id}"


# -- the run ------------------------------------------------------------------------------------------------
@contextlib.contextmanager
def _run_lock():
    """One backup at a time on this PC (the window, the watcher and the command line share it)."""
    from clai_reopen import paths

    p = paths.state_dir() / "backup.lock"
    p.parent.mkdir(parents=True, exist_ok=True)
    f = open(p, "a+b")
    try:
        try:
            if sys.platform == "win32":
                import msvcrt

                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise BackupError("a backup is already running") from exc
        yield
    finally:
        f.close()


def check_folder(folder: Path | None) -> Path:
    if folder is None:
        raise BackupError("no backup folder is chosen (clai-reopen backup setup --folder PATH, or Settings > Backup)")
    if not folder.is_dir():
        raise BackupError(f"the backup folder can't be reached: {folder}")
    return folder


def _sessions(src, tool_name: str, now: int) -> dict[str, TranscriptFile]:
    from clai_reopen import tools

    tool = tools.get(tool_name)
    if not tool.present(src.env):
        return {}
    return tool.collect(src, now).transcripts


def local_sources(cfg: dict, *, include_wsl: bool | None = None, boot_stopped: bool = False,
                  env_filter: str | None = None) -> list:
    """This PC's environments to back up or restore into. include_wsl None: as the backup settings say."""
    from clai_reopen import paths
    from clai_reopen.detect.store import Store
    from clai_reopen.sources import discover

    wsl = Settings.of(cfg).wsl if include_wsl is None else include_wsl
    # inside WSL only the distro itself: the Windows host (and its distros) is clai-reopen on Windows' to back
    # up, else the same sessions would be in the folder twice, under two computers
    return discover(cfg, Store(), include_wsl=wsl and not paths.is_wsl(), boot_stopped=boot_stopped,
                    env_filter=env_filter)


def run_backup(cfg: dict | None = None, password: str | None = None, *, folder: Path | None = None,
               tools: tuple[str, ...] | None = None, env_filter: str | None = None, boot_stopped: bool = False,
               dry_run: bool = False, progress: Callable[[int, int, str], None] | None = None,
               on_bytes: Callable[[str, int, int], None] | None = None,
               sources=None, should_stop: Callable[[], bool] | None = None,
               only: set[str] | None = None) -> Result:
    """Back up what changed. progress(done, total, title) is called from this thread. `only`: entry keys
    (entry_key()) of the sessions the user picked: just those, a scripted one too; it isn't recorded as the
    last backup (that stays the last full one, which automatic backups go by)."""
    cfg = cfg if cfg is not None else config.load()
    s = Settings.of(cfg)
    folder = check_folder(folder or s.folder)
    # picked sessions are backed up whatever the settings leave out (a CLI, WSL)
    want = tuple(t for t in (tools or (TOOLS if only is not None else s.tools)) if t in TOOLS)
    res = Result(started_ms=now_ms(), dry_run=dry_run)
    with _run_lock():
        mid = machine_id()
        res.machine_id = mid
        mdir = layout.machine_dir(folder, mid)
        machine = read_machine(mdir)
        key: tuple[crypto.KeyInfo, bytes] | None = None
        if not s.encrypt and not dry_run and key_info(machine) is not None:
            # the password was turned off (`backup setup --no-encrypt`): what it protected is rewritten below
            # without it, which needs its key once
            info = key_info(machine)
            assert info is not None
            _retire_key(machine, info, master_key(info, password))
        if s.encrypt and not dry_run:
            info = key_info(machine)
            if info is None:  # first protected backup here: a new key from the password
                if not password:
                    raise NeedPassword("choose a password for the backups")
                info, master = crypto.new_key(password)
            else:
                master = master_key(info, password)
            key = (info, master)
            if s.remember:
                try:
                    keys.remember(info.key_id, master)
                except Exception:
                    log.warning("remembering the backup key failed", exc_info=True)
        masters = machine_masters(machine)
        if key:
            masters[key[0].key_id] = key
        index = read_index(mdir, [m for _i, m in masters.values()]) if mdir.exists() else None
        enc_index = mdir / (layout.INDEX_FILE + layout.ENC_SUFFIX)
        if index is None and enc_index.exists() and not dry_run:
            # no key here opens it (an earlier password that was forgotten): keep it aside, never overwrite it
            enc_index.rename(enc_index.with_name(f"index-unreadable-{layout.stamp()}.json.enc"))
            log.warning("the backup index of %s can't be opened with the keys here; it was kept aside", mid)
        index = index or {"format": layout.FORMAT, "sessions": {}, "skipped": {}}
        key_id = key[0].key_id if key else ""
        if not dry_run:
            layout.ensure_root(folder)
            mdir.mkdir(parents=True, exist_ok=True)
            machine.update(layout.machine_info(mid))
            if key:
                machine["key"] = key[0].to_json()
            else:
                machine.pop("key", None)
            machine["encrypted"] = key is not None
            layout.write_atomic(mdir / layout.MACHINE_FILE, json.dumps(machine, indent=1).encode("utf-8"))

        # what there is, newest first
        now = now_ms()
        todo: list[tuple[int, Any, str, TranscriptFile]] = []
        for src in (sources if sources is not None else local_sources(
                cfg, include_wsl=True if only is not None else None, boot_stopped=boot_stopped,
                env_filter=env_filter)):
            allowed = getattr(src, "tools", None)
            for t in want:
                if allowed is not None and t not in allowed:
                    continue
                try:
                    for tf in _sessions(src, t, now).values():
                        if only is None or entry_key(src.env.env_id, t, tf.session_id) in only:
                            todo.append((tf.mtime_ms, src, t, tf))
                except Exception as exc:
                    log.exception("listing %s sessions in %s failed", t, src.env.env_id)
                    res.failed.append(f"{src.env.label} {t}: {exc}")
        todo.sort(key=lambda x: -x[0])
        res.sessions = len(todo)
        shared: dict[tuple[str, str], dict] = {}
        last_save = time.monotonic()
        for n, (_mtime, src, t, tf) in enumerate(todo):
            if should_stop is not None and should_stop():
                break
            env: Env = src.env
            ad = adapter(t)
            k = entry_key(env.env_id, t, tf.session_id)
            try:
                if (env.env_id, t) not in shared:
                    shared[(env.env_id, t)] = ad.prepare(env)
                sset = ad.collect(env, tf, shared[(env.env_id, t)])
                sig, total, newest = signature(sset.items)
                entry = index["sessions"].get(k)
                if entry and entry.get("sig") == sig and entry.get("key_id", "") == key_id:
                    res.unchanged += 1
                    continue
                if only is None and index["skipped"].get(k) == sig:
                    res.skipped += 1
                    continue
                meta = _meta(src, t, tf)
                if meta is None or not meta.has_user_message or not (meta.interactive or s.scripted or
                                                                     only is not None):
                    res.skipped += 1
                    if not dry_run:
                        index["skipped"][k] = sig
                    continue
                res.bytes_source += total
                title = _title(meta, tf)
                if progress:
                    progress(n, len(todo), title)
                if dry_run:
                    res.backed_up += 1
                    continue
                version = _write_one(folder, mdir, env, t, tf, sset, meta, title, key, newest, total, on_bytes)
                version["key_id"] = key_id
                entry = entry or {}
                # versions made with another password (or none) go once a version with this one is written: the
                # folder then never needs two passwords
                older = [v for v in entry.get("versions") or [] if v.get("key_id", "") == key_id]
                stale = [v for v in entry.get("versions") or [] if v.get("key_id", "") != key_id]
                versions = [version, *older]
                for old in versions[1 + s.keep_older:] + stale:
                    (mdir / old["file"]).unlink(missing_ok=True)
                entry.update({"tool": t, "env_id": env.env_id, "env_label": env.label, "env_kind": env.kind,
                              "native_home": env.native_home, "session_id": tf.session_id, "title": title,
                              "cwd": meta.cwd, "git_branch": "" if meta.git_branch == "HEAD" else meta.git_branch,
                              # for search in the Backups view (the archive holds the whole conversation anyway)
                              "last_prompt": _prompt(meta),
                              "last_active_ms": max(tf.mtime_ms, newest if t != "agy" else 0),
                              # the session's own time as a scan sees it: newer here = changed since this backup
                              "source_ms": tf.mtime_ms,
                              "sig": sig, "key_id": key_id, "versions": versions[:1 + s.keep_older]})
                index["sessions"][k] = entry
                index["skipped"].pop(k, None)
                res.backed_up += 1
                res.bytes_written += version["size"]
            except Exception as exc:
                log.warning("backing up %s %s failed", t, tf.session_id[:8], exc_info=True)
                res.failed.append(f"{t} {tf.session_id[:8]}: {exc}")
            if not dry_run and time.monotonic() - last_save > INDEX_SAVE_EVERY_S:
                write_index(mdir, index, key)  # an interrupted run keeps what it did
                last_save = time.monotonic()
        replaced: list[Path] = []
        if not dry_run and only is None and not (should_stop is not None and should_stop()):
            replaced = _rekey(mdir, index, key, masters, res)
        if progress:
            progress(len(todo), len(todo), "")
        res.finished_ms = now_ms()
        if not dry_run:
            index["machine"] = layout.machine_info(mid)
            write_index(mdir, index, key)
            for old in replaced:  # only now that the index names their rewritten copies
                old.unlink(missing_ok=True)
            if machine.get(OLD_KEYS) and not any(v.get("key_id", "") != key_id for e in index["sessions"].values()
                                                 for v in e.get("versions") or []):
                for info in old_key_infos(machine):  # everything is under the current key now
                    if info.key_id != key_id:
                        keys.forget(info.key_id)
                machine.pop(OLD_KEYS, None)
            machine["last_backup_ms"] = res.finished_ms
            machine["sessions"] = len(index["sessions"])
            layout.write_atomic(mdir / layout.MACHINE_FILE, json.dumps(machine, indent=1).encode("utf-8"))
            if only is None:
                record_result(res)
    return res


def _rekey(mdir: Path, index: dict, key: tuple[crypto.KeyInfo, bytes] | None,
           masters: dict[str, tuple[crypto.KeyInfo, bytes]], res: Result) -> list[Path]:
    """Archives made under an earlier password (or none, or one since turned off) are rewritten under the
    current one, so the folder never needs two passwords. This matters most for sessions no longer on this PC:
    their archive is the only copy, and the main loop never writes them again. Returns the old files, to delete
    once the index names the new ones. An archive whose key isn't known here is left as it is."""
    key_id = key[0].key_id if key else ""
    by_salt = {info.salt: m for info, m in masters.values()}
    replaced: list[Path] = []
    for entry in index["sessions"].values():
        versions = entry.get("versions") or []
        for v in versions:
            vk = str(v.get("key_id", ""))
            src = mdir / str(v.get("file", ""))
            if vk == key_id or not src.is_file() or (vk and vk not in masters):
                continue
            work = archive.work_dir()
            try:
                plain = archive.fetch(src, work, str(v.get("sha256") or ""), by_salt)
                stem = src.name.split(".")[0]
                dest = src.with_name(f"{stem}-{key_id[:8] or 'plain'}.zip" + (layout.ENC_SUFFIX if key else ""))
                i = 2
                while dest.exists():
                    dest = src.with_name(f"{stem}-{key_id[:8] or 'plain'}-{i}.zip" + (layout.ENC_SUFFIX if key else ""))
                    i += 1
                size, sha = archive.store(plain, dest, key)
            except Exception as exc:
                log.warning("rewriting %s under the new password failed", src.name, exc_info=True)
                res.failed.append(f"{entry.get('tool', '')} {str(entry.get('session_id', ''))[:8]}: {exc}")
                continue
            finally:
                shutil.rmtree(work, ignore_errors=True)
            replaced.append(src)
            v.update({"file": str(Path(str(v["file"])).parent.as_posix()) + "/" + dest.name, "size": size,
                      "sha256": sha, "key_id": key_id})
        if versions and all(v.get("key_id", "") == key_id for v in versions):
            entry["key_id"] = key_id
    return replaced


def _meta(src, tool_name: str, tf: TranscriptFile):
    from clai_reopen import tools
    from clai_reopen.parsing import transcript as tmod

    try:
        return tools.get(tool_name).read_meta(src.env, tf, tmod.TAIL_LIMIT)
    except Exception:
        log.debug("reading %s %s failed", tool_name, tf.session_id[:8], exc_info=True)
        return None


def _prompt(meta) -> str:
    from clai_reopen.parsing import transcript as tmod

    return tmod.clean_text(meta.last_prompt or "")[:300]


def _title(meta, tf: TranscriptFile) -> str:
    from clai_reopen.parsing import transcript as tmod

    title = tmod.best_title(meta, "", "")
    if title == "(untitled)" and meta.last_prompt:
        title = tmod.clean_text(meta.last_prompt)
    return title


def _write_one(folder: Path, mdir: Path, env: Env, tool: str, tf: TranscriptFile, sset, meta, title: str,
               key, newest: int, total: int = 0, on_bytes: Callable[[str, int, int], None] | None = None) -> dict:
    """One session's archive, built locally and stored in the folder. on_bytes(phase, done, of): "read" while
    the session's files are read (of: their total size), then "save" while the archive is written there."""
    manifest = {"tool": tool, "session_id": tf.session_id, "title": title, "cwd": meta.cwd,
                "git_branch": meta.git_branch, "cli_version": meta.version, "env_id": env.env_id,
                "env_label": env.label, "env_kind": env.kind, "native_home": env.native_home,
                "machine": layout.machine_info(mdir.name), "app": f"clai-reopen {__version__}",
                "created_ms": now_ms(), "last_active_ms": tf.mtime_ms or newest}
    work = archive.work_dir()

    def counter(phase: str, of: int):
        report = on_bytes
        if report is None:
            return None
        done = [0]

        def add(n: int):
            done[0] += n
            report(phase, done[0], max(of, done[0]))
        return add

    try:
        built, manifest = archive.build(sset, manifest, work, counter("read", total))
        rel_dir = layout.session_dir(env.env_id, tool, tf.session_id)
        name = layout.stamp() + ".zip" + (layout.ENC_SUFFIX if key else "")
        dest = mdir / rel_dir / name
        i = 2
        while dest.exists():
            dest = mdir / rel_dir / name.replace(".zip", f"-{i}.zip")
            i += 1
        size, sha = archive.store(built, dest, key, counter("save", built.stat().st_size))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    main = next((f for f in manifest["files"] if f["path"] == manifest["main"]), {})
    return {"file": f"{rel_dir}/{dest.name}", "at_ms": now_ms(), "size": size, "sha256": sha,
            "source_bytes": sum(f["size"] for f in manifest["files"]),
            "main": {"path": main.get("path", ""), "size": main.get("size", 0), "sha256": main.get("sha256", ""),
                     "mtime_ms": main.get("mtime_ms", 0)}}


def set_password(folder: Path, password: str, remember: bool, current: str | None = None) -> str:
    """Protect this PC's backups with a new password from now on. The next backup rewrites every archive under
    it, those of sessions no longer on this PC too. Changing a password needs the current one (`current`, or
    remembered here): NeedPassword / WrongPassword otherwise. Returns the new key id."""
    check_folder(folder)
    with _run_lock():
        mid = machine_id()
        mdir = layout.machine_dir(folder, mid)
        layout.ensure_root(folder)
        mdir.mkdir(parents=True, exist_ok=True)
        machine = read_machine(mdir)
        old = key_info(machine)
        if old is not None:
            _retire_key(machine, old, master_key(old, current))
        info, master = crypto.new_key(password)
        machine.update(layout.machine_info(mid))
        machine["key"] = info.to_json()
        machine["encrypted"] = True
        layout.write_atomic(mdir / layout.MACHINE_FILE, json.dumps(machine, indent=1).encode("utf-8"))
        if remember:
            keys.remember(info.key_id, master)
        return info.key_id


def remove_password(folder: Path, current: str | None = None) -> None:
    """Stop protecting this PC's backups: the next backup rewrites them without a password. Needs the current
    password (or its remembered key): NeedPassword / WrongPassword otherwise."""
    check_folder(folder)
    with _run_lock():
        mdir = layout.machine_dir(folder, machine_id())
        machine = read_machine(mdir)
        info = key_info(machine)
        if info is None:
            return
        _retire_key(machine, info, master_key(info, current))
        machine["encrypted"] = False
        layout.write_atomic(mdir / layout.MACHINE_FILE, json.dumps(machine, indent=1).encode("utf-8"))


def remembered(folder: Path | None) -> bool:
    """Whether this PC's protected backups can run without asking (the key is remembered here)."""
    if folder is None:
        return False
    info = key_info(read_machine(layout.machine_dir(folder, machine_id())))
    if info is None:
        return False
    master = keys.load(info.key_id)
    return master is not None and crypto.matches(info, master)


def record_result(res: Result) -> None:
    from clai_reopen.detect.store import Store

    def fn(data):
        data.setdefault("backup", {})["last"] = res.to_json()

    try:
        Store().update(fn)
    except OSError:
        log.warning("saving the backup result failed", exc_info=True)


def last_result() -> dict:
    from clai_reopen.detect.store import Store

    b = Store().load().get("backup") or {}
    last = b.get("last")
    return last if isinstance(last, dict) else {}


# -- reading the folder -------------------------------------------------------------------------------------
@dataclass
class MachineBackups:
    machine_id: str
    info: dict
    this_pc: bool
    locked: bool  # encrypted and no key for it here
    entries: list[dict]

    @property
    def name(self) -> str:
        return str(self.info.get("name") or self.machine_id)


def list_backups(folder: Path, passwords: dict[str, str] | None = None, store=None) -> list[MachineBackups]:
    """Every machine's backups in the folder. passwords: machine id -> password for locked ones."""
    out = []
    mine = machine_id(store) if store is not False else ""
    for mdir in layout.list_machine_dirs(folder):
        info = read_machine(mdir)
        locked = False
        masters = machine_masters(info, (passwords or {}).get(mdir.name)) \
            if (mdir / (layout.INDEX_FILE + layout.ENC_SUFFIX)).exists() else {}
        index = read_index(mdir, [m for _i, m in masters.values()])
        if index is None:
            locked = True
            index = {"sessions": {}}
        entries = []
        for k, e in (index.get("sessions") or {}).items():
            if isinstance(e, dict) and e.get("versions"):
                entries.append({**e, "key": k, "machine_id": mdir.name})
        entries.sort(key=lambda e: -int(e.get("last_active_ms") or 0))
        out.append(MachineBackups(mdir.name, info, mdir.name == mine, locked, entries))
    out.sort(key=lambda m: (not m.this_pc, m.name.lower()))
    return out
