"""Claude Code transcripts: <claude_dir>/projects/<encoded-cwd>/<sessionId>.jsonl.

The format is internal and changes between versions, so parsing is defensive:
- the HEAD (first lines) gives the launch cwd, entrypoint and session kind;
- the TAIL gives title / last prompt / branch, because Claude re-appends those
  metadata records frequently.
Lines can be megabytes long (API request blobs), so we never json-parse a line
unless a cheap byte-prefix check says it is one we want.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from clai_reopen.model import TranscriptFile, TranscriptMeta, is_session_id

HEAD_LIMIT = 2 * 1024 * 1024
TAIL_LIMIT = 8 * 1024 * 1024
CHUNK = 256 * 1024

_TITLE_TYPES = {
    b"custom-title": ("customTitle", "custom_title"),
    b"ai-title": ("aiTitle", "ai_title"),
    b"agent-name": ("agentName", "agent_name"),
    b"last-prompt": ("lastPrompt", "last_prompt"),
}
# Claude writes compact JSON ({"type":"ai-title",...}); tolerate whitespace anyway.
_META_RE = re.compile(rb'^\{\s*"type"\s*:\s*"(custom-title|ai-title|agent-name|last-prompt)"')
_BRANCH_RE = re.compile(rb'"gitBranch"\s*:\s*"((?:[^"\\]|\\.)*)"')
_KIND_RE = re.compile(rb'"sessionKind"\s*:\s*"([^"]*)"')
_USER_RE = re.compile(rb'"type"\s*:\s*"user"')


def list_transcripts(claude_dir: Path) -> list[TranscriptFile]:
    """Top-level session transcripts only (subagent transcripts live in nested dirs)."""
    root = claude_dir / "projects"
    out: list[TranscriptFile] = []
    try:
        project_dirs = [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        return out
    for pd in project_dirs:
        try:
            with os.scandir(pd) as it:
                for de in it:
                    if not de.name.endswith(".jsonl"):
                        continue
                    sid = de.name[:-6]
                    if not is_session_id(sid):
                        continue
                    try:
                        st = de.stat()
                    except OSError:
                        continue
                    out.append(TranscriptFile(sid, Path(de.path), int(st.st_mtime * 1000), st.st_size))
        except OSError:
            continue
    return out


def _loads(line: bytes):
    try:
        return json.loads(line)
    except (ValueError, RecursionError):
        return None


def _scan_head(f, meta: TranscriptMeta) -> None:
    read = 0
    while read < HEAD_LIMIT:
        line = f.readline(HEAD_LIMIT)
        if not line:
            break
        read += len(line)
        if b'"sessionKind"' in line and not meta.session_kind:
            m = _KIND_RE.search(line)
            if m:
                meta.session_kind = m.group(1).decode("utf-8", "replace")
        if b'"cwd"' not in line:
            continue
        rec = _loads(line)
        if not isinstance(rec, dict) or not rec.get("cwd"):
            continue
        if not meta.cwd:
            meta.cwd = str(rec.get("cwd") or "")
            meta.entrypoint = str(rec.get("entrypoint") or "")
            meta.version = str(rec.get("version") or "")
            meta.git_branch = str(rec.get("gitBranch") or "")
            meta.session_kind = meta.session_kind or str(rec.get("sessionKind") or "")
        if rec.get("type") == "user":
            meta.has_user_message = True
            return


def _iter_lines_reverse(f, size: int, limit: int):
    """Yield complete lines from the end of the file backwards, reading at most `limit` bytes."""
    pos = size
    consumed = 0
    leftover = b""
    while pos > 0 and consumed < limit:
        step = min(CHUNK, pos)
        pos -= step
        consumed += step
        f.seek(pos)
        buf = f.read(step) + leftover
        lines = buf.split(b"\n")
        leftover = lines[0]  # may be partial; completed by the next (earlier) chunk
        for line in reversed(lines[1:]):
            if line:
                yield line
    if pos == 0 and leftover:
        yield leftover


def _scan_tail(f, size: int, meta: TranscriptMeta, limit: int = TAIL_LIMIT) -> None:
    found: set[str] = set()
    branch_found = False
    for line in _iter_lines_reverse(f, size, limit):
        m = _META_RE.match(line[:64])
        if m:
            key, attr = _TITLE_TYPES[m.group(1)]
            if attr not in found:
                rec = _loads(line)
                if isinstance(rec, dict) and rec.get(key):
                    setattr(meta, attr, str(rec[key]))
                    found.add(attr)
        else:
            if not branch_found and b'"gitBranch"' in line:
                bm = _BRANCH_RE.search(line)
                if bm:
                    try:
                        meta.git_branch = json.loads(b'"' + bm.group(1) + b'"')
                    except ValueError:
                        pass
                    branch_found = True
            if not meta.has_user_message and _USER_RE.search(line[:4096]):
                meta.has_user_message = True
        # custom title is optional; stop once the rest is known.
        if branch_found and {"ai_title", "last_prompt"} <= found:
            if "custom_title" in found or "agent_name" in found:
                return


def read_meta(tf: TranscriptFile, tail_limit: int = TAIL_LIMIT) -> TranscriptMeta:
    meta = TranscriptMeta(session_id=tf.session_id)
    try:
        with open(tf.path, "rb") as f:
            _scan_head(f, meta)
            _scan_tail(f, tf.size, meta, tail_limit)
    except OSError:
        pass
    return meta


def clean_text(s: str, limit: int = 120) -> str:
    s = " ".join(s.replace("\r", " ").replace("\n", " ").split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def best_title(meta: TranscriptMeta | None, registry_name: str = "", registry_name_source: str = "") -> str:
    if meta is not None:
        for v in (meta.custom_title, meta.ai_title, meta.agent_name):
            if v:
                return clean_text(v)
    if registry_name and registry_name_source != "derived":
        return clean_text(registry_name)
    if meta is not None and meta.last_prompt:
        return clean_text(meta.last_prompt)
    if registry_name:
        return clean_text(registry_name)
    return "(untitled)"
