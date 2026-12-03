"""End-to-end test of Codex and Antigravity sessions on the Windows host.

  1. start one interactive Codex and one interactive Antigravity session (in pseudo-consoles, so the
     test can answer the folder-trust prompts), each with one prompt
  2. the agent heartbeat (`clai-reopen snapshot`) sees both live (their lock files are held)
  3. kill both processes and Codex's background app-server (a reboot ends it too), then simulate the
     restart (CLAI_REOPEN_FAKE_EPOCH_MS=now: the host can't really be rebooted from a test)
  4. both must be offered as tier A: Codex from its lock file left behind, Antigravity from the snapshot
  5. `clai-reopen open` must resume both in Windows Terminal (`codex resume <id>`,
     `agy --conversation <id>`) in their folders; their locks must be held again

Needs pywinpty (`uv pip install pywinpty`). Run from the repo root on Windows:
  .venv\\Scripts\\python tests\\e2e\\agents\\e2e_agents.py [--keep]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
OUT = REPO / "tests" / "e2e" / "out"
sys.path.insert(0, str(REPO / "src"))

from clai_reopen.launch.envclean import clean_env  # noqa: E402
from clai_reopen.sysinfo.locks import is_locked  # noqa: E402

HOME = Path(os.environ["USERPROFILE"])
CODEX = HOME / ".codex"
AGY = HOME / ".gemini" / "antigravity-cli"
PROMPT = "Reply with just the word OK and nothing else."
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(\x07|\x1b\\)|\x1b[@-Z\\-_]")
RESULTS: list[tuple[str, bool, str]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail else ""), flush=True)
    return ok


SKIPPED: list[tuple[str, str]] = []


def skip(name, why):
    """A part this machine can't test (reported, never counted as passed)."""
    SKIPPED.append((name, why))
    print(f"[SKIP] {name} -- {why}", flush=True)


class Pty:
    def __init__(self, argv, cwd):
        from winpty import PtyProcess

        self.p = PtyProcess.spawn(argv, cwd=str(cwd), dimensions=(45, 160), env=clean_env())
        self.buf = ""
        threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self):
        while True:
            try:
                self.buf = (self.buf + self.p.read(4096))[-30000:]
            except (EOFError, OSError):
                return

    def screen(self):
        return ANSI.sub("", self.buf)


