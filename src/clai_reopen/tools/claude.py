"""Claude Code: session registry (~/.claude/sessions), transcripts (~/.claude/projects), hook events."""

from __future__ import annotations

from pathlib import Path

from clai_reopen.model import Env, RegistryEntry, TranscriptFile, TranscriptMeta
from clai_reopen.parsing import events as events_mod
from clai_reopen.parsing import history as history_mod
from clai_reopen.parsing import registry as registry_mod
from clai_reopen.parsing import transcript as transcript_mod
from clai_reopen.tools.base import Tool, ToolData


def index_transcripts(tfs: list[TranscriptFile]) -> dict[str, TranscriptFile]:
    out: dict[str, TranscriptFile] = {}
    for tf in tfs:
        cur = out.get(tf.session_id)
        if cur is None or tf.mtime_ms > cur.mtime_ms:
            out[tf.session_id] = tf
    return out


class ClaudeTool(Tool):
    name = "claude"
    label = "Claude Code"
    resume_flag = ["--resume"]
    can_fork = True

    def data_dir(self, env: Env) -> Path:
        return env.claude_dir

    def registry(self, env: Env) -> list[RegistryEntry]:
        return registry_mod.read_registry(env.claude_dir)

    def collect(self, src, now_ms: int, registry: list[RegistryEntry] | None = None) -> ToolData:
        env = src.env
        try:
            events = events_mod.read_events(env.home, now_ms, prune=True)
        except OSError:
            events = []
        return ToolData(entries=registry if registry is not None else self.registry(env),
                        transcripts=index_transcripts(transcript_mod.list_transcripts(env.claude_dir)),
                        events=events)

    def live_entries(self, src, now_ms: int, registry: list[RegistryEntry] | None = None) -> list[RegistryEntry]:
        return registry if registry is not None else self.registry(src.env)

    def read_meta(self, env: Env, tf: TranscriptFile, tail_limit: int) -> TranscriptMeta:
        return transcript_mod.read_meta(tf, tail_limit=tail_limit)

    def history(self, env: Env) -> dict:
        return history_mod.read_history(env.claude_dir)

    def fork_args(self, session_id: str) -> list[str]:
        return [*self.resume_flag, session_id, "--fork-session"]  # a new session id, the history copied

    def snapshot_key(self, env_id: str) -> str:
        return env_id  # kept for compatibility with snapshots written before multi-CLI support

    def live_label(self) -> str:
        return "Claude"
