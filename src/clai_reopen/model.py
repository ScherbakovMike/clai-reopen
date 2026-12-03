"""Plain data types shared by every layer."""

from __future__ import annotations

import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeGuard

UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


def is_session_id(value: object) -> TypeGuard[str]:
    """A session / conversation id: a UUID string and nothing else (JSON may hold any type here)."""
    return isinstance(value, str) and UUID_RE.fullmatch(value) is not None


def now_ms() -> int:
    return int(time.time() * 1000)


# Tiers, strongest first.
TIER_A = "A"  # certainly open when the machine went down
TIER_B = "B"  # probably open
TIER_C = "C"  # recently active, unknown whether open

# States of a session as seen right now.
ST_INTERRUPTED = "interrupted"  # candidate for reopening
ST_RUNNING = "running"
ST_REOPENED = "reopened"  # we launched it after the current epoch started
ST_CLOSED = "closed"  # the user closed it (hook evidence) or it simply ended
ST_DISMISSED = "dismissed"


@dataclass(frozen=True)
class Env:
    """One place sessions live: an OS (or WSL distro) + a user. `claude_dir` is that user's Claude Code
    folder; the other CLIs' folders are found under `home` (see clai_reopen.tools)."""

    env_id: str  # "win:HOST", "wsl:Ubuntu:alice", "linux:<machine-id>", "mac:HOST"
    kind: str  # "windows" | "wsl" | "linux" | "macos"
    label: str  # human label, e.g. "Windows" or "WSL · Ubuntu"
    claude_dir: Path  # Claude config dir, as reachable from THIS process
    home: Path  # the env user's home dir, as reachable from THIS process
    native_home: str = ""  # the home path as seen inside the env ("/home/alice", "C:\\Users\\bob")
    distro: str | None = None
    user: str | None = None
    login_shell: str | None = None  # POSIX envs only
    fs_root: Path | None = None  # where the env's "/" is reachable from this process (WSL: UNC root)

    def reachable_path(self, native_path: str) -> Path | None:
        """Map a path inside the env to one this process can stat, if possible."""
        if not native_path:
            return None
        if self.fs_root is not None:  # WSL distro seen from Windows
            return self.fs_root.joinpath(*[p for p in native_path.split("/") if p])
        if self.kind == "windows" and sys.platform != "win32":  # Windows host seen from inside WSL
            if native_path[1:3] == ":\\":
                return Path("/mnt/" + native_path[0].lower() + "/" + native_path[3:].replace("\\", "/"))
            return None
        return Path(native_path)


@dataclass
class RegistryEntry:
    """One ~/.claude/sessions/<pid>.json file: Claude's own live-session registry."""

    pid: int
    session_id: str
    cwd: str
    started_at: int = 0  # ms since epoch
    updated_at: int = 0
    proc_start: str | None = None  # Windows: creation FILETIME; Linux: probably /proc starttime ticks
    version: str = ""
    kind: str = "interactive"
    entrypoint: str = "cli"
    name: str = ""
    name_source: str = ""
    status: str = ""
    path: Path | None = None
    alive: bool | None = None  # True/False once liveness is known; None: decide by pid (scoring.entry_alive)

    @property
    def interactive(self) -> bool:
        return (self.kind or "interactive") == "interactive" and (self.entrypoint or "cli") == "cli"


@dataclass
class TranscriptFile:
    session_id: str
    path: Path
    mtime_ms: int
    size: int


@dataclass
class TranscriptMeta:
    session_id: str
    cwd: str = ""
    git_branch: str = ""
    entrypoint: str = ""
    session_kind: str = ""
    version: str = ""
    custom_title: str = ""
    ai_title: str = ""
    agent_name: str = ""
    last_prompt: str = ""
    has_user_message: bool = False

    @property
    def interactive(self) -> bool:
        return (self.entrypoint or "cli") == "cli" and self.session_kind != "bg"


@dataclass
class HookEvent:
    session_id: str
    event: str  # "SessionStart" | "SessionEnd"
    at_ms: int
    reason: str = ""  # SessionEnd reason
    source: str = ""  # SessionStart source
    cwd: str = ""


@dataclass
class Candidate:
    """A session as presented to the user."""

    env: Env
    session_id: str
    state: str
    tier: str | None = None
    reasons: list[str] = field(default_factory=list)
    cwd: str = ""
    title: str = ""
    git_branch: str = ""
    last_active_ms: int = 0
    status_at_end: str = ""  # registry status when last seen ("busy", "idle", ...)
    transcript: Path | None = None
    last_prompt: str = ""  # the user's last prompt: often the best way to tell sessions apart
    tool: str = "claude"  # which CLI: "claude" | "codex" | "agy"

    @property
    def key(self) -> tuple[str, str]:
        return (self.env.env_id, self.session_id)

    @property
    def preselect(self) -> bool:
        return self.state == ST_INTERRUPTED and self.tier in (TIER_A, TIER_B)


@dataclass
class EnvScan:
    """Everything found for one environment."""

    env: Env
    epoch_ms: int  # start of the current epoch (boot / logon / distro start) for this env
    prev_epoch_end_ms: int  # E: last sign of life before the epoch started
    candidates: list[Candidate] = field(default_factory=list)  # tiers A/B/C, any state
    sessions: list[Candidate] = field(default_factory=list)  # "All recent" view
    errors: list[str] = field(default_factory=list)
    was_stopped: bool = False  # WSL distro was not running before we scanned it
    claude_cmd: str = "claude"  # how to invoke claude inside this env
    tool_cmds: dict[str, str] = field(default_factory=dict)  # tool -> command inside this env
    tools: list[str] = field(default_factory=list)  # CLIs found in this env
