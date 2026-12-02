"""OpenAI Codex CLI.

- sessions: <CODEX_HOME>/sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl; the first record is
  `session_meta` (cwd, originator, source, git branch). Interactive sessions have originator
  "codex-tui" (older: "codex_cli_rs"); `codex exec` runs have "codex_exec".
- live marker: thread-writer-locks/<id>.lock is OS-locked while the session runs and is deleted on a
  clean exit, so a lock file that is still there but no longer held = the session was cut off.
- resume: `codex resume <id>`.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from clai_reopen.model import Env, RegistryEntry, TranscriptFile, TranscriptMeta, is_session_id
from clai_reopen.parsing.transcript import _iter_lines_reverse
from clai_reopen.tools.base import Tool, ToolData

INTERACTIVE_ORIGINATORS = {"codex-tui", "codex_cli_rs", "codex-cli", "codex_tui"}
HEAD_LIMIT = 4 * 1024 * 1024
_THREAD_NAME_RE = re.compile(rb'"thread_name"\s*:\s*"((?:[^"\\]|\\.)*)"')


def _user_text(rec: dict) -> str | None:
    """The text of a real user message (not the injected <environment_context> etc.)."""
    if rec.get("type") != "response_item":
        return None
    p = rec.get("payload") or {}
    if p.get("type") != "message" or p.get("role") != "user":
        return None
    parts = [c.get("text", "") for c in p.get("content") or [] if isinstance(c, dict)]
    text = "\n".join(t for t in parts if t).strip()
    if not text or text.startswith("<"):
        return None
    return text


class CodexTool(Tool):
    name = "codex"
    label = "Codex"
    resume_flag = ["resume"]

    def data_dir(self, env: Env) -> Path:
        if env.kind != "wsl" and env.home == Path.home() and os.environ.get("CODEX_HOME"):
            return Path(os.environ["CODEX_HOME"])
        return env.home / ".codex"

    def list_rollouts(self, env: Env) -> dict[str, TranscriptFile]:
        out: dict[str, TranscriptFile] = {}
        root = self.data_dir(env) / "sessions"
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                if not (name.startswith("rollout-") and name.endswith(".jsonl")):
                    continue
                sid = name[:-6][-36:]  # rollout-<time>-<uuid>.jsonl
                if not is_session_id(sid):
                    continue
                p = Path(dirpath) / name
                try:
                    st = p.stat()
                except OSError:
                    continue
                tf = TranscriptFile(sid, p, int(st.st_mtime * 1000), st.st_size)
                cur = out.get(sid)
                if cur is None or tf.mtime_ms > cur.mtime_ms:
                    out[sid] = tf
        return out

    def collect(self, src, now_ms: int, registry: list[RegistryEntry] | None = None) -> ToolData:
        env = src.env
        transcripts = self.list_rollouts(env)
        lock_dir = self.data_dir(env) / "thread-writer-locks"
        locks: list[Path] = []
        try:
            locks = [p for p in lock_dir.iterdir() if p.suffix == ".lock" and is_session_id(p.stem)]
        except OSError:
            pass
        held = src.locked(locks) if locks else {}
        entries = []
        for p in locks:
            try:
                started = int(p.stat().st_mtime * 1000)
            except OSError:
                continue
            tf = transcripts.get(p.stem)
            entries.append(RegistryEntry(pid=0, session_id=p.stem, cwd="", started_at=started,
                                         updated_at=tf.mtime_ms if tf else started, path=p,
                                         alive=bool(held.get(p))))
        return ToolData(entries=entries, transcripts=transcripts)

    def read_meta(self, env: Env, tf: TranscriptFile, tail_limit: int) -> TranscriptMeta:
        meta = TranscriptMeta(session_id=tf.session_id)
        try:
            with open(tf.path, "rb") as f:
                first = f.readline(HEAD_LIMIT)
                try:
                    rec = json.loads(first)
                except ValueError:
                    rec = {}
                p = (rec.get("payload") if isinstance(rec, dict) else None) or {}
                if isinstance(p, dict):
                    meta.cwd = str(p.get("cwd") or "")
                    meta.version = str(p.get("cli_version") or "")
                    originator = str(p.get("originator") or "")
                    exec_run = originator == "codex_exec" or p.get("source") == "exec"
                    meta.entrypoint = "sdk-cli" if exec_run else "cli"
                    if originator and originator not in INTERACTIVE_ORIGINATORS and not exec_run:
                        meta.entrypoint = "cli"  # unknown newer interactive originator: keep it
                    git = p.get("git") or {}
                    meta.git_branch = str(git.get("branch") or "") if isinstance(git, dict) else ""
                # first real user prompt = title
                read = len(first)
                while read < HEAD_LIMIT:
                    line = f.readline(HEAD_LIMIT)
                    if not line:
                        break
                    read += len(line)
                    if b'"role":"user"' not in line:
                        continue
                    try:
                        text = _user_text(json.loads(line))
                    except ValueError:
                        continue
                    if text:
                        meta.ai_title = text
                        meta.has_user_message = True
                        break
                # last prompt + a thread name set with /rename, from the end
                for line in _iter_lines_reverse(f, tf.size, tail_limit):
                    if not meta.custom_title and b'"thread_name"' in line:
                        m = _THREAD_NAME_RE.search(line)
                        if m:
                            try:
                                meta.custom_title = json.loads(b'"' + m.group(1) + b'"')
                            except ValueError:
                                pass
                    if not meta.last_prompt and b'"role":"user"' in line:
                        try:
                            text = _user_text(json.loads(line))
                        except ValueError:
                            text = None
                        if text:
                            meta.last_prompt = text
                            meta.has_user_message = True
                    if meta.last_prompt and meta.custom_title:
                        break
        except OSError:
            pass
        return meta
