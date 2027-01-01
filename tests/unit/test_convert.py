"""Fork in another CLI: reading a session's conversation from each CLI, writing it as a new Claude Code or Codex
session (read back with the app's own parsers), the Antigravity handoff file and prompt, and launching."""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from clai_reopen import tools
from clai_reopen.convert import ConvertError, read_conversation
from clai_reopen.convert import conversation as conv_mod
from clai_reopen.convert.fork import fork_and_launch, fork_item, how
from clai_reopen.convert.write import (
    handoff_markdown,
    handoff_prompt,
    new_claude_session,
    new_codex_session,
    turns_for_target,
    write_handoff,
)
from clai_reopen.launch.spec import LaunchItem
from clai_reopen.model import Candidate, Env, TranscriptFile


def _env(home: Path) -> Env:
    """This computer's own kind: a "windows" env exists only on Windows (its paths join with \\)."""
    kind = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
    return Env(env_id=f"{kind}:test", kind=kind, label=kind.capitalize(), claude_dir=home / ".claude", home=home,
               native_home=str(home))


def _jsonl(path: Path, recs: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")
    return path


def _claude_session(home: Path, cwd: str) -> Candidate:
    sid = str(uuid.uuid4())
    recs = [
        {"type": "user", "isMeta": True, "message": {"role": "user", "content": "Caveat: The messages below..."}},
        {"type": "user", "cwd": cwd, "message": {"role": "user", "content": "Fix the failing test. Secret: KIWI-5"}},
        {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "private reasoning"},
            {"type": "text", "text": "Running the tests."},
            {"type": "tool_use", "name": "Bash", "input": {"command": "npm test", "description": "run tests"}}]}},
        {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "content": "1 failing\n  expected 2, got 3"}]}},
        {"type": "assistant", "isSidechain": True, "message": {"role": "assistant", "content": [
            {"type": "text", "text": "sub-agent chatter"}]}},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Fixed it."}]}},
        {"type": "user", "message": {"role": "user", "content": "<command-name>/clear</command-name>"}},
        {"type": "user", "message": {"role": "user", "content": "Thanks!"}},
    ]
    t = _jsonl(home / ".claude" / "projects" / "p" / f"{sid}.jsonl", recs)
    return Candidate(env=_env(home), session_id=sid, state="ended", cwd=cwd, title="Fix the test", transcript=t,
                     tool="claude", git_branch="main")


def _codex_session(home: Path, cwd: str) -> Candidate:
    sid = str(uuid.uuid4())
    recs = [
        {"type": "session_meta", "payload": {"id": sid, "cwd": cwd}},
        {"type": "response_item", "payload": {"type": "message", "role": "developer", "content": [
            {"type": "input_text", "text": "You are Codex"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "<environment_context>x</environment_context>"}]}},
        {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "Add pagination. Secret: FIG-3"}]}},
        {"type": "response_item", "payload": {"type": "reasoning", "summary": [{"text": "hidden"}]}},
        {"type": "response_item", "payload": {"type": "function_call", "name": "shell",
                                              "arguments": json.dumps({"command": ["rg", "paginate"]})}},
        {"type": "response_item", "payload": {"type": "function_call_output", "output": "src/api.py:12"}},
        {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [
            {"type": "output_text", "text": "Done: cursor pagination added."}]}},
    ]
    t = _jsonl(home / ".codex" / "sessions" / "2026" / "12" / "16" / f"rollout-2026-12-16T09-00-00-{sid}.jsonl", recs)
    return Candidate(env=_env(home), session_id=sid, state="ended", cwd=cwd, title="Add pagination", transcript=t,
                     tool="codex")


def _agy_session(home: Path, cwd: str) -> Candidate:
    cid = str(uuid.uuid4())
    base = home / ".gemini" / "antigravity-cli"
    (base / "conversations").mkdir(parents=True)
    (base / "conversations" / f"{cid}.db").write_bytes(b"")
    _jsonl(conv_mod.agy_transcript(base, cid), [
        {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT",
         "content": "<USER_REQUEST>\nRedesign onboarding. Secret: PEAR-4\n</USER_REQUEST>\n"
                    "<ADDITIONAL_METADATA>cursor at 1:1</ADDITIONAL_METADATA>"},
        {"step_index": 1, "source": "MODEL", "type": "RUN_COMMAND", "content": "ls src/screens\nonboarding.tsx"},
        {"step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE", "content": "Here is the plan."},
    ])
    return Candidate(env=_env(home), session_id=cid, state="ended", cwd=cwd, title="Onboarding",
                     transcript=base / "conversations" / f"{cid}.db", tool="agy")


# -- reading ------------------------------------------------------------------------------------------
def test_claude_conversation_keeps_what_was_said_and_notes_tools(tmp_path):
    conv = read_conversation(_claude_session(tmp_path, str(tmp_path / "proj")))
    roles = [t.role for t in conv.turns]
    assert roles == ["user", "assistant", "user"]
    assert "KIWI-5" in conv.turns[0].text and conv.turns[2].text == "Thanks!"
    a = conv.turns[1].text
    assert "Running the tests." in a and "[Bash] npm test" in a and "> 1 failing" in a and "Fixed it." in a
    assert "private reasoning" not in a and "sub-agent chatter" not in a and "/clear" not in a


