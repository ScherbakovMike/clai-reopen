"""Fixtures: a fake Claude config dir builder and a Source with injected clock/liveness."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import pytest

from claude_reopen.model import Env
from claude_reopen.sources.base import Source

HOUR = 3600 * 1000


def sid() -> str:
    return str(uuid.uuid4())


class FakeClaudeHome:
    def __init__(self, root: Path):
        self.home = root
        self.claude = root / ".claude"
        (self.claude / "sessions").mkdir(parents=True)
        (self.claude / "projects").mkdir(parents=True)

    def registry(self, pid: int, session_id: str, cwd: str, started_at: int, updated_at: int | None = None,
                 kind: str = "interactive", entrypoint: str = "cli", status: str = "idle", name: str = "",
                 proc_start: str | None = None) -> Path:
        p = self.claude / "sessions" / f"{pid}.json"
        p.write_text(json.dumps({
            "pid": pid, "sessionId": session_id, "cwd": cwd, "startedAt": started_at,
            "updatedAt": updated_at or started_at, "kind": kind, "entrypoint": entrypoint,
            "status": status, "name": name, "nameSource": "auto", "procStart": proc_start,
        }))
        return p

    def transcript(self, session_id: str, cwd: str, mtime_ms: int, title: str = "", last_prompt: str = "hello",
                   entrypoint: str = "cli", branch: str = "main", session_kind: str | None = None,
                   big_blob_kb: int = 0, user_message: bool = True, compact: bool = True) -> Path:
        d = self.claude / "projects" / cwd.replace("/", "-").replace("\\", "-").replace(":", "-")
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{session_id}.jsonl"
        lines = [
            {"type": "mode", "mode": "normal", "sessionId": session_id},
            {"type": "permission-mode", "permissionMode": "default", "sessionId": session_id},
        ]
        if user_message:
            u = {"parentUuid": None, "isSidechain": False, "type": "user",
                 "message": {"role": "user", "content": last_prompt}, "cwd": cwd, "entrypoint": entrypoint,
                 "gitBranch": branch, "sessionId": session_id, "version": "2.1.333", "timestamp": "2026-12-01T10:00:00Z"}
            if session_kind:
                u["sessionKind"] = session_kind
            lines.append(u)
        if big_blob_kb:
            lines.append({"type": "api-request-blob", "blob": "x" * (big_blob_kb * 1024)})
        if title:
            lines.append({"type": "ai-title", "aiTitle": title, "sessionId": session_id})
            lines.append({"type": "agent-name", "agentName": title, "sessionId": session_id})
        lines.append({"type": "last-prompt", "lastPrompt": last_prompt, "sessionId": session_id})
        if big_blob_kb:
            lines.append({"type": "api-request-blob", "blob": "y" * (big_blob_kb * 1024)})
        seps = (",", ":") if compact else (", ", ": ")  # Claude writes compact JSON
        p.write_text("\n".join(json.dumps(x, separators=seps) for x in lines) + "\n", encoding="utf-8")
        os.utime(p, (mtime_ms / 1000, mtime_ms / 1000))
        return p

    def event(self, session_id: str, event: str, at_ms: int, reason: str = "", source: str = "startup") -> Path:
        d = self.home / ".claude-reopen" / "events"
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{at_ms}-{abs(hash((session_id, event, at_ms))) % 100000}.json"
        data = {"session_id": session_id, "hook_event_name": event, "cwd": "/x"}
        if event == "SessionEnd":
            data["reason"] = reason
        else:
            data["source"] = source
        p.write_text(json.dumps(data))
        return p


class FakeSource(Source):
    def __init__(self, fake: FakeClaudeHome, epoch: int, alive_pids: set[int] | None = None,
                 kind: str = "linux", env_id: str = "linux:test", was_stopped: bool = False):
        super().__init__(Env(env_id=env_id, kind=kind, label="Test", claude_dir=fake.claude, home=fake.home,
                             native_home=str(fake.home), login_shell="/bin/bash"))
        self._epoch = epoch
        self.alive_pids = alive_pids or set()
        self.was_stopped = was_stopped

    def epoch_ms(self) -> int:
        return self._epoch

    def liveness(self, entries, epoch_ms):
        return {e.pid: e.pid in self.alive_pids for e in entries}


@pytest.fixture
def fake_home(tmp_path) -> FakeClaudeHome:
    return FakeClaudeHome(tmp_path / "home")


@pytest.fixture
def store(tmp_path):
    from claude_reopen.detect.store import Store

    return Store(tmp_path / "state")
