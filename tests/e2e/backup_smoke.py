"""CI smoke test of password-protected backups with the built executable (proves the cryptography package
is bundled): a Claude Code session in this runner's home is backed up with a password, deleted, and restored
byte for byte; a wrong password is refused. Throwaway CI runners only: it writes to ~/.claude.

    python tests/e2e/backup_smoke.py dist/clai-reopen[.exe]
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

if not (os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS")):
    raise SystemExit("backup_smoke.py writes to ~/.claude: it runs on CI runners only")

EXE = str(Path(sys.argv[1]).resolve())
PW = "smoke-test-Passw0rd"
work = Path(tempfile.mkdtemp(prefix="clai-backup-smoke-"))
folder = work / "cloud"
folder.mkdir()
env = {**os.environ, "CLAI_REOPEN_STATE_DIR": str(work / "state"), "CLAI_REOPEN_CONFIG_DIR": str(work / "cfg"),
       "CLAI_REOPEN_BACKUP_PASSWORD": PW, "NO_COLOR": "1"}


def run(*args: str, **extra) -> str:
    p = subprocess.run([EXE, *args], env={**env, **extra}, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=300, stdin=subprocess.DEVNULL)
    print(f"$ clai-reopen {' '.join(args)}  -> {p.returncode}\n{p.stdout}{p.stderr}", flush=True)
    if p.returncode != 0:
        raise SystemExit(f"failed: {args}")
    return p.stdout


# a session as Claude Code writes it
sid = str(uuid.uuid4())
cwd = str(work / "proj")
Path(cwd).mkdir()
proj = Path.home() / ".claude" / "projects" / "".join(ch if ch.isalnum() else "-" for ch in cwd)
proj.mkdir(parents=True, exist_ok=True)
transcript = proj / f"{sid}.jsonl"
lines = [{"type": "user", "message": {"role": "user", "content": "remember the word PLUM-7"}, "cwd": cwd,
          "entrypoint": "cli", "gitBranch": "main", "sessionId": sid, "version": "2.1.340",
          "timestamp": "2026-12-15T10:00:00Z", "parentUuid": None, "isSidechain": False},
         {"type": "ai-title", "aiTitle": "Backup smoke test", "sessionId": sid},
         {"type": "last-prompt", "lastPrompt": "remember the word PLUM-7", "sessionId": sid}]
transcript.write_text("\n".join(json.dumps(x, separators=(",", ":")) for x in lines) + "\n", encoding="utf-8")
then = time.time() - 600
os.utime(transcript, (then, then))
original = transcript.read_bytes()

# --no-remember: every run needs the password, so a wrong one can be tried below
run("backup", "setup", "--folder", str(folder), "--encrypt", "--no-remember", "--no-wsl", "--keep", "1")
out = run("backup", "--no-boot")
assert "Backed up 1 session" in out, out
archives = list(folder.rglob("*.zip.enc"))
assert len(archives) == 1, archives
assert b"PLUM-7" not in archives[0].read_bytes(), "the archive is not encrypted"
assert not list(folder.rglob("index.json")), "the index must be encrypted too"

locked = json.loads(run("backups", "--json", CLAI_REOPEN_BACKUP_PASSWORD="wrong-password"))
assert locked and all(m["locked"] and not m["sessions"] for m in locked), locked  # a wrong password opens nothing
listed = json.loads(run("backups", "--json"))
assert any(e["session_id"] == sid for m in listed for e in m["sessions"]), listed

transcript.unlink()
run("restore", sid[:8])
assert transcript.read_bytes() == original, "restored transcript differs"
print("backup smoke test: OK")
