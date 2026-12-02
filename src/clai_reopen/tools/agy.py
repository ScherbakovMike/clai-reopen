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
from urllib.parse import unquote, urlparse

from clai_reopen.model import Env, RegistryEntry, TranscriptFile, TranscriptMeta, is_session_id
from clai_reopen.tools.base import Tool, ToolData

LIVE_LOCK_DAYS = 30
_FRACTION = re.compile(r"(\.\d{6})\d+")
_TEMP_HINTS = ("\\temp\\", "/tmp/", "\\tmp\\", "/temp/", "appdata\\local\\temp", "fr-agent-")


def parse_time_ms(value: str) -> int:
    if not value:
        return 0
    s = _FRACTION.sub(r"\1", str(value).strip()).replace("Z", "+00:00")
    try:
        t = dt.datetime.fromisoformat(s)
    except ValueError:
        return 0
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return int(t.timestamp() * 1000)


def uri_to_path(uri: str, windows: bool) -> str:
    if not uri.startswith("file:"):
        return uri
    p = unquote(urlparse(uri).path)
    if windows:
        if re.match(r"^/[A-Za-z]:", p):
            p = p[1:]
        return p.replace("/", "\\")
    return p


def looks_temporary(path: str) -> bool:
    low = path.lower()
    return any(h in low for h in _TEMP_HINTS)


def _read_rows(db: Path) -> list[dict]:
    def query(p: Path) -> list[dict]:
        con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=2)
        try:
            con.row_factory = sqlite3.Row
            cols = {r[1] for r in con.execute("pragma table_info(conversation_summaries)")}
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


class AntigravityTool(Tool):
    name = "agy"
    label = "Antigravity"
    resume_flag = ["--conversation"]

    def __init__(self):
        self._rows: dict[str, dict[str, dict]] = {}  # env_id -> conversation id -> row
        self._history: dict[str, list[dict]] = {}

    def data_dir(self, env: Env) -> Path:
        return env.home / ".gemini" / "antigravity-cli"

    def present(self, env: Env) -> bool:
        try:
            return (self.data_dir(env) / "conversation_summaries.db").is_file()
        except OSError:
            return False

    def _load(self, env: Env) -> dict[str, dict]:
        rows = {}
        for r in _read_rows(self.data_dir(env) / "conversation_summaries.db"):
            cid = r.get("conversation_id")
            if is_session_id(cid):
                rows[cid] = r
        self._rows[env.env_id] = rows
        try:
            lines = (self.data_dir(env) / "history.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
            hist = []
            for line in lines[-5000:]:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("display") and rec.get("type") != "slash_command":
                    hist.append(rec)
            self._history[env.env_id] = hist
        except OSError:
            self._history[env.env_id] = []
        return rows

    def collect(self, src, now_ms: int, registry: list[RegistryEntry] | None = None) -> ToolData:
        env = src.env
        rows = self._load(env)
        base = self.data_dir(env)
        transcripts: dict[str, TranscriptFile] = {}
        for cid, r in rows.items():
            if r.get("parent_conversation_id") or int(r.get("nesting_depth") or 0) > 0:
                continue  # sub-agent conversations are resumed through their parent
            transcripts[cid] = TranscriptFile(cid, base / "conversations" / f"{cid}.db",
                                              parse_time_ms(r.get("last_modified_time", "")), 0)
        horizon = now_ms - LIVE_LOCK_DAYS * 24 * 3600 * 1000
        locks = [base / "presence" / f"{cid}.lock" for cid, tf in transcripts.items() if tf.mtime_ms >= horizon]
        held = src.locked([p for p in locks if p.exists()]) if locks else {}
        entries = []
        for p, is_held in held.items():
            if not is_held:
                continue
            cid = p.stem
            tf = transcripts.get(cid)
            meta = self.read_meta(env, tf, 0) if tf else None
            try:
                started = int(p.stat().st_mtime * 1000)
            except OSError:
                started = now_ms
            entries.append(RegistryEntry(pid=0, session_id=cid, cwd=meta.cwd if meta else "", started_at=started,
                                         updated_at=tf.mtime_ms if tf else started, path=p, alive=True,
                                         name=(rows.get(cid) or {}).get("title", "")))
        return ToolData(entries=entries, transcripts=transcripts)

    def read_meta(self, env: Env, tf: TranscriptFile, tail_limit: int) -> TranscriptMeta:
        rows = self._rows.get(env.env_id)
        if rows is None:
            rows = self._load(env)
        r = rows.get(tf.session_id) or {}
        meta = TranscriptMeta(session_id=tf.session_id)
        try:
            uris = json.loads(r.get("workspace_uris") or "[]")
        except ValueError:
            uris = []
        windows = env.kind == "windows"
        paths = [uri_to_path(u, windows) for u in uris if isinstance(u, str)]
        # the first non-temporary workspace is the project (temp scratch dirs come first for tool runs)
        project = next((p for p in paths if not looks_temporary(p)), paths[0] if paths else "")
        meta.cwd = project
        meta.ai_title = str(r.get("title") or "")
        meta.agent_name = str(r.get("preview") or "")
        meta.has_user_message = int(r.get("step_count") or 0) > 0
        meta.entrypoint = "sdk-cli" if (paths and all(looks_temporary(p) for p in paths)) else "cli"
        last_input = parse_time_ms(r.get("last_user_input_time", ""))
        if project and last_input:
            best = None
            for h in self._history.get(env.env_id, []):
                ws = str(h.get("workspace") or "")
                ts = int(h.get("timestamp") or 0)
                if ws.lower().rstrip("\\/") == project.lower().rstrip("\\/") and ts <= last_input + 10_000:
                    if best is None or ts > best[0]:
                        best = (ts, str(h.get("display")))
            if best and last_input - best[0] < 6 * 3600 * 1000:
                meta.last_prompt = best[1]
        return meta
