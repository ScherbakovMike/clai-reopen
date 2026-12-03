"""A Source is one environment plus the file access / process probing needed to scan it."""

from __future__ import annotations

from clai_reopen.model import Env, HookEvent, RegistryEntry, TranscriptFile
from clai_reopen.parsing import events as events_mod
from clai_reopen.parsing import history as history_mod
from clai_reopen.parsing import registry as registry_mod
from clai_reopen.parsing import transcript as transcript_mod


class Source:
    env: Env
    #: True when the environment was not running before we looked (e.g. a stopped WSL distro):
    #: then nothing in its registry can be alive.
    was_stopped: bool = False
    #: Names of the CLIs to scan in this env (None: all). An extra Claude config dir shares its home
    #: with the main env, so only Claude is scanned there (Codex/Antigravity would be found twice).
    tools: tuple[str, ...] | None = None
    #: Set by epoch_and_liveness when the epoch had to be guessed (a failed probe): the scan then
    #: records no snapshot and offers nothing against it (see detect.scan.epoch_trusted).
    epoch_fallback: bool = False

    def __init__(self, env: Env):
        self.env = env

    # -- files (paths work the same for local, UNC and /mnt/c) ---------------------------------
    def registry(self) -> list[RegistryEntry]:
        return registry_mod.read_registry(self.env.claude_dir)

    def transcripts(self) -> list[TranscriptFile]:
        return transcript_mod.list_transcripts(self.env.claude_dir)

    def events(self, now_ms: int) -> list[HookEvent]:
        return events_mod.read_events(self.env.home, now_ms, prune=True)

    def history(self) -> dict:
        return history_mod.read_history(self.env.claude_dir)

    # -- process side ---------------------------------------------------------------------------
    def epoch_ms(self) -> int:
        raise NotImplementedError

    def liveness(self, entries: list[RegistryEntry], epoch_ms: int) -> dict[int, bool]:
        raise NotImplementedError

    def epoch_and_liveness(self, entries: list[RegistryEntry]) -> tuple[int, dict[int, bool]]:
        """One call for both; sources with expensive probes override it to share one probe."""
        epoch = self.epoch_ms()
        return epoch, (self.liveness(entries, epoch) if entries else {})

    def locked(self, paths: list) -> dict:
        """Which of these lock files are held by a running process (Codex / Antigravity sessions).

        Per path: True = held, False = free, None = can't tell (missing file, failed probe)."""
        from clai_reopen.sysinfo.locks import locked_map

        return locked_map(paths)

    # -- launching ------------------------------------------------------------------------------
    def claude_command(self) -> str:
        """How to invoke claude inside this env ('claude' or an absolute path)."""
        return "claude"

    def tool_command(self, tool: str) -> str:
        """How to invoke a CLI inside this env; the terminal's login shell resolves bare names."""
        return self.claude_command() if tool == "claude" else tool
