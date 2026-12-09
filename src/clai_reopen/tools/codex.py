"""OpenAI Codex CLI.

- sessions: <CODEX_HOME>/sessions/YYYY/MM/DD/rollout-<time>-<id>.jsonl; the first record is
  `session_meta` (cwd, originator, source, git branch). Interactive sessions have originator
  "codex-tui" (older: "codex_cli_rs"); `codex exec` runs have "codex_exec" / source "exec".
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

HEAD_LIMIT = 4 * 1024 * 1024
_THREAD_NAME_RE = re.compile(rb'"thread_name"\s*:\s*"((?:[^"\\]|\\.)*)"')


def _loads(line: bytes):
    try:
        return json.loads(line)
    except (ValueError, RecursionError):
        return None


def _user_text(rec) -> str | None:
    """The text of a real user message (not the injected <environment_context> etc.)."""
    if not isinstance(rec, dict) or rec.get("type") != "response_item":
        return None
    p = rec.get("payload")
    if not isinstance(p, dict) or p.get("type") != "message" or p.get("role") != "user":
        return None
    content = p.get("content")
    parts = [c.get("text") for c in content if isinstance(c, dict)] if isinstance(content, list) else []
    text = "\n".join(t for t in parts if isinstance(t, str) and t).strip()
    if not text or text.startswith("<"):
        return None
    return text


def _scan_files(root: Path):
    """DirEntry of every file under root (DirEntry.stat() is free on Windows, also over UNC)."""
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            it = os.scandir(d)
        except OSError:
            continue
        with it:
            for de in it:
                try:
                    if de.is_dir(follow_symlinks=False):
                        stack.append(Path(de.path))
                        continue
                except OSError:
                    continue
                yield de


class CodexTool(Tool):
    name = "codex"
    label = "Codex"
    resume_flag = ["resume"]
    can_fork = True

    def fork_args(self, session_id: str) -> list[str]:
        return ["fork", session_id]

    def data_dir(self, env: Env) -> Path:
        # $CODEX_HOME belongs to the environment this process runs in (incl. the WSL distro we are
        # inside), not to distros or a Windows host seen across the WSL boundary
        if env.fs_root is None and env.home == Path.home() and os.environ.get("CODEX_HOME"):
            return Path(os.environ["CODEX_HOME"])
        return env.home / ".codex"

    def list_rollouts(self, env: Env) -> dict[str, TranscriptFile]:
        out: dict[str, TranscriptFile] = {}
        for de in _scan_files(self.data_dir(env) / "sessions"):
            name = de.name
            if not (name.startswith("rollout-") and name.endswith(".jsonl")):
                continue
            sid = name[:-6][-36:]  # rollout-<time>-<uuid>.jsonl
            if not is_session_id(sid):
                continue
            try:
                st = de.stat()
            except OSError:
                continue
            tf = TranscriptFile(sid, Path(de.path), int(st.st_mtime * 1000), st.st_size)
            cur = out.get(sid)
            if cur is None or tf.mtime_ms > cur.mtime_ms:
                out[sid] = tf
        return out

    def lock_entries(self, src, transcripts: dict[str, TranscriptFile] | None = None) -> list[RegistryEntry]:
        """One entry per thread-writer lock whose state is known: alive = held, dead = left behind."""
        lock_dir = self.data_dir(src.env) / "thread-writer-locks"
        found: dict[Path, int] = {}
        try:
            with os.scandir(lock_dir) as it:
                for de in it:
                    if not (de.name.endswith(".lock") and is_session_id(de.name[:-5])):
                        continue
                    try:
                        found[Path(de.path)] = int(de.stat().st_mtime * 1000)
                    except OSError:
                        continue
        except OSError:
            return []
        held = src.locked(list(found)) if found else {}
        entries = []
        for p, started in found.items():
            state = held.get(p)
            if state is None:
                # can't tell a running session from one that was cut off: no evidence either way
                continue
            tf = (transcripts or {}).get(p.stem)
            entries.append(RegistryEntry(pid=0, session_id=p.stem, cwd="", started_at=started,
                                         updated_at=tf.mtime_ms if tf else started, path=p, alive=bool(state)))
        return entries

    def collect(self, src, now_ms: int, registry: list[RegistryEntry] | None = None) -> ToolData:
        transcripts = self.list_rollouts(src.env)
        return ToolData(entries=self.lock_entries(src, transcripts), transcripts=transcripts)

    def live_entries(self, src, now_ms: int, registry: list[RegistryEntry] | None = None) -> list[RegistryEntry]:
        return self.lock_entries(src)  # the heartbeat needs only the locks, not a walk over every rollout

    def read_meta(self, env: Env, tf: TranscriptFile, tail_limit: int) -> TranscriptMeta:
        meta = TranscriptMeta(session_id=tf.session_id)
        try:
            with open(tf.path, "rb") as f:
                first = f.readline(HEAD_LIMIT)
                rec = _loads(first)
                p = rec.get("payload") if isinstance(rec, dict) else None
                if isinstance(p, dict):
                    meta.cwd = str(p.get("cwd") or "")
                    meta.version = str(p.get("cli_version") or "")
                    # unknown (newer) originators count as interactive unless they say they are exec runs
                    exec_run = p.get("originator") == "codex_exec" or p.get("source") == "exec"
                    meta.entrypoint = "sdk-cli" if exec_run else "cli"
                    git = p.get("git")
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
                    text = _user_text(_loads(line))
                    if text:
                        meta.ai_title = text
                        meta.has_user_message = True
                        break
                # last prompt + a thread name set with /rename, from the end
                for line in _iter_lines_reverse(f, tf.size, tail_limit):
                    if not meta.custom_title and b'"thread_name"' in line:
                        m = _THREAD_NAME_RE.search(line)
                        if m:
                            name = _loads(b'"' + m.group(1) + b'"')
                            if isinstance(name, str):
                                meta.custom_title = name
                    if not meta.last_prompt and b'"role":"user"' in line:
                        text = _user_text(_loads(line))
                        if text:
                            meta.last_prompt = text
                            meta.has_user_message = True
                    if meta.last_prompt and meta.custom_title:
                        break
        except OSError:
            pass
        return meta
