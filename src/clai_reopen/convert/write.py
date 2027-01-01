"""Writing a conversation as a new session of another CLI.

Claude Code and Codex resume a session from a file shaped like their own (checked with the real CLIs:
`claude -p --resume <id>` and `codex exec resume <id>` answered from the copied turns). Antigravity can't
take one in, so it gets a Markdown file in a temp folder and an opening prompt that asks it to read it.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from clai_reopen.convert.conversation import LABELS, Conversation, ConvertError, Turn
from clai_reopen.model import Env

CLAUDE_VERSION = "2.1.340"  # the transcript format the copies were checked against
CODEX_VERSION = "0.173.0"
HANDOFF_DIR = "clai-reopen-handoff"
HANDOFF_KEEP_S = 7 * 24 * 3600


def _note(conv: Conversation) -> str:
    left_out = (f" The {conv.dropped} oldest messages were left out to keep it short." if conv.dropped else "")
    return (f"[Copied from a {conv.source_label} session by clai-reopen: the conversation up to here. Tool calls "
            f"and their results are shown as text notes, and the earlier reasoning isn't included.{left_out}]")


def turns_for_target(conv: Conversation) -> list[Turn]:
    """User / assistant turns, starting with the user and ending with the assistant (both CLIs expect it),
    the note about the copy at the end of the first prompt."""
    turns = [Turn(t.role, t.text) for t in conv.turns]
    if not turns or turns[0].role != "user":
        turns.insert(0, Turn("user", "(earlier messages)"))
    turns[0].text = turns[0].text + "\n\n" + _note(conv)
    if turns[-1].role != "assistant":
        turns.append(Turn("assistant", "(No reply to this message in the original session.)"))
    return turns


def title_for(conv: Conversation) -> str:
    title = " ".join((conv.title or conv.session_id[:8]).split())
    if len(title) > 70:
        title = title[:69] + "…"
    return f"From {conv.source_label}: {title}"


class _Clock:
    """ISO timestamps a millisecond apart, so the turns keep their order."""

    def __init__(self):
        self.ms = int(time.time() * 1000) - 10_000

    def next(self) -> str:
        self.ms += 1
        d = datetime.fromtimestamp(self.ms / 1000, timezone.utc)
        return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{d.microsecond // 1000:03d}Z"


def uuid7() -> str:
    """Codex's thread ids are UUIDv7 (time first)."""
    b = bytearray(int(time.time() * 1000).to_bytes(6, "big") + secrets.token_bytes(10))
    b[6] = (b[6] & 0x0F) | 0x70
    b[8] = (b[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(b)))


def _write_new(path: Path, lines: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        for rec in lines:
            f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
    os.replace(tmp, path)


# -- Claude Code --------------------------------------------------------------------------------------
def new_claude_session(conv: Conversation, claude_dir: Path, cwd: str) -> str:
    """A new Claude Code session holding the conversation, in the project folder of `cwd` (native path in the
    session's environment). Returns its id."""
    from clai_reopen.backup.sessions import _claude_project_dir

    if not cwd:
        raise ConvertError("the session's folder isn't known")
    sid = str(uuid.uuid4())
    projects = claude_dir / "projects"
    clock = _Clock()
    common = {"isSidechain": False, "userType": "external", "cwd": cwd, "sessionId": sid,
              "version": CLAUDE_VERSION, "gitBranch": conv.git_branch, "entrypoint": "cli"}
    lines: list[dict] = []
    parent = None
    for t in turns_for_target(conv):
        u = str(uuid.uuid4())
        rec = {**common, "type": t.role, "parentUuid": parent, "uuid": u, "timestamp": clock.next()}
        if t.role == "user":
            rec["message"] = {"role": "user", "content": t.text}
        else:
            rec["message"] = {"id": "msg_" + secrets.token_hex(12), "type": "message", "role": "assistant",
                              "model": "<synthetic>", "content": [{"type": "text", "text": t.text}],
                              "stop_reason": "end_turn", "stop_sequence": None,
                              "usage": {"input_tokens": 0, "output_tokens": 0}}
        lines.append(rec)
        parent = u
    lines.append({"type": "ai-title", "aiTitle": title_for(conv), "sessionId": sid})
    _write_new(projects / _claude_project_dir(projects, cwd) / f"{sid}.jsonl", lines)
    return sid


# -- Codex --------------------------------------------------------------------------------------------
def new_codex_session(conv: Conversation, codex_dir: Path, cwd: str) -> str:
    """A new Codex session (a rollout file, named in session_index.jsonl) holding the conversation."""
    if not cwd:
        raise ConvertError("the session's folder isn't known")
    cid = uuid7()
    clock = _Clock()
    now = datetime.now()
    started = clock.next()
    meta: dict = {"id": cid, "timestamp": started, "cwd": cwd, "originator": "codex_cli_rs",
                  "cli_version": CODEX_VERSION, "source": "cli", "model_provider": "openai"}
    if conv.git_branch:
        meta["git"] = {"branch": conv.git_branch}
    lines: list[dict] = [{"timestamp": started, "type": "session_meta", "payload": meta}]
    for t in turns_for_target(conv):
        kind = "input_text" if t.role == "user" else "output_text"
        lines.append({"timestamp": clock.next(), "type": "response_item",
                      "payload": {"type": "message", "role": t.role, "content": [{"type": kind, "text": t.text}]}})
    path = codex_dir / "sessions" / now.strftime("%Y") / now.strftime("%m") / now.strftime("%d") / \
        f"rollout-{now.strftime('%Y-%m-%dT%H-%M-%S')}-{cid}.jsonl"
    _write_new(path, lines)
    try:  # the name Codex shows in its resume list; the session works without it
        with open(codex_dir / "session_index.jsonl", "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps({"id": cid, "thread_name": title_for(conv), "updated_at": clock.next()},
                               ensure_ascii=False) + "\n")
    except OSError:
        pass
    return cid