def app(*args, env):
    return subprocess.run([sys.executable, "-m", "clai_reopen", *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env, timeout=300)


def scan(env, all_=True):
    r = app("list", "--json", "--no-wsl", *(["--all"] if all_ else []), env=env)
    return json.loads(r.stdout)


def find(scans, sid, view):
    for s in scans:
        for c in s[view]:
            if c["session_id"] == sid:
                return c
    return None


def wait_for(pred, timeout, step=2.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return pred()


def agy_steps(cid: str) -> int:
    try:
        con = sqlite3.connect(f"file:{(AGY / 'conversation_summaries.db').as_posix()}?mode=ro", uri=True)
        row = con.execute("select step_count from conversation_summaries where conversation_id=?", (cid,)).fetchone()
        con.close()
        return int(row[0]) if row else 0
    except sqlite3.Error:
        return 0


def pids_with(text: str, created_after_ms: int = 0) -> list[int]:
    """Processes whose command line contains `text` and that were created at or after `created_after_ms`."""
    ps = (f"Get-CimInstance Win32_Process | Where-Object {{ $_.CommandLine -like '*{text}*' }} | "
          "ForEach-Object { [string]$_.ProcessId + ' ' + ([DateTimeOffset]$_.CreationDate).ToUnixTimeMilliseconds() }")
    r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], capture_output=True, text=True)
    out = []
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        pid, created = int(parts[0]), int(parts[1])
        if pid != os.getpid() and created >= created_after_ms:
            out.append(pid)
    return out


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # screens of the CLIs end up in the log
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()
    state = OUT / "state-agents"
    shutil.rmtree(state, ignore_errors=True)
    env = dict(clean_env(), CLAI_REOPEN_STATE_DIR=str(state), CLAI_REOPEN_CONFIG_DIR=str(OUT / "config"),
               PYTHONPATH=str(REPO / "src"))
    cx_dir, ag_dir = OUT / "cx1", OUT / "ag1"
    for d in (cx_dir, ag_dir):
        d.mkdir(parents=True, exist_ok=True)
    # a unique token in the prompt marks every process of this run (codex.cmd -> node -> codex.exe),
    # so the "power cut" can kill the whole chain reliably
    token = f"e2e{int(time.time())}"
    prompt = f"{PROMPT} (run {token})"

    # 1. start the sessions -------------------------------------------------------------------------
    # Processes created before this moment are not ours: the "power cut" never touches them (for example
    # the user's own Codex app-server).
    test_started_ms = int(time.time() * 1000) - 1000
    rollouts_before = {str(p) for p in (CODEX / "sessions").rglob("*.jsonl")}
    presence_before = {p.name for p in (AGY / "presence").glob("*.lock")}
    print("starting Codex and Antigravity sessions…", flush=True)
    cx = Pty([shutil.which("codex.cmd") or "codex", prompt], cx_dir)
    ag = Pty([shutil.which("agy") or "agy", "-i", prompt], ag_dir)
    cx_trusted = ag_trusted = False
    cx_id = ag_id = None
    end = time.time() + 180
    while time.time() < end:
        time.sleep(2)
        s1, s2 = cx.screen(), ag.screen()
        if not cx_trusted and re.search(r"Trust this folder|Do you trust", s1, re.I):
            cx.p.write("\r")
            cx_trusted = True
        if not ag_trusted and re.search(r"trust the contents|trust this folder", s2, re.I):
            ag.p.write("\r")
            ag_trusted = True
        new = [p for p in (CODEX / "sessions").rglob("*.jsonl") if str(p) not in rollouts_before]
        if new and not cx_id:
            cx_id = new[0].name[:-6][-36:]
        newp = [p for p in (AGY / "presence").glob("*.lock") if p.name not in presence_before]
        if newp and not ag_id:
            ag_id = newp[0].stem
        cx_done = cx_id and '"role":"assistant"' in new[0].read_text(encoding="utf-8", errors="replace")
        ag_done = ag_id and agy_steps(ag_id) >= 2
        if cx_done and ag_done:
            break
    if not check("Codex session started and answered", bool(cx_id and cx_done), str(cx_id)):
        print(cx.screen()[-1500:])
        return report()
    if not check("Antigravity session started and answered", bool(ag_id and ag_done), str(ag_id)):
        print(ag.screen()[-1500:])
        return report()
    cx_lock = CODEX / "thread-writer-locks" / f"{cx_id}.lock"
    ag_lock = AGY / "presence" / f"{ag_id}.lock"
    check("both lock files are held while the sessions run", bool(is_locked(cx_lock)) and bool(is_locked(ag_lock)))

    # 2. live + snapshot ----------------------------------------------------------------------------------
    r = app("snapshot", env=env)
    check("agent heartbeat snapshot", r.returncode == 0, r.stdout.strip())
    scans = scan(env)
    st = {k: (find(scans, i, "sessions") or {}) for k, i in (("codex", cx_id), ("agy", ag_id))}
    check("both reported running, with the right tool",
          all(v.get("state") == "running" and v.get("tool") == k for k, v in st.items()),
          str({k: (v.get("state"), v.get("tool")) for k, v in st.items()}))

    # 3. power cut ------------------------------------------------------------------------------------
    # A reboot also ends Codex's background app-server, which otherwise keeps the thread (and its lock)
    # alive after the terminal is gone. Only app-servers started by this run are killed.
    for pid in [cx.p.pid, ag.p.pid, *pids_with(token), *pids_with("app-server", created_after_ms=test_started_ms)]:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
    released = wait_for(lambda: is_locked(cx_lock) is False and is_locked(ag_lock) is False, timeout=20, step=1)
    # Your own Codex app-server (started before this test, so never killed) adopts the test's thread and keeps
    # its lock: then the power cut can't be simulated for Codex here. A real restart ends that server too.
    own_servers = set(pids_with("app-server")) - set(pids_with("app-server", created_after_ms=test_started_ms))
    codex_adopted = not released and is_locked(cx_lock) is True and bool(own_servers)
    if codex_adopted:
        skip("Codex power cut", f"your Codex app-server (pid {', '.join(map(str, sorted(own_servers)))}, started "
             "before this test) keeps the test thread alive; close your Codex sessions to test this part")
        check("Antigravity lock released after the kill", is_locked(ag_lock) is False, f"agy={is_locked(ag_lock)}")
    else:
        check("locks released after the kill", released, f"codex={is_locked(cx_lock)} agy={is_locked(ag_lock)}")
    env_restart = dict(env, CLAI_REOPEN_FAKE_EPOCH_MS=str(int(time.time() * 1000)))

    # 4. detection ------------------------------------------------------------------------------------
    scans = scan(env_restart, all_=False)
    c1, c2 = find(scans, cx_id, "candidates"), find(scans, ag_id, "candidates")
    for name, c in (("Codex", c1), ("Antigravity", c2)):
        print(f"     {name}: {c and (c['tier'], c['state'], c['cwd'], c['reasons'])}")
    if codex_adopted:
        check("Codex still alive in your app-server is shown as running, not offered",
              bool(c1) and c1["state"] == "running" and not c1["preselect"], str(c1 and c1["state"]))
    else:
        check("Codex offered as tier A (lock left behind)", bool(c1) and c1["tier"] == "A" and c1["preselect"]
              and Path(c1["cwd"]) == cx_dir)
    check("Antigravity offered as tier A (seen live by the snapshot)", bool(c2) and c2["tier"] == "A"
          and c2["preselect"] and Path(c2["cwd"]) == ag_dir)

    # 5. reopen ---------------------------------------------------------------------------------------
    r = app("open", "--no-wsl", cx_id, ag_id, env=env_restart)
    print(r.stdout.strip())
    check("open command succeeded", r.returncode == 0, r.stderr.strip()[-300:])
    # (an adopted Codex thread never let go of its lock, so only Antigravity proves anything then)
    resumed = [ag_lock] if codex_adopted else [cx_lock, ag_lock]
    ok = wait_for(lambda: all(is_locked(p) is True for p in resumed), timeout=120, step=3)
    check("Antigravity resumed (its lock is held again)" if codex_adopted
          else "both sessions resumed (their locks are held again)", ok,
          f"codex={is_locked(cx_lock)} agy={is_locked(ag_lock)}")
    if not ok:  # keep evidence: what do the Windows Terminal tabs show?
        sys.path.insert(0, str(REPO / "tools"))
        from capture_window import capture, find_window

        hwnd = find_window(c2["title"][:20] if c2 else "clai-reopen") or find_window(c1["title"][:20] if c1 else "x")
        if hwnd:
            capture(hwnd, str(OUT / "wt-after-reopen.png"))
            print("screenshot of the terminal:", OUT / "wt-after-reopen.png")
    scans = scan(env_restart)
    tools_checked = (("agy", ag_id),) if codex_adopted else (("codex", cx_id), ("agy", ag_id))
    st = {k: (find(scans, i, "sessions") or {}).get("state") for k, i in tools_checked}
    # "reopened" only means clai-reopen launched it; "running" means the CLI really holds the session again
    check("reported running again", all(v == "running" for v in st.values()), str(st))

    if not args.keep:
        for sid in (cx_id, ag_id):
            for pid in pids_with(sid, created_after_ms=test_started_ms):
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
        print("cleaned up the resumed test sessions (you can close the 'clai-reopen' test tabs)")
    return report()


def report() -> int:
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed"
          + (f", {len(SKIPPED)} part(s) skipped: {', '.join(n for n, _ in SKIPPED)}" if SKIPPED else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
