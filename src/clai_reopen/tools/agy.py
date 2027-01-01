"""Google Antigravity CLI (`agy`).

- data: ~/.gemini/antigravity-cli/; conversation_summaries.db (SQLite) has one row per conversation:
  title, preview, workspace_uris (JSON list of file:// URIs), last_modified_time, nesting_depth...
- live marker: presence/<conversation-id>.lock is OS-locked while a CLI has the conversation open.
  The files are never deleted, so only a *held* lock means anything (the agent snapshots those).
- last prompt: history.jsonl ({display, timestamp, workspace}) has no conversation id; the prompt is
  matched by workspace and time.
- resume: `agy --conversation <id>`.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from clai_reopen.model import Env, RegistryEntry, TranscriptFile, TranscriptMeta, is_session_id
from clai_reopen.tools.base import Tool, ToolData
from clai_reopen.util import as_int

LIVE_LOCK_DAYS = 30
DB_NAME = "conversation_summaries.db"
_FRACTION = re.compile(r"\.(\d+)")
_UNIX_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)
# where tool runs put their scratch workspaces; matched as path prefixes / whole components only, so a
# project in ~/tmp/app or D:\Temp\app is not mistaken for one
_TEMP_PREFIXES = ("/tmp/", "/var/tmp/", "/private/tmp/", "/var/folders/", "/private/var/folders/")
_TEMP_PARTS = ("/appdata/local/temp/", ":/windows/temp/", "/fr-agent-")


def parse_time_ms(value: object) -> int:
    """SQLite datetime text written by Go ("2026-12-02 12:32:34.9618567+00:00") -> ms; 0 if unusable."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        v = int(value)
        return v * 1000 if 0 < v < 10**11 else max(v, 0)
    if not value:
        return 0
    s = str(value).strip().replace("Z", "+00:00")
    # Go trims trailing zeros (0-9 digits); Python < 3.11 accepts exactly 3 or 6
    s = _FRACTION.sub(lambda m: "." + (m.group(1) + "000000")[:6], s, count=1)
    try:
        t = dt.datetime.fromisoformat(s)
    except ValueError:
        return 0
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    d = t - _UNIX_EPOCH  # integer math: float timestamps can round .9 s down to 899 ms
    ms = (d.days * 86400 + d.seconds) * 1000 + d.microseconds // 1000
    return ms if ms > 0 else 0  # Go's zero time (0001-01-01) means "never"


def uri_to_path(uri: str, windows: bool) -> str:
    if not uri.startswith("file:"):
        return uri
    parsed = urlparse(uri)
    p = unquote(parsed.path)
    host = parsed.netloc
    if host and host.lower() != "localhost":  # file://server/share/..., file://wsl.localhost/<distro>/...
        return "\\\\" + host + p.replace("/", "\\") if windows else "//" + host + p
    if windows:
        if re.match(r"^/[A-Za-z]:", p):
            p = p[1:]
        return p.replace("/", "\\")
    return p


def looks_temporary(path: str) -> bool:
    low = path.replace("\\", "/").lower()
    if not low.endswith("/"):
        low += "/"
    return low.startswith(_TEMP_PREFIXES) or any(part in low for part in _TEMP_PARTS)


