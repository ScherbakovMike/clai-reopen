"""What one session is on disk, per CLI, and how it goes back.

Only the session's own files are taken, by exact path, so a sign-in file (Claude's .credentials.json, Codex's
auth.json, Antigravity's antigravity-oauth-token) can never end up in a backup. Paths are relative to the CLI's
data folder (~/.claude, ~/.codex, ~/.gemini/antigravity-cli) with '/' separators.

  Claude Code  projects/<folder>/<id>.jsonl, projects/<folder>/<id>/ (subagents, tool results),
               file-history/<id>/, session-env/<id>/, tasks/<id>/, todos/<id>-*.json; its history.jsonl lines
  Codex        sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl; its session_index.jsonl and history.jsonl lines
               (Codex adds its own database row for a restored rollout when it is resumed)
  Antigravity  conversations/<id>.db (a consistent copy through SQLite's backup), brain/<id>/,
               annotations/<id>.pbtxt, and its rows in conversation_summaries.db; the same for its sub-agents
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from clai_reopen.model import Env, TranscriptFile, is_session_id

FILE, JSONL, SQLITE = "file", "jsonl", "sqlite"
_CWD_RE = re.compile(rb'"cwd":\s*"((?:[^"\\]|\\.)*)"')


@dataclass
class Item:
    rel: str  # relative to the CLI's data folder, '/' separators
    path: Path  # where it is now
    kind: str = FILE


@dataclass
class SessionSet:
    tool: str
    session_id: str
    items: list[Item]
    extras: dict[str, bytes] = field(default_factory=dict)  # name -> bytes, kept under extras/ in the archive


class RestoreError(Exception):
    pass


# -- reading ------------------------------------------------------------------------------------------------
def walk(base: Path, rel_base: str) -> list[Item]:
    """Every file under base (not following links), as Items; nothing if base isn't a folder."""
    out: list[Item] = []
    stack = [(base, rel_base)]
    while stack:
        d, rel = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for de in it:
                r = f"{rel}/{de.name}"
                try:
                    if de.is_symlink():
                        continue
                    if de.is_dir():
                        stack.append((Path(de.path), r))
                    elif de.is_file():
                        out.append(Item(r, Path(de.path), JSONL if de.name.endswith(".jsonl") else FILE))
                except OSError:
                    continue
    return out


def signature(items: list[Item]) -> tuple[str, int, int]:
    """(a hash of every file's name, size and time, total bytes, newest time in ms): unchanged = no new backup."""
    h = hashlib.sha256()
    total = 0
    newest = 0
    for it in sorted(items, key=lambda i: i.rel):
        paths = [it.path]
        if it.kind == SQLITE:
            paths.append(Path(str(it.path) + "-wal"))
        for p in paths:
            try:
                st = p.stat()
            except OSError:
                h.update(f"{it.rel}|-\n".encode())
                continue
            h.update(f"{it.rel}|{p.name}|{st.st_size}|{st.st_mtime_ns}\n".encode())
            total += st.st_size
            newest = max(newest, int(st.st_mtime * 1000))
    return h.hexdigest()[:32], total, newest


def jsonl_cut(path: Path) -> int:
    """How many bytes of a JSONL file end on a whole line: a CLI writing the next line at this moment leaves
    half a line at the end, which a backup leaves out."""
    size = path.stat().st_size
    if size == 0:
        return 0
    with open(path, "rb") as f:
        pos = size
        while pos > 0:
            step = min(65536, pos)
            pos -= step
            f.seek(pos)
            block = f.read(step)
            i = block.rfind(b"\n")
            if i >= 0:
                return pos + i + 1
    return 0  # one line without its end: still being written