def test_codex_conversation_leaves_out_injected_context_and_reasoning(tmp_path):
    conv = read_conversation(_codex_session(tmp_path, str(tmp_path / "proj")))
    assert [t.role for t in conv.turns] == ["user", "assistant"]
    assert conv.turns[0].text == "Add pagination. Secret: FIG-3"
    a = conv.turns[1].text
    assert "[shell] rg paginate" in a and "> src/api.py:12" in a and "cursor pagination added" in a
    assert "hidden" not in a and "You are Codex" not in a


def test_agy_conversation_from_its_step_log(tmp_path):
    conv = read_conversation(_agy_session(tmp_path, str(tmp_path / "proj")))
    assert [t.role for t in conv.turns] == ["user", "assistant"]
    assert conv.turns[0].text == "Redesign onboarding. Secret: PEAR-4"
    assert "[run command] ls src/screens" in conv.turns[1].text and "Here is the plan." in conv.turns[1].text


def test_an_agy_conversation_without_a_step_log_says_so(tmp_path):
    c = _agy_session(tmp_path, str(tmp_path / "proj"))
    conv_mod.agy_transcript(c.transcript.parent.parent, c.session_id).unlink()
    with pytest.raises(ConvertError, match="transcript"):
        read_conversation(c)


def test_long_tool_output_is_cut_and_a_huge_conversation_keeps_its_newest_turns(tmp_path, monkeypatch):
    b = conv_mod._Builder()
    b.tool_result("x" * (conv_mod.TOOL_OUTPUT_MAX + 500))
    assert "500 more characters" in b.turns()[0].text
    monkeypatch.setattr(conv_mod, "TOTAL_MAX", 50)
    turns = [conv_mod.Turn("user" if i % 2 == 0 else "assistant", f"turn {i:02d} " + "y" * 10) for i in range(10)]
    dropped = conv_mod._fit(turns)
    assert dropped == 8 and turns[0].role == "user" and turns[-1].text.startswith("turn 09")


# -- writing ------------------------------------------------------------------------------------------
def test_a_claude_copy_reads_back_as_a_claude_session(tmp_path):
    cwd = str(tmp_path / "proj")
    conv = read_conversation(_codex_session(tmp_path, cwd))
    sid = new_claude_session(conv, tmp_path / ".claude", cwd)
    (path,) = (tmp_path / ".claude" / "projects").glob(f"*/{sid}.jsonl")
    recs = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    msgs = [r for r in recs if r.get("type") in ("user", "assistant")]
    assert [m["type"] for m in msgs] == ["user", "assistant"]
    assert msgs[0]["parentUuid"] is None and msgs[1]["parentUuid"] == msgs[0]["uuid"]  # one chain
    assert all(m["sessionId"] == sid and m["cwd"] == cwd for m in msgs)
    assert "FIG-3" in msgs[0]["message"]["content"] and "Copied from a Codex session" in msgs[0]["message"]["content"]
    meta = tools.get("claude").read_meta(_env(tmp_path), TranscriptFile(sid, path, path.stat().st_mtime_ns // 10**6,
                                                                       path.stat().st_size), 64 * 1024)
    assert meta.cwd == cwd and meta.has_user_message
    assert any(r.get("aiTitle") == "From Codex: Add pagination" for r in recs)


def test_a_codex_copy_reads_back_as_a_codex_session(tmp_path):
    cwd = str(tmp_path / "proj")
    conv = read_conversation(_claude_session(tmp_path, cwd))
    sid = new_codex_session(conv, tmp_path / ".codex", cwd)
    assert uuid.UUID(sid).version == 7
    (path,) = (tmp_path / ".codex" / "sessions").rglob(f"rollout-*-{sid}.jsonl")
    meta = tools.get("codex").read_meta(_env(tmp_path), TranscriptFile(sid, path, 0, path.stat().st_size), 64 * 1024)
    assert meta.cwd == cwd and meta.has_user_message and meta.ai_title.startswith("Fix the failing test")
    index = (tmp_path / ".codex" / "session_index.jsonl").read_text(encoding="utf-8")
    assert json.loads(index)["thread_name"] == "From Claude Code: Fix the test"


def test_turns_for_a_target_start_with_the_user_and_end_with_the_assistant(tmp_path):
    conv = read_conversation(_claude_session(tmp_path, str(tmp_path / "proj")))
    turns = turns_for_target(conv)
    assert turns[0].role == "user" and turns[-1].role == "assistant"
    assert turns[0].text.startswith("Fix the failing test")  # the note goes after the prompt: titles stay right


