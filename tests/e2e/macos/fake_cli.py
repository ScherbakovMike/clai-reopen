#!/usr/bin/env python3
"""Stand-in for the `claude`, `codex` and `agy` CLIs on CI machines, where nobody can sign in.

Installed (symlinked) under all three names. It writes the same files the real CLIs write and holds the
same locks while it runs, so clai-reopen sees it exactly as it sees the real thing:

  claude [--session-id ID | --resume ID]   ~/.claude/sessions/<pid>.json while running (removed on a clean
                                           exit), transcript ~/.claude/projects/<dir>/<ID>.jsonl
  codex [PROMPT] | codex resume ID         rollout ~/.codex/sessions/Y/M/D/rollout-<ts>-<ID>.jsonl,
                                           ~/.codex/thread-writer-locks/<ID>.lock held (removed on a clean exit)
  agy [-i PROMPT] | agy --conversation ID  row in ~/.gemini/antigravity-cli/conversation_summaries.db,
                                           presence/<ID>.lock held (never removed, like the real one)

Every start/resume also leaves ~/.fake-cli/{started,resumed}/<tool>-<ID>.json with its cwd, pid and argv,
so the test can check what the terminal actually ran. SIGTERM/SIGHUP = a clean exit; SIGKILL = a crash.
Plain stdlib, Python 3.9+ (the Terminal's /usr/bin/python3 may be old).
"""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import signal
import sqlite3
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import quote

HOME = Path.home()
MARKS = HOME / ".fake-cli"


def now_ms() -> int:
    return int(time.time() * 1000)


def iso_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def mark(kind: str, tool: str, sid: str, argv: list) -> None:
    d = MARKS / kind
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{tool}-{sid}.json").write_text(json.dumps({"tool": tool, "sid": sid, "cwd": os.getcwd(),
                                                     "pid": os.getpid(), "argv": argv}))


def hold(lock: Path):
    lock.parent.mkdir(parents=True, exist_ok=True)
    f = open(lock, "a+")
    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    return f


def run_until_signal(on_clean_exit=None) -> None:
    def stop(signum, frame):
        if on_clean_exit:
            on_clean_exit()
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    print(f"[fake {Path(sys.argv[0]).name}] pid {os.getpid()} in {os.getcwd()}", flush=True)
    while True:
        time.sleep(3600)


def jsonl(records: list) -> str:
    return "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in records)


def claude(args: list) -> None:
    resumed = "--resume" in args
    if resumed:
        sid = args[args.index("--resume") + 1]
    elif "--session-id" in args:
        sid = args[args.index("--session-id") + 1]
    else:
        sid = str(uuid.uuid4())
    cwd = os.getcwd()
    proj = HOME / ".claude" / "projects" / "".join(c if c.isalnum() else "-" for c in cwd)
    proj.mkdir(parents=True, exist_ok=True)
    prompt = "Continue where we left off" if resumed else "Reply with just the word OK"
    recs = [{"parentUuid": None, "isSidechain": False, "type": "user", "message": {"role": "user", "content": prompt},
             "cwd": cwd, "entrypoint": "cli", "gitBranch": "", "sessionId": sid, "version": "fake",
             "timestamp": iso_now()}]
    if not resumed:
        recs.append({"type": "ai-title", "aiTitle": f"Stand-in Claude work in {Path(cwd).name}", "sessionId": sid})
    recs.append({"type": "last-prompt", "lastPrompt": prompt, "sessionId": sid})
    with open(proj / f"{sid}.jsonl", "a", encoding="utf-8") as f:
        f.write(jsonl(recs))
    reg = HOME / ".claude" / "sessions" / f"{os.getpid()}.json"
    reg.parent.mkdir(parents=True, exist_ok=True)
    reg.write_text(json.dumps({"pid": os.getpid(), "sessionId": sid, "cwd": cwd, "startedAt": now_ms(),
                               "updatedAt": now_ms(), "kind": "interactive", "entrypoint": "cli",
                               "status": "idle", "name": "", "procStart": None}))
    mark("resumed" if resumed else "started", "claude", sid, args)
    run_until_signal(lambda: reg.unlink())


def codex(args: list) -> None:
    resumed = args[:1] == ["resume"]
    sid = args[1] if resumed else str(uuid.uuid4())
    cwd = os.getcwd()
    sessions = HOME / ".codex" / "sessions"
    if resumed:
        found = sorted(sessions.glob(f"*/*/*/rollout-*-{sid}.jsonl"))
        path = found[0] if found else None
        recs = [{"type": "response_item", "payload": {"type": "message", "role": "user",
                                                      "content": [{"type": "input_text", "text": "Continue"}]}}]
    else:
        d = sessions / time.strftime("%Y/%m/%d")
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"rollout-{time.strftime('%Y-%m-%dT%H-%M-%S')}-{sid}.jsonl"
        prompt = " ".join(a for a in args if not a.startswith("-")) or "Reply with just the word OK"
        recs = [{"timestamp": iso_now(), "type": "session_meta",
                 "payload": {"id": sid, "cwd": cwd, "originator": "codex-tui", "source": "cli", "cli_version": "fake",
                             "git": {"branch": ""}}},
                {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                      "content": [{"type": "input_text", "text": prompt}]}},
                {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                                      "content": [{"type": "output_text", "text": "OK"}]}}]
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(jsonl(recs))
    lock_path = HOME / ".codex" / "thread-writer-locks" / f"{sid}.lock"
    lock = hold(lock_path)  # noqa: F841 - held for the life of the process
    mark("resumed" if resumed else "started", "codex", sid, args)
    run_until_signal(lambda: lock_path.unlink())


AGY_TABLE = ("create table if not exists conversation_summaries (conversation_id text primary key, title text, "
             "preview text, step_count integer, last_modified_time datetime, workspace_uris text, status text, "
             "source text, parent_conversation_id text, nesting_depth integer, killed integer, "
             "not_fully_idle integer, last_user_input_time datetime)")


def agy(args: list) -> None:
    resumed = "--conversation" in args
    cid = args[args.index("--conversation") + 1] if resumed else str(uuid.uuid4())
    prompt = args[args.index("-i") + 1] if "-i" in args else "Reply with just the word OK"
    base = HOME / ".gemini" / "antigravity-cli"
    (base / "conversations").mkdir(parents=True, exist_ok=True)
    (base / "conversations" / f"{cid}.db").touch()
    stamp = dt.datetime.now(dt.timezone.utc).isoformat()
    con = sqlite3.connect(str(base / "conversation_summaries.db"))
    con.execute(AGY_TABLE)
    if resumed:
        con.execute("update conversation_summaries set last_modified_time=?, step_count=step_count+1 "
                    "where conversation_id=?", (stamp, cid))
    else:
        uris = json.dumps(["file://" + quote(os.getcwd())])
        con.execute("insert into conversation_summaries values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (cid, f"Stand-in Antigravity task in {Path.cwd().name}", prompt, 2, stamp, uris,
                     "CASCADE_RUN_STATUS_IDLE", "", "", 0, 0, 0, stamp))
    con.commit()
    con.close()
    lock = hold(base / "presence" / f"{cid}.lock")  # noqa: F841
    mark("resumed" if resumed else "started", "agy", cid, args)
    run_until_signal()


def main() -> None:
    tool = Path(sys.argv[0]).name
    args = sys.argv[1:]
    if "--version" in args:
        print(f"{tool} (clai-reopen stand-in)")
        return
    {"claude": claude, "codex": codex, "agy": agy}[tool](args)


if __name__ == "__main__":
    main()