def sqlite_snapshot(db: Path, dest: Path) -> None:
    """A consistent copy of a database another program may be writing (SQLite's backup API). Where SQLite
    can't take its locks (\\\\wsl.localhost), the files are copied first and the copy is backed up."""
    def backup(src_path: Path) -> None:
        src = sqlite3.connect(f"file:{quote(src_path.as_posix(), safe='/:')}?mode=ro", uri=True, timeout=10)
        try:
            out = sqlite3.connect(dest)
            try:
                src.backup(out)
            finally:
                out.close()
        finally:
            src.close()

    try:
        backup(db)
        return
    except sqlite3.Error:
        dest.unlink(missing_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="clai-reopen-db-"))
    try:
        for suffix in ("", "-wal", "-shm"):
            src = Path(str(db) + suffix)
            if src.exists():
                shutil.copy2(src, tmp / (db.name + suffix))
        backup(tmp / db.name)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _lines_by_id(path: Path, key: str) -> dict[str, list[bytes]]:
    out: dict[str, list[bytes]] = {}
    try:
        data = path.read_bytes()
    except OSError:
        return out
    for line in data.splitlines():
        if not line.strip() or key.encode() not in line:
            continue
        try:
            rec = json.loads(line)
        except (ValueError, RecursionError):
            continue
        sid = rec.get(key) if isinstance(rec, dict) else None
        if is_session_id(sid):
            out.setdefault(sid.lower(), []).append(line)
    return out


def _json_default(v):
    if isinstance(v, (bytes, bytearray)):
        return {"$b64": base64.b64encode(bytes(v)).decode()}
    raise TypeError(type(v).__name__)


def _from_json(v):
    if isinstance(v, dict) and set(v) == {"$b64"}:
        return base64.b64decode(v["$b64"])
    return v


# -- path mapping -------------------------------------------------------------------------------------------
def _norm(p: str) -> tuple[str, bool]:
    windows = bool(re.match(r"^[A-Za-z]:[\\/]", p)) or p.startswith("\\\\")
    s = p.replace("\\", "/").rstrip("/")
    return (s.lower() if windows else s), windows


def map_path(path: str, mappings: list[tuple[str, str]]) -> str:
    """The first mapping whose old folder holds `path` moves it under the new one, in the new folder's style
    (C:\\Users\\mike\\app with C:\\Users\\mike -> /home/mike gives /home/mike/app)."""
    if not path:
        return path
    p, _ = _norm(path)
    raw = path.replace("\\", "/").rstrip("/")
    for old, new in mappings:
        o, _w = _norm(old)
        if not o:
            continue
        if p == o or p.startswith(o + "/"):
            rest = raw[len(o):].strip("/")
            if not rest:
                return new
            sep = "\\" if (re.match(r"^[A-Za-z]:", new) or "\\" in new) else "/"
            return new.rstrip("\\/") + sep + rest.replace("/", sep)
    return path


def rewrite_cwd(data: bytes, mapper: Callable[[str], str]) -> bytes:
    """Map every "cwd": "..." value in JSONL text; everything else stays byte for byte."""
    def sub(m: re.Match) -> bytes:
        try:
            old = json.loads(b'"' + m.group(1) + b'"')
        except (ValueError, RecursionError):
            return m.group(0)
        new = mapper(old)
        if new == old:
            return m.group(0)
        return b'"cwd":' + json.dumps(new, ensure_ascii=False).encode("utf-8")

    return _CWD_RE.sub(sub, data)


def _move_aside(path: Path, data_dir: Path, safety: Path) -> None:
    """Keep what a restore replaces: <CLI folder>/.clai-reopen-restore/<time>/<same relative path>."""
    if not path.exists():
        return
    try:
        rel = path.relative_to(data_dir)
    except ValueError:
        rel = Path(path.name)
    dest = safety / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest = dest.with_name(dest.name + f".{os.getpid()}")
    shutil.move(str(path), str(dest))


def _put(staged: Path, target: Path, data_dir: Path, safety: Path) -> None:
    _move_aside(target, data_dir, safety)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(staged, target)
    except OSError:  # another drive or file system
        shutil.move(str(staged), str(target))


