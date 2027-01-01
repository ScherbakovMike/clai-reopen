"""Fork in another CLI: a session's conversation is read from Claude Code, Codex or Antigravity and

  - written as a new session of Claude Code or Codex, which then resume it like one of their own
    (claude --resume <new id> / codex resume <new id>);
  - or, for Antigravity (which can't take in another CLI's session), written to a file in a temp folder that
    a new agy session is asked to read first (agy won't read files in its own data folder).

What can't move between vendors is left behind: tool calls and their results become short text notes, and
the model's reasoning is not copied. Very long conversations keep their newest turns.
"""

from __future__ import annotations

from clai_reopen.convert.conversation import Conversation, ConvertError, Turn, read_conversation

__all__ = ["Conversation", "ConvertError", "Turn", "read_conversation"]
