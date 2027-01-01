"""A session's conversation as alternating user / assistant text turns, read from any of the three CLIs.

Only what the user and the model said is kept as turns. A tool call becomes a one-line note in the assistant's
turn ("[Bash] npm test"), with the start of its result; reasoning, injected context (environment details,
system reminders, AGENTS.md) and sub-agent chatter are left out.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from clai_reopen.model import Candidate

TOOL_INPUT_MAX = 300  # characters of a tool call's input kept in its note
TOOL_OUTPUT_MAX = 1500  # characters of a tool's result kept
TOTAL_MAX = 600_000  # characters of the whole conversation; older turns are left out past it

LABELS = {"claude": "Claude Code", "codex": "Codex", "agy": "Antigravity"}


class ConvertError(Exception):
    pass


@dataclass
class Turn:
    role: str  # "user" | "assistant"
    text: str


@dataclass
class Conversation:
    source: str  # claude | codex | agy
    session_id: str
    title: str = ""
    cwd: str = ""
    git_branch: str = ""
    turns: list[Turn] = field(default_factory=list)
    dropped: int = 0  # older turns left out to keep it within TOTAL_MAX

    @property
    def source_label(self) -> str:
        return LABELS.get(self.source, self.source)


def read_conversation(c: Candidate) -> Conversation:
    """The conversation of a listed session (its files reached from this computer)."""
    if c.transcript is None:
        raise ConvertError("this session's files weren't found")
    conv = Conversation(source=c.tool, session_id=c.session_id, title=c.title, cwd=c.cwd, git_branch=c.git_branch)
    b = _Builder()
    if c.tool == "claude":
        _read_claude(c.transcript, b)
    elif c.tool == "codex":
        _read_codex(c.transcript, b)
    elif c.tool == "agy":
        _read_agy(c.transcript.parent.parent, c.session_id, b)
    else:
        raise ConvertError(f"unknown CLI {c.tool!r}")
    conv.turns = b.turns()
    if not any(t.role == "user" for t in conv.turns):
        raise ConvertError("this session has no messages to copy")
    conv.dropped = _fit(conv.turns)
    return conv


# -- building turns -----------------------------------------------------------------------------------
class _Builder:
    def __init__(self):
        self._turns: list[Turn] = []

    def user(self, text: str):
        text = text.strip()
        if text:
            self._add("user", text)

    def assistant(self, text: str):
        text = text.strip()
        if text:
            self._add("assistant", text)

    def tool_call(self, name: str, args) -> None:
        self._add("assistant", f"[{name}] {_short_input(args)}".rstrip())

    def tool_result(self, output) -> None:
        text = _text_of(output).strip()
        if not text:
            return
        if len(text) > TOOL_OUTPUT_MAX:
            text = text[:TOOL_OUTPUT_MAX] + f"\n… ({len(text) - TOOL_OUTPUT_MAX} more characters)"
        self._add("assistant", "\n".join("> " + line for line in text.splitlines()))

    def _add(self, role: str, text: str):
        if self._turns and self._turns[-1].role == role:
            self._turns[-1].text += "\n\n" + text
        else:
            self._turns.append(Turn(role, text))

    def turns(self) -> list[Turn]:
        return self._turns


def _short_input(args) -> str:
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            pass
    if isinstance(args, dict):
        for k in ("command", "cmd", "file_path", "path", "pattern", "url", "query", "description", "prompt"):
            v = args.get(k)
            if isinstance(v, list):
                v = " ".join(str(x) for x in v)
            if isinstance(v, str) and v.strip():
                s = v.strip()
                break
        else:
            s = json.dumps(args, ensure_ascii=False)
    else:
        s = str(args or "")
    s = " ".join(s.split())
    return s if len(s) <= TOOL_INPUT_MAX else s[:TOOL_INPUT_MAX] + "…"


def _text_of(v) -> str:
    """Text inside a tool result: a string, a list of {type: text} blocks, or {output: ...}."""
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        if isinstance(v.get("text"), str):
            return v["text"]
        if "output" in v:
            return _text_of(v["output"])
        if "content" in v:
            return _text_of(v["content"])
        return ""
    if isinstance(v, list):
        parts = []
        for x in v:
            if isinstance(x, dict) and x.get("type") in ("image", "input_image"):
                parts.append("[image]")
            else:
                parts.append(_text_of(x))
        return "\n".join(p for p in parts if p)
    return ""


def _fit(turns: list[Turn]) -> int:
    """Leave out the oldest turns, in user + assistant pairs, until the rest fits TOTAL_MAX."""
    total = sum(len(t.text) for t in turns)
    dropped = 0
    while total > TOTAL_MAX and len(turns) > 2:
        for _ in range(2 if len(turns) > 3 and turns[1].role == "assistant" else 1):
            total -= len(turns.pop(0).text)
            dropped += 1
    while turns and turns[0].role != "user":
        turns.pop(0)
        dropped += 1
    return dropped


def _lines(path: Path):
    try:
        with open(path, "rb") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if isinstance(rec, dict):
                    yield rec
    except OSError as exc:
        raise ConvertError(f"couldn't read {path.name}: {exc}") from exc


# -- Claude Code --------------------------------------------------------------------------------------
_CLAUDE_SKIP = ("<command-", "<local-command", "<system-reminder>", "<bash-", "Caveat: The messages below")


def _read_claude(path: Path, b: _Builder) -> None:
    for rec in _lines(path):
        kind = rec.get("type")
        if kind not in ("user", "assistant") or rec.get("isSidechain") or rec.get("isMeta"):
            continue
        msg = rec.get("message")
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if kind == "user":
            if rec.get("isCompactSummary") and isinstance(content, str):
                b.user("Summary of the earlier part of this conversation:\n\n" + content)
                continue
            blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
            if not isinstance(blocks, list):
                continue
            for blk in blocks:
                if not isinstance(blk, dict):
                    continue
                if blk.get("type") == "text":
                    text = str(blk.get("text") or "")
                    if not text.lstrip().startswith(_CLAUDE_SKIP):
                        b.user(text)
                elif blk.get("type") == "tool_result":
                    b.tool_result(blk.get("content"))
                elif blk.get("type") == "image":
                    b.user("[image]")
        else:
            for blk in content if isinstance(content, list) else []:
                if not isinstance(blk, dict):
                    continue
                if blk.get("type") == "text":
                    b.assistant(str(blk.get("text") or ""))
                elif blk.get("type") in ("tool_use", "server_tool_use"):
                    b.tool_call(str(blk.get("name") or "tool"), blk.get("input"))


# -- Codex --------------------------------------------------------------------------------------------
def _read_codex(path: Path, b: _Builder) -> None:
    for rec in _lines(path):
        kind = rec.get("type")
        p = rec.get("payload")
        if not isinstance(p, dict):
            continue
        if kind == "compacted" and isinstance(p.get("message"), str):
            b.user("Summary of the earlier part of this conversation:\n\n" + p["message"])
            continue
        if kind != "response_item":
            continue
        t = p.get("type")
        if t == "message":
            role = p.get("role")
            parts = [c.get("text") for c in p.get("content") or [] if isinstance(c, dict)]
            text = "\n".join(x for x in parts if isinstance(x, str) and x).strip()
            if role == "user" and text and not text.startswith(("<", "# AGENTS.md")):
                b.user(text)
            elif role == "assistant":
                b.assistant(text)
        elif t in ("function_call", "custom_tool_call"):
            b.tool_call(str(p.get("name") or "tool"), p.get("arguments") if t == "function_call" else p.get("input"))
        elif t == "local_shell_call":
            action = p.get("action")
            action = action if isinstance(action, dict) else {}
            b.tool_call("shell", {"command": action.get("command")})
        elif t in ("function_call_output", "custom_tool_call_output"):
            b.tool_result(p.get("output"))
        elif t == "web_search_call":
            action = p.get("action")
            action = action if isinstance(action, dict) else {}
            b.tool_call("web_search", {"query": action.get("query")})


# -- Antigravity --------------------------------------------------------------------------------------
_REQUEST = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
_METADATA = re.compile(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", re.S)


def agy_transcript(base: Path, cid: str) -> Path:
    return base / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"


def _read_agy(base: Path, cid: str, b: _Builder) -> None:
    path = agy_transcript(base, cid)
    if not path.is_file():
        raise ConvertError("Antigravity hasn't written a transcript for this conversation")
    for rec in _lines(path):
        kind = str(rec.get("type") or "")
        content = rec.get("content")
        text = content if isinstance(content, str) else _text_of(content)
        if kind == "USER_INPUT":
            m = _REQUEST.search(text)
            b.user(m.group(1) if m else _METADATA.sub("", text))
        elif kind == "PLANNER_RESPONSE":
            b.assistant(text)
        elif text.strip() and rec.get("source") != "USER_EXPLICIT":
            # any other step is the model using a tool: RUN_COMMAND, VIEW_FILE, CODE_ACTION, ...
            name = kind.replace("_", " ").lower() or "step"
            first, _, rest = text.strip().partition("\n")
            b.tool_call(name, first)
            if rest.strip():
                b.tool_result(rest)