def _append_missing(path: Path, lines: list[bytes]) -> int:
    """Add the lines that file doesn't have yet (history files: one JSON object per line)."""
    try:
        have = set(path.read_bytes().splitlines())
    except OSError:
        have = set()
    new = [ln for ln in lines if ln and ln not in have]
    if not new:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "ab") as f:
        if path.stat().st_size and not _ends_with_newline(path):
            f.write(b"\n")
        f.write(b"\n".join(new) + b"\n")
    return len(new)


def _ends_with_newline(path: Path) -> bool:
    with open(path, "rb") as f:
        f.seek(-1, os.SEEK_END)
        return f.read(1) == b"\n"


# -- the CLIs -----------------------------------------------------------------------------------------------
class Adapter:
    tool = ""
    can_copy = False  # can restore under a new id ("restore as a copy")

    def data_dir(self, env: Env) -> Path:
        from clai_reopen import tools

        return tools.get(self.tool).data_dir(env)

    def prepare(self, env: Env) -> dict:
        """Shared data read once per environment (history files)."""
        return {}

    def collect(self, env: Env, tf: TranscriptFile, shared: dict) -> SessionSet:
        raise NotImplementedError

    def main_rel(self, sset: SessionSet) -> str:
        return sset.items[0].rel

    def find_local(self, env: Env, session_id: str) -> Path | None:
        raise NotImplementedError

    def restore(self, env: Env, manifest: dict, staged: dict[str, Path], extras: dict[str, bytes],
                mapper: Callable[[str], str], safety: Path, new_id: str | None) -> list[str]:
        raise NotImplementedError


def _claude_project_dir(projects: Path, cwd: str) -> str:
    """Claude Code's folder name for a project: every character but letters and digits becomes '-'; very long
    names are cut, with a hash added. An existing folder that starts the same is used when the name is cut."""
    enc = re.sub(r"[^A-Za-z0-9]", "-", cwd)
    if len(enc) <= 200:
        return enc
    head = enc[:200]
    try:
        for d in projects.iterdir():
            if d.is_dir() and d.name.startswith(head):
                return d.name
    except OSError:
        pass
    return f"{head}-{hashlib.sha256(cwd.encode('utf-8')).hexdigest()[:8]}"