def _read_rows(db: Path) -> list[dict]:
    def query(p: Path) -> list[dict]:
        # read-only; the path is percent-encoded so '#', '?' or '%' in it can't end the URI early
        con = sqlite3.connect(f"file:{quote(p.as_posix(), safe='/:')}?mode=ro", uri=True, timeout=2)
        try:
            con.row_factory = sqlite3.Row
            cols = {r[1] for r in con.execute("pragma table_info(conversation_summaries)")}
            if "conversation_id" not in cols:
                raise sqlite3.OperationalError("no conversation_summaries table")
            want = [c for c in ("conversation_id", "title", "preview", "step_count", "last_modified_time",
                                "workspace_uris", "status", "parent_conversation_id", "nesting_depth", "killed",
                                "not_fully_idle", "last_user_input_time") if c in cols]
            return [dict(r) for r in con.execute(f"select {', '.join(want)} from conversation_summaries")]
        finally:
            con.close()

    try:
        return query(db)
    except sqlite3.Error:
        # e.g. over \\wsl.localhost, where SQLite can't take its locks: read a private copy
        tmp = Path(tempfile.mkdtemp(prefix="clai-reopen-"))
        try:
            for suffix in ("", "-wal", "-shm"):
                src = Path(str(db) + suffix)
                if src.exists():
                    shutil.copy2(src, tmp / (db.name + suffix))
            return query(tmp / db.name)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def _signature(base: Path) -> tuple:
    """Changes whenever the database (or its WAL) or the prompt history is written."""
    sig: list = [str(base)]
    for name in (DB_NAME, DB_NAME + "-wal", "history.jsonl"):
        try:
            st = (base / name).stat()
            sig.append((st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append(None)
    return tuple(sig)


class AntigravityTool(Tool):
    name = "agy"
    label = "Antigravity"
    resume_flag = ["--conversation"]
    mtime_is_activity = False  # last_modified_time comes from the database, which agy maintains itself

    def __init__(self):
        self._rows: dict[str, dict[str, dict]] = {}  # env_id -> conversation id -> row
        self._history: dict[str, list[dict]] = {}
        self._sig: dict[str, tuple] = {}  # env_id -> _signature() of what _rows/_history were read from

    def new_session_args(self, prompt: str) -> list[str]:
        return ["-i", prompt]  # --prompt-interactive: run it, then stay in the session

    def data_dir(self, env: Env) -> Path:
        return env.home / ".gemini" / "antigravity-cli"

    def present(self, env: Env) -> bool:
        try:
            return (self.data_dir(env) / DB_NAME).is_file()
        except OSError:
            return False

    def _load(self, env: Env) -> dict[str, dict]:
        base = self.data_dir(env)
        sig = _signature(base)
        cached = self._rows.get(env.env_id)
        if cached is not None and self._sig.get(env.env_id) == sig:
            return cached  # unchanged since the last read (the agent's heartbeat asks every minute)
        rows = {}
        for r in _read_rows(base / DB_NAME):
            cid = r.get("conversation_id")
            if is_session_id(cid):
                rows[cid] = r
        try:
            lines = (base / "history.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        hist = []
        for line in lines[-5000:]:
            try:
                rec = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(rec, dict) and rec.get("display") and rec.get("type") != "slash_command":
                hist.append(rec)
        self._rows[env.env_id] = rows
        self._history[env.env_id] = hist
        self._sig[env.env_id] = sig
        return rows

    def collect(self, src, now_ms: int, registry: list[RegistryEntry] | None = None) -> ToolData:
        env = src.env
        rows = self._load(env)
        base = self.data_dir(env)
        transcripts: dict[str, TranscriptFile] = {}
        for cid, r in rows.items():
            if r.get("parent_conversation_id") or as_int(r.get("nesting_depth")) > 0:
                continue  # sub-agent conversations are resumed through their parent
            transcripts[cid] = TranscriptFile(cid, base / "conversations" / f"{cid}.db",
                                              parse_time_ms(r.get("last_modified_time")), 0)
        horizon = now_ms - LIVE_LOCK_DAYS * 24 * 3600 * 1000
        locks = [base / "presence" / f"{cid}.lock" for cid, tf in transcripts.items() if tf.mtime_ms >= horizon]
        held = src.locked([p for p in locks if p.exists()]) if locks else {}
        entries = []
        for p, is_held in held.items():
            if is_held is not True:
                continue  # free or unknown: presence files stay behind, so only a held lock says anything
            cid = p.stem
            tf = transcripts.get(cid)
            meta = self.read_meta(env, tf, 0) if tf else None
            try:
                started = int(p.stat().st_mtime * 1000)
            except OSError:
                started = now_ms
            entries.append(RegistryEntry(pid=0, session_id=cid, cwd=meta.cwd if meta else "", started_at=started,
                                         updated_at=tf.mtime_ms if tf else started, path=p, alive=True,
                                         name=str((rows.get(cid) or {}).get("title") or "")))
        return ToolData(entries=entries, transcripts=transcripts)

    def read_meta(self, env: Env, tf: TranscriptFile, tail_limit: int) -> TranscriptMeta:
        rows = self._rows.get(env.env_id)
        if rows is None:
            rows = self._load(env)
        r = rows.get(tf.session_id) or {}
        meta = TranscriptMeta(session_id=tf.session_id)
        raw = r.get("workspace_uris")
        try:
            uris = json.loads(raw) if isinstance(raw, (str, bytes)) and raw else []
        except (ValueError, RecursionError):
            uris = []
        if not isinstance(uris, list):
            uris = []
        windows = env.kind == "windows"
        paths = [uri_to_path(u, windows) for u in uris if isinstance(u, str)]
        # the first non-temporary workspace is the project (temp scratch dirs come first for tool runs)
        project = next((p for p in paths if not looks_temporary(p)), paths[0] if paths else "")
        meta.cwd = project
        meta.ai_title = str(r.get("title") or "")
        meta.agent_name = str(r.get("preview") or "")
        meta.has_user_message = as_int(r.get("step_count")) > 0
        meta.entrypoint = "sdk-cli" if (paths and all(looks_temporary(p) for p in paths)) else "cli"
        last_input = parse_time_ms(r.get("last_user_input_time"))
        if project and last_input:
            best = None
            for h in self._history.get(env.env_id, []):
                ws = str(h.get("workspace") or "")
                ts = as_int(h.get("timestamp"))
                if ws.lower().rstrip("\\/") == project.lower().rstrip("\\/") and ts <= last_input + 10_000:
                    if best is None or ts > best[0]:
                        best = (ts, str(h.get("display")))
            if best and last_input - best[0] < 6 * 3600 * 1000:
                meta.last_prompt = best[1]
        return meta
