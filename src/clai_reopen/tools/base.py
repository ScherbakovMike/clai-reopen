"""Common interface for the supported CLIs."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from clai_reopen.model import Env, HookEvent, RegistryEntry, TranscriptFile, TranscriptMeta


@dataclass
class ToolData:
    entries: list[RegistryEntry] = field(default_factory=list)  # live markers, .alive set
    transcripts: dict[str, TranscriptFile] = field(default_factory=dict)
    events: list[HookEvent] = field(default_factory=list)


class Tool:
    name = ""
    label = ""
    #: what is resumed: claude --resume <id> | codex resume <id> | agy --conversation <id>
    resume_flag: list[str] = []

    def data_dir(self, env: Env) -> Path:
        raise NotImplementedError

    def present(self, env: Env) -> bool:
        try:
            return self.data_dir(env).is_dir()
        except OSError:
            return False

    def collect(self, src, now_ms: int, registry: list[RegistryEntry] | None = None) -> ToolData:
        raise NotImplementedError

    def read_meta(self, env: Env, tf: TranscriptFile, tail_limit: int) -> TranscriptMeta:
        raise NotImplementedError

    def history(self, env: Env) -> dict:
        return {}

    def resume_args(self, session_id: str) -> list[str]:
        return [*self.resume_flag, session_id]

    def snapshot_key(self, env_id: str) -> str:
        return f"{env_id}|{self.name}"

    def live_label(self) -> str:
        """Used in reasons: '<label> still listed it as running at the restart'."""
        return self.label.split()[0]