class ClaudeAdapter(Adapter):
    tool = "claude"
    can_copy = True

    def prepare(self, env: Env) -> dict:
        return {"history": _lines_by_id(self.data_dir(env) / "history.jsonl", "sessionId")}

    def collect(self, env: Env, tf: TranscriptFile, shared: dict) -> SessionSet:
        base = self.data_dir(env)
        sid = tf.session_id
        main = tf.path.relative_to(base).as_posix()
        items = [Item(main, tf.path, JSONL)]
        items += walk(tf.path.with_suffix(""), main[:-len(".jsonl")])
        for sub in ("file-history", "session-env", "tasks"):
            items += walk(base / sub / sid, f"{sub}/{sid}")
        try:
            with os.scandir(base / "todos") as it:
                items += [Item(f"todos/{de.name}", Path(de.path)) for de in it
                          if de.name.startswith(sid) and de.name.endswith(".json") and de.is_file()]
        except OSError:
            pass
        extras = {}
        lines = (shared.get("history") or {}).get(sid.lower())
        if lines:
            extras["history.jsonl"] = b"\n".join(lines) + b"\n"
        return SessionSet(self.tool, sid, items, extras)

    def find_all(self, env: Env, session_id: str) -> list[Path]:
        out = []
        try:
            for d in (self.data_dir(env) / "projects").iterdir():
                p = d / f"{session_id}.jsonl"
                if p.is_file():
                    out.append(p)
        except OSError:
            pass
        return out

    def find_local(self, env: Env, session_id: str) -> Path | None:
        found = self.find_all(env, session_id)
        return max(found, key=lambda p: p.stat().st_mtime) if found else None

    def restore(self, env, manifest, staged, extras, mapper, safety, new_id):
        base = self.data_dir(env)
        sid = manifest["session_id"]
        new_sid = new_id or sid
        main_rel = manifest["main"]
        old_cwd = str(manifest.get("cwd") or "")
        new_cwd = mapper(old_cwd)
        old_dir = main_rel.split("/")[1]
        new_dir = old_dir if new_cwd == old_cwd else _claude_project_dir(base / "projects", new_cwd)
        notes = []
        if not new_id:  # Claude can't resume an id found in two project folders: keep only the restored one
            for p in self.find_all(env, sid):
                if p.parent.name != new_dir:
                    _move_aside(p, base, safety)
                    _move_aside(p.with_suffix(""), base, safety)
                    notes.append(f"moved an older copy out of projects/{p.parent.name}")
        for rel, path in staged.items():
            parts = rel.split("/")
            if parts[0] == "projects" and len(parts) > 2:
                parts[1] = new_dir
            new_rel = "/".join(parts)
            if new_id:
                new_rel = new_rel.replace(sid, new_sid)
            if new_id or (new_cwd != old_cwd and rel.endswith(".jsonl")):
                data = path.read_bytes()
                if new_cwd != old_cwd and rel.endswith(".jsonl"):
                    data = rewrite_cwd(data, mapper)
                if new_id:
                    data = data.replace(sid.encode(), new_sid.encode())
                path.write_bytes(data)
            _put(path, base.joinpath(*new_rel.split("/")), base, safety)
        hist = extras.get("history.jsonl")
        if hist:
            lines = []
            for line in hist.splitlines():
                try:
                    rec = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(rec, dict):
                    continue
                if new_cwd != old_cwd and isinstance(rec.get("project"), str):
                    rec["project"] = mapper(rec["project"])
                if new_id:
                    rec["sessionId"] = new_sid
                lines.append(json.dumps(rec, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                             if (new_cwd != old_cwd or new_id) else line)
            _append_missing(base / "history.jsonl", lines)
        return notes


class CodexAdapter(Adapter):
    tool = "codex"
    can_copy = True

    def prepare(self, env: Env) -> dict:
        base = self.data_dir(env)
        return {"index": _lines_by_id(base / "session_index.jsonl", "id"),
                "history": _lines_by_id(base / "history.jsonl", "session_id")}

    def collect(self, env: Env, tf: TranscriptFile, shared: dict) -> SessionSet:
        base = self.data_dir(env)
        items = [Item(tf.path.relative_to(base).as_posix(), tf.path, JSONL)]
        extras = {}
        for name, key in (("session_index.jsonl", "index"), ("history.jsonl", "history")):
            lines = (shared.get(key) or {}).get(tf.session_id.lower())
            if lines:
                extras[name] = b"\n".join(lines) + b"\n"
        return SessionSet(self.tool, tf.session_id, items, extras)

    def find_all(self, env: Env, session_id: str) -> list[Path]:
        from clai_reopen.tools.codex import _scan_files

        tail = f"-{session_id}.jsonl"
        return [Path(de.path) for de in _scan_files(self.data_dir(env) / "sessions") if de.name.endswith(tail)]

    def find_local(self, env: Env, session_id: str) -> Path | None:
        found = self.find_all(env, session_id)
        return max(found, key=lambda p: p.stat().st_mtime) if found else None

    def restore(self, env, manifest, staged, extras, mapper, safety, new_id):
        base = self.data_dir(env)
        sid = manifest["session_id"]
        new_sid = new_id or sid
        old_cwd = str(manifest.get("cwd") or "")
        notes = []
        if not new_id:
            for p in self.find_all(env, sid):
                if p.relative_to(base).as_posix() != manifest["main"]:
                    _move_aside(p, base, safety)
                    notes.append("moved an older copy of the rollout aside")
        for rel, path in staged.items():
            new_rel = rel.replace(sid, new_sid) if new_id else rel
            if new_id or (mapper(old_cwd) != old_cwd):
                data = path.read_bytes()
                if mapper(old_cwd) != old_cwd:
                    data = rewrite_cwd(data, mapper)
                if new_id:
                    data = data.replace(sid.encode(), new_sid.encode())
                path.write_bytes(data)
            _put(path, base.joinpath(*new_rel.split("/")), base, safety)
        for name in ("session_index.jsonl", "history.jsonl"):
            data = extras.get(name)
            if data:
                if new_id:
                    data = data.replace(sid.encode(), new_sid.encode())
                _append_missing(base / name, data.splitlines())
        return notes


def _uri_to_path(uri: str) -> tuple[str, bool]:
    from clai_reopen.tools.agy import uri_to_path

    windows = bool(re.match(r"^file:///[A-Za-z]:", uri))
    return uri_to_path(uri, windows), windows


def _path_to_uri(path: str) -> str:
    if re.match(r"^[A-Za-z]:[\\/]", path):
        return "file:///" + quote(path.replace("\\", "/"), safe="/:")
    return "file://" + quote(path, safe="/")


class AgyAdapter(Adapter):
    tool = "agy"
    DB = "conversation_summaries.db"

    def prepare(self, env: Env) -> dict:
        """Every conversation's summary row and parent link, read once (a private copy where SQLite can't
        lock, as when scanning)."""
        base = self.data_dir(env)
        tmp = Path(tempfile.mkdtemp(prefix="clai-reopen-agy-"))
        try:
            snap = tmp / self.DB
            try:
                sqlite_snapshot(base / self.DB, snap)
            except (sqlite3.Error, OSError):
                return {"rows": {}, "children": {}, "parents": {}, "schema": []}
            con = sqlite3.connect(snap)
            try:
                con.row_factory = sqlite3.Row
                rows = {}
                children: dict[str, list[str]] = {}
                for r in con.execute("select * from conversation_summaries"):
                    d = dict(r)
                    cid = str(d.get("conversation_id") or "").lower()
                    if not is_session_id(cid):
                        continue
                    rows[cid] = d
                    parent = str(d.get("parent_conversation_id") or "").lower()
                    if is_session_id(parent):
                        children.setdefault(parent, []).append(cid)
                parents = {}
                try:
                    for r in con.execute("select conversation_id, parent_id from conversation_parents"):
                        parents[str(r[0]).lower()] = str(r[1])
                        if is_session_id(str(r[1]).lower()):
                            kids = children.setdefault(str(r[1]).lower(), [])
                            if str(r[0]).lower() not in kids:
                                kids.append(str(r[0]).lower())
                except sqlite3.Error:
                    pass
                schema = [s for (s,) in con.execute(
                    "select sql from sqlite_master where sql is not null and "
                    "(tbl_name = 'conversation_summaries' or tbl_name = 'conversation_parents') "
                    "order by type = 'index'")]
                return {"rows": rows, "children": children, "parents": parents, "schema": schema}
            finally:
                con.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _family(self, cid: str, shared: dict) -> list[str]:
        out, todo = [], [cid.lower()]
        while todo:
            c = todo.pop()
            if c in out:
                continue
            out.append(c)
            todo += (shared.get("children") or {}).get(c, [])
        return out

    def collect(self, env: Env, tf: TranscriptFile, shared: dict) -> SessionSet:
        base = self.data_dir(env)
        items: list[Item] = []
        rows, parents = [], []
        for cid in self._family(tf.session_id, shared):
            db = tf.path if cid == tf.session_id.lower() else base / "conversations" / f"{cid}.db"
            if db.exists():
                items.append(Item(f"conversations/{db.name}", db, SQLITE))
            items += walk(base / "brain" / cid, f"brain/{cid}")
            ann = base / "annotations" / f"{cid}.pbtxt"
            if ann.is_file():
                items.append(Item(f"annotations/{cid}.pbtxt", ann))
            row = (shared.get("rows") or {}).get(cid)
            if row:
                rows.append(row)
            parent = (shared.get("parents") or {}).get(cid)
            if parent:
                parents.append({"conversation_id": cid, "parent_id": parent})
        if not items or items[0].kind != SQLITE:
            raise FileNotFoundError(f"conversations/{tf.session_id}.db")
        extras = {"summaries.json": json.dumps({"schema": shared.get("schema") or [], "rows": rows,
                                                "parents": parents}, default=_json_default,
                                               ensure_ascii=False).encode("utf-8")}
        return SessionSet(self.tool, tf.session_id, items, extras)

    def find_local(self, env: Env, session_id: str) -> Path | None:
        p = self.data_dir(env) / "conversations" / f"{session_id}.db"
        return p if p.exists() else None

    def restore(self, env, manifest, staged, extras, mapper, safety, new_id):
        if new_id:
            raise RestoreError("Antigravity sessions can't be restored as a copy")
        base = self.data_dir(env)
        if env.fs_root is not None:
            raise RestoreError("Antigravity sessions inside WSL are restored by clai-reopen running in that distro")
        info = json.loads(extras.get("summaries.json") or b"{}")
        # the summary rows first: if the database is busy, nothing else has changed yet
        self._write_rows(base / self.DB, info, mapper)
        dirs_done: set[str] = set()
        for rel, path in staged.items():
            parts = rel.split("/")
            target = base.joinpath(*parts)
            if parts[0] == "brain" and len(parts) > 2 and parts[1] not in dirs_done:
                _move_aside(base / "brain" / parts[1], base, safety)  # the whole folder is replaced
                dirs_done.add(parts[1])
            if parts[0] == "conversations":
                for suffix in ("-wal", "-shm", "-journal"):  # an old database's log would damage the new one
                    _move_aside(Path(str(target) + suffix), base, safety)
            _put(path, target, base, safety)
        return []

    def _write_rows(self, db: Path, info: dict, mapper: Callable[[str], str]) -> None:
        rows = info.get("rows") or []
        if not rows:
            return
        db.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(db, timeout=10)
        try:
            have = {r[1] for r in con.execute("pragma table_info(conversation_summaries)")}
            if not have:
                for sql in info.get("schema") or []:
                    try:
                        con.execute(sql)
                    except sqlite3.Error:
                        pass  # an index or table agy made in the meantime
                have = {r[1] for r in con.execute("pragma table_info(conversation_summaries)")}
            if "conversation_id" not in have:
                raise RestoreError("Antigravity's conversation list has an unknown layout")
            for row in rows:
                row = {k: _from_json(v) for k, v in row.items() if k in have}
                uris = row.get("workspace_uris")
                if isinstance(uris, str) and uris:
                    try:
                        lst = json.loads(uris)
                        if isinstance(lst, list):
                            mapped = []
                            for u in lst:
                                if isinstance(u, str) and u.startswith("file:"):
                                    p, _w = _uri_to_path(u)
                                    np = mapper(p)
                                    mapped.append(u if np == p else _path_to_uri(np))
                                else:
                                    mapped.append(u)
                            row["workspace_uris"] = json.dumps(mapped)
                    except (ValueError, RecursionError):
                        pass
                cols = list(row)
                con.execute(f"insert or replace into conversation_summaries ({', '.join(cols)}) "
                            f"values ({', '.join('?' * len(cols))})", [row[c] for c in cols])
            try:
                for p in info.get("parents") or []:
                    con.execute("insert or replace into conversation_parents (conversation_id, parent_id) "
                                "values (?, ?)", (p["conversation_id"], p["parent_id"]))
            except (sqlite3.Error, KeyError, TypeError):
                pass
            con.commit()
        except sqlite3.Error as exc:
            raise RestoreError(f"Antigravity's conversation list can't be updated: {exc}") from exc
        finally:
            con.close()


ADAPTERS: dict[str, Adapter] = {a.tool: a for a in (ClaudeAdapter(), CodexAdapter(), AgyAdapter())}


def adapter(tool: str) -> Adapter:
    return ADAPTERS[tool]
