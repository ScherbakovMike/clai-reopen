"""The AI coding CLIs clai-reopen knows: where each keeps its sessions, how to tell a live one, how to
resume one. Detection and scoring are shared; each tool only normalizes its own data into
RegistryEntry (live markers) + TranscriptFile (session files) + TranscriptMeta (details)."""

from __future__ import annotations

from clai_reopen.tools.agy import AntigravityTool
from clai_reopen.tools.base import Tool, ToolData
from clai_reopen.tools.claude import ClaudeTool
from clai_reopen.tools.codex import CodexTool

TOOLS: list[Tool] = [ClaudeTool(), CodexTool(), AntigravityTool()]
BY_NAME: dict[str, Tool] = {t.name: t for t in TOOLS}


def get(name: str) -> Tool:
    return BY_NAME.get(name, TOOLS[0])


def label(name: str) -> str:
    return get(name).label


__all__ = ["TOOLS", "BY_NAME", "Tool", "ToolData", "get", "label"]