# -- Antigravity: a file to read first ----------------------------------------------------------------
def handoff_markdown(conv: Conversation) -> str:
    out = [f"# {title_for(conv)}", "",
           f"The conversation from a {conv.source_label} session (id {conv.session_id}), copied by clai-reopen so "
           f"it can go on here. Folder: {conv.cwd or 'unknown'}." + (f" Branch: {conv.git_branch}." if conv.git_branch
                                                                     else ""),
           "Tool calls and their results are shown as text notes; the earlier reasoning isn't included."]
    if conv.dropped:
        out.append(f"The {conv.dropped} oldest messages were left out to keep it short.")
    for t in conv.turns:
        out += ["", "## User" if t.role == "user" else f"## Assistant ({conv.source_label})", "", t.text]
    return "\n".join(out) + "\n"


def handoff_location(env: Env) -> tuple[Path, str]:
    """Where the file goes: (as reached from this computer, as written inside the env). A temp folder:
    Antigravity refuses to read its own data folder."""
    if env.kind == "wsl":
        native = f"/tmp/{HANDOFF_DIR}"
        reach = env.reachable_path(native)
        if reach is None:
            raise ConvertError(f"{env.label} can't be reached from here")
        return reach, native
    d = Path(tempfile.gettempdir()) / HANDOFF_DIR
    return d, str(d)


def write_handoff(conv: Conversation, env: Env) -> str:
    """Writes the conversation for Antigravity; returns the file's path inside the env."""
    reach, native = handoff_location(env)
    reach.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - HANDOFF_KEEP_S
    for old in reach.glob("*.md"):  # earlier handoffs, read long ago
        try:
            if old.stat().st_mtime < cutoff:
                old.unlink()
        except OSError:
            pass
    name = f"{conv.source}-{conv.session_id[:8]}-{int(time.time())}.md"
    (reach / name).write_text(handoff_markdown(conv), encoding="utf-8", newline="\n")
    sep = "/" if env.kind != "windows" else "\\"
    return native.rstrip("/\\") + sep + name


_PLAIN_TITLE = re.compile(r"[^\w .,:()/+-]+")


def handoff_prompt(conv: Conversation, path: str) -> str:
    """The opening prompt (in English, for the model). It starts with where the conversation comes from:
    Antigravity titles a session with its first prompt. No ';' (Windows Terminal splits commands there), no
    quotes and nothing cmd reads (% ^ & | < >), the title included; the launcher quotes it for each shell."""
    label = LABELS.get(conv.source, conv.source)
    title = " ".join(_PLAIN_TITLE.sub(" ", conv.title or "").split())[:80].rstrip(" .")
    head = f"From {label}: {title}." if title else f"From {label}."
    return (f"{head} Read the file {path} first, it is that conversation, which we are continuing here. Tell me "
            f"in a few lines where it stopped, then wait for my next message.")
