"""Fixtures: a fake Claude config dir builder and a Source with injected clock/liveness."""

from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path

import pytest

from clai_reopen.model import Env
from clai_reopen.sources.base import Source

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
        d = self.home / ".clai-reopen" / "events"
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
                 kind: str = "linux", env_id: str = "linux:test", was_stopped: bool = False,
                 held_locks: set[str] | None = None):
        super().__init__(Env(env_id=env_id, kind=kind, label="Test", claude_dir=fake.claude, home=fake.home,
                             native_home=str(fake.home), login_shell="/bin/bash"))
        self._epoch = epoch
        self.alive_pids = alive_pids or set()
        self.was_stopped = was_stopped
        self.held_locks = held_locks or set()  # lock file stems that a "running" CLI holds

    def epoch_ms(self) -> int:
        return self._epoch

    def liveness(self, entries, epoch_ms):
        return {e.pid: e.pid in self.alive_pids for e in entries}

    def locked(self, paths):
        return {p: Path(p).stem in self.held_locks for p in paths}


def write_codex_rollout(home: Path, sid: str, cwd: str, mtime_ms: int, prompts=("Fix the bug",),
                        originator: str = "codex-tui", branch: str = "main") -> Path:
    d = home / ".codex" / "sessions" / "2026" / "12" / "01"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"rollout-2026-12-01T10-00-00-{sid}.jsonl"
    lines = [{"timestamp": "2026-12-01T10:00:00Z", "type": "session_meta",
              "payload": {"id": sid, "cwd": cwd, "originator": originator,
                          "source": "exec" if originator == "codex_exec" else "cli",
                          "cli_version": "0.167.1", "base_instructions": {"text": "x" * 5000},
                          "git": {"branch": branch}}},
             {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
                 {"type": "input_text", "text": "<environment_context>\n<cwd>x</cwd>\n</environment_context>"}]}}]
    for text in prompts:
        lines.append({"type": "response_item", "payload": {"type": "message", "role": "user",
                                                           "content": [{"type": "input_text", "text": text}]}})
        lines.append({"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                                           "content": [{"type": "output_text", "text": "ok"}]}})
    p.write_text("\n".join(json.dumps(x, separators=(",", ":")) for x in lines) + "\n", encoding="utf-8")
    os.utime(p, (mtime_ms / 1000, mtime_ms / 1000))
    return p


def write_agy(home: Path, rows: list[dict], history: list[dict] | None = None) -> Path:
    import sqlite3

    base = home / ".gemini" / "antigravity-cli"
    (base / "presence").mkdir(parents=True, exist_ok=True)
    (base / "conversations").mkdir(parents=True, exist_ok=True)
    db = base / "conversation_summaries.db"
    con = sqlite3.connect(db)
    con.execute("create table conversation_summaries (conversation_id text, title text, preview text, "
                "step_count integer, last_modified_time datetime, workspace_uris text, status text, source text, "
                "parent_conversation_id text, nesting_depth integer, killed integer, not_fully_idle integer, "
                "last_user_input_time datetime)")
    for r in rows:
        con.execute("insert into conversation_summaries values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (r["id"], r.get("title", ""), r.get("preview", ""), r.get("steps", 3), r["modified"],
                     json.dumps(r.get("uris", [])), "CASCADE_RUN_STATUS_IDLE", "", r.get("parent", ""),
                     r.get("depth", 0), 0, 0, r.get("last_input", r["modified"])))
        (base / "presence" / f"{r['id']}.lock").write_text("")
        (base / "conversations" / f"{r['id']}.db").write_text("")
    con.commit()
    con.close()
    if history:
        (base / "history.jsonl").write_text("\n".join(json.dumps(h) for h in history) + "\n", encoding="utf-8")
    return base


@pytest.fixture(autouse=True)
def _own_state_and_config(tmp_path_factory, monkeypatch):
    """Every test gets its own state and settings folders. Without this a test that starts the window can
    reach a clai-reopen running on the machine (its window.json is in the real state folder) and pop up
    that window, or read and write the user's settings."""
    base = tmp_path_factory.mktemp("clai-reopen-dirs")
    monkeypatch.setenv("CLAI_REOPEN_STATE_DIR", str(base / "state"))
    monkeypatch.setenv("CLAI_REOPEN_CONFIG_DIR", str(base / "cfg"))
    # an update check a test sets off by accident fails at once instead of asking GitHub
    monkeypatch.setenv("CLAI_REOPEN_UPDATE_API", "http://127.0.0.1:9/no-network-in-tests")
    # the window in English whatever this machine's language (tests of other languages set their own)
    monkeypatch.setenv("CLAI_REOPEN_LANGUAGE", "en")
    # remembered backup keys go to that state folder, never to this machine's Keychain or Secret Service
    monkeypatch.setenv("CLAI_REOPEN_KEY_STORE", "file")
    yield
    from clai_reopen import i18n

    i18n.set_language("en")


@pytest.fixture
def fake_home(tmp_path) -> FakeClaudeHome:
    return FakeClaudeHome(tmp_path / "home")


@pytest.fixture
def store(tmp_path):
    from clai_reopen.detect.store import Store

    return Store(tmp_path / "state")


@pytest.fixture
def root():
    """A hidden Tk root for one GUI test, like the window of an autostart.

    Skipped on macOS with Tk 8.6: there the GUI tests are unreliable in a way the app is not. Once an
    earlier root in the same process was destroyed (every GUI test after the first), a hidden root's
    `update()` can spin forever (Tk keeps posting itself a redraw; seen with Tk 8.6.13 and 8.6.16),
    and keeping the windows shown instead let an older Tk abort while drawing. The app makes one root
    per process. On macOS the GUI tests run with Tk 9 (the Python 3.14 job), and the end-to-end job
    opens the real window with the same Python and Tk 8.6 as the released app.
    """
    tk = pytest.importorskip("tkinter")
    if sys.platform == "darwin" and tk.TkVersion < 9:
        pytest.skip("Tk 8.6 on macOS: GUI unit tests run with Tk 9 (see the root fixture)")
    try:
        r = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    except RuntimeError as exc:  # a Python built against other Tk headers than the Tk it loads
        pytest.skip(f"this Python's Tk is broken: {exc}")
    r.withdraw()
    yield r
    try:
        r.destroy()
    except tk.TclError:
        pass
