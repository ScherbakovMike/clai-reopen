"""Fork in…: what to launch so a session goes on in the CLI the user picked."""

from __future__ import annotations

import uuid

from clai_reopen import tools
from clai_reopen.convert.conversation import LABELS, ConvertError, read_conversation
from clai_reopen.convert.write import handoff_prompt, new_claude_session, new_codex_session, write_handoff
from clai_reopen.i18n import _
from clai_reopen.launch.spec import LaunchItem, item_from_candidate
from clai_reopen.model import Candidate

TARGETS = ("claude", "codex", "agy")


def how(source: str, target: str) -> str:
    """'fork' (the CLI's own fork), 'copy' (a new session written in the target's format) or 'handoff'
    (Antigravity reads the conversation from a file first)."""
    if source == target and tools.get(target).can_fork:
        return "fork"
    return "copy" if target in ("claude", "codex") else "handoff"


def fork_item(c: Candidate, target: str, cmd: str = "") -> LaunchItem:
    """Prepares the new session (writing its file when needed) and returns what to launch. Raises
    ConvertError when the conversation can't be read or written."""
    if target not in TARGETS:
        raise ConvertError(f"unknown CLI {target!r}")
    kind = how(c.tool, target)
    if kind == "fork":
        return item_from_candidate(c, cmd or c.tool, fork=True)
    conv = read_conversation(c)
    title = c.title or c.session_id[:8]
    if len(title) > 40:
        title = title[:39] + "…"
    # i18n: the terminal tab title of a session forked into another CLI; {tool}: e.g. "Codex"
    tab = _("{tool} fork: {title}").format(tool=LABELS[target], title=title)
    try:
        if kind == "copy":
            home = tools.get(target).data_dir(c.env)
            writer = new_claude_session if target == "claude" else new_codex_session
            sid = writer(conv, home, c.cwd)
            return LaunchItem(env=c.env, session_id=sid, cwd=c.cwd, title=tab, cmd=cmd or target, tool=target)
        path = write_handoff(conv, c.env)
    except OSError as exc:
        raise ConvertError(str(exc)) from exc
    return LaunchItem(env=c.env, session_id=str(uuid.uuid4()), cwd=c.cwd, title=tab, cmd=cmd or target, tool=target,
                      prompt=handoff_prompt(conv, path))


def fork_and_launch(cands: list[Candidate], target: str, cmds: dict, cfg: dict | None = None) -> list[str]:
    """Forks each session into `target` and opens the new sessions; the launcher's result lines, with each
    line about a new session naming the original's id (so failures are told per original)."""
    from clai_reopen import config
    from clai_reopen.launch import launch_items

    items: list[LaunchItem] = []
    out: list[str] = []
    # new id prefix -> the originals' prefixes. Codex ids start with the time, so new Codex sessions made in the
    # same minute share their first 8 characters, which is what the launcher's lines name.
    originals: dict[str, list[str]] = {}
    for c in cands:
        cmd = cmds.get((c.env.env_id, target)) or (cmds.get(c.env.env_id) if target == "claude" else None) or target
        try:
            item = fork_item(c, target, cmd)
        except (ConvertError, ValueError) as exc:
            out.append(f"ERROR {c.session_id[:8]}: {exc}")
            continue
        try:  # a folder that's gone: the new session opens in the home folder (found by its id from anywhere)
            p = c.env.reachable_path(item.cwd) if item.cwd else None
            missing = not item.cwd or (p is not None and not p.is_dir())
        except OSError:
            missing = False
        if missing:
            item.cwd = c.env.native_home
        originals.setdefault(item.session_id[:8], []).append(c.session_id[:8])
        items.append(item)
    if items:
        for line in launch_items(items, cfg if cfg is not None else config.load()):
            new = next((n for n in originals if n in line), None)
            if new is None:
                out.append(line)
            elif line.startswith("ERROR"):  # can't tell which of them: each is told it failed
                out.extend(line.replace(new, old) for old in dict.fromkeys(originals[new]))
            else:
                out.append(line.replace(new, originals[new][0]))
    return out