def test_the_agy_handoff_file_and_its_prompt(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path / "tmp"))
    c = _claude_session(tmp_path, str(tmp_path / "proj"))
    conv = read_conversation(c)
    path = write_handoff(conv, c.env)
    text = Path(path).read_text(encoding="utf-8")
    assert text == handoff_markdown(conv) and "KIWI-5" in text and "## Assistant (Claude Code)" in text
    prompt = handoff_prompt(conv, path)
    assert prompt.startswith("From Claude Code: Fix the test. Read the file ")  # what Antigravity titles it by
    assert path in prompt and ";" not in prompt.replace(path, "") and '"' not in prompt
    conv.title = 'Fix "auth"; 100% done & <ok> | ^x'  # nothing in the title that a shell or wt.exe reads
    prompt = handoff_prompt(conv, path)
    assert prompt.startswith("From Claude Code: Fix auth 100 done ok x. Read the file ")
    assert not set(prompt.replace(path, "")) & set(';"%&<>|^`$')


# -- launching ----------------------------------------------------------------------------------------
def test_how_each_target_is_reached():
    assert how("claude", "claude") == "fork" and how("codex", "codex") == "fork"
    assert how("agy", "agy") == "handoff" and how("claude", "agy") == "handoff"
    assert how("agy", "claude") == "copy" and how("claude", "codex") == "copy"


def test_fork_items_per_target(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path / "tmp"))
    c = _claude_session(tmp_path, str(tmp_path / "proj"))
    same = fork_item(c, "claude")
    assert same.fork and same.session_id == c.session_id
    to_codex = fork_item(c, "codex")
    assert to_codex.tool == "codex" and not to_codex.fork and to_codex.resume_args() == ["resume", to_codex.session_id]
    assert list((tmp_path / ".codex" / "sessions").rglob(f"*{to_codex.session_id}.jsonl"))
    to_agy = fork_item(c, "agy")
    assert to_agy.resume_args()[0] == "-i" and "Read the file" in to_agy.resume_args()[1]


def test_a_prompt_is_quoted_for_every_shell():
    env = Env(env_id="wsl:U:a", kind="wsl", label="WSL", claude_dir=Path("x"), home=Path("x"), native_home="/home/a")
    prompt = "Read the file /tmp/clai-reopen-handoff/it's here.md first. Tell me where it stopped."
    it = LaunchItem(env=env, session_id=str(uuid.uuid4()), cwd="/home/a", title="t", cmd="agy", tool="agy",
                    prompt=prompt)
    assert shlex.split(it.command_line()) == ["agy", "-i", prompt]
    assert subprocess.list2cmdline(["agy", "-i", prompt]) == it.windows_command_line()
    ps = it.powershell_command()
    assert ps.startswith("& 'agy' -i '") and "it''s here" in ps
    plain = LaunchItem(env=env, session_id="0" * 8 + "-1111-2222-3333-444455556666", cwd="/", title="t", tool="claude")
    assert plain.command_line() == "claude --resume 00000000-1111-2222-3333-444455556666"  # unchanged by quoting


def test_fork_and_launch_names_the_originals_and_reports_what_couldnt_be_read(tmp_path, monkeypatch):
    launched = []

    def fake_launch(items, cfg, dry_run=False):
        launched.extend(items)
        return [f"opened: {i.session_id[:8]}" for i in items]

    monkeypatch.setattr("clai_reopen.launch.launch_items", fake_launch)
    good = _codex_session(tmp_path, str(tmp_path / "proj"))
    (tmp_path / "proj").mkdir()
    bad = _agy_session(tmp_path, str(tmp_path / "proj"))
    conv_mod.agy_transcript(bad.transcript.parent.parent, bad.session_id).unlink()
    out = fork_and_launch([good, bad], "claude", {}, cfg={})
    assert out[0].startswith(f"ERROR {bad.session_id[:8]}:")
    assert out[1] == f"opened: {good.session_id[:8]}"  # the new session's line names the original
    assert len(launched) == 1 and launched[0].tool == "claude" and launched[0].session_id != good.session_id


def test_new_codex_sessions_sharing_a_short_id_are_each_told_about_a_failure(tmp_path, monkeypatch):
    """Codex ids start with the time: copies made in the same minute share the 8 characters the launcher
    names, so an error for that prefix counts against every original behind it."""
    monkeypatch.setattr("clai_reopen.launch.launch_items",
                        lambda items, cfg, dry_run=False: [f"ERROR {items[0].session_id[:8]}: the terminal failed"])
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    one = _claude_session(tmp_path / "a", str(tmp_path / "a"))
    two = _claude_session(tmp_path / "b", str(tmp_path / "b"))
    out = fork_and_launch([one, two], "codex", {}, cfg={})
    news = sorted(p.name for p in tmp_path.rglob("rollout-*.jsonl"))
    assert len(news) == 2
    from clai_reopen.launch import failed_ids

    if news[0].split("-")[-5][:8] == news[1].split("-")[-5][:8]:  # the usual case: the same minute
        assert failed_ids(out) == {one.session_id[:8], two.session_id[:8]}
    else:
        assert failed_ids(out) == {one.session_id[:8]}
