"""End-to-end test on macOS (GitHub's macOS runners): Claude Code, Codex and Antigravity sessions.

Two modes:
  (default)  stand-ins: fake_cli.py, installed as `claude`, `codex` and `agy`, writes the same files and
             holds the same locks as the real CLIs. Needs no sign-in, so it runs on every push.
  --real     the real CLIs, signed in by restore_logins.py (repository secrets), driven in tmux by the
             same scripts as the WSL test. Run by hand (workflow_dispatch).

Everything macOS-specific is real in both: process liveness (ps), the boot epoch (sysctl), flock lock
tests, the Tk window, reopening through Terminal.app (osascript) and the LaunchAgent autostart.

  1. start 4 sessions: 2 Claude (one is then closed cleanly, like /exit), 1 Codex, 1 Antigravity
  2. the 3 open ones are reported running with the right tool; the agent heartbeat snapshots them
  3. "power cut": SIGKILL them (and Codex's background app-server); restart simulated with
     CLAI_REOPEN_FAKE_EPOCH_MS=now
  4. the 3 are offered as tier A in their folders, the closed one is not preselected
  5. screenshots of the window (light and dark)
  6. `clai-reopen open` resumes them in Terminal.app and they run again
  7. autostart: the LaunchAgent plist is valid and launchd starts the agent from it

Run from the repo root:  python tests/e2e/macos/e2e_macos.py [--real]

Only on a throwaway Mac (CI does this): the test SIGKILLs every codex/agy process, writes into the real
~/.claude, ~/.codex and ~/.gemini, and enables, starts and then removes the clai-reopen LaunchAgent. It
refuses to run unless $CI is set or --i-know-this-is-a-throwaway-mac is given. Its tmux sessions live on
their own server (tmux -L clai-e2e), shared with the scripts in tests/e2e/wsl.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
OUT = REPO / "tests" / "e2e" / "out"
WSL_SCRIPTS = REPO / "tests" / "e2e" / "wsl"
sys.path.insert(0, str(REPO / "src"))

from clai_reopen.launch.envclean import clean_env  # noqa: E402
from clai_reopen.sysinfo.locks import is_locked  # noqa: E402

HOME = Path.home()
MARKS = HOME / ".fake-cli"
AGY_DIR = HOME / ".gemini" / "antigravity-cli"
TMUX = ["tmux", "-L", "clai-e2e"]  # the test's own tmux server (see start-sessions.sh)
RESULTS: list[tuple[str, bool, str]] = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail else ""), flush=True)
    return ok


def app(*args, env, timeout=300):
    return subprocess.run([sys.executable, "-m", "clai_reopen", *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=env, timeout=timeout)


def scan(env, all_=True):
    r = app("list", "--json", *(["--all"] if all_ else []), env=env)
    if r.returncode:
        raise RuntimeError(r.stderr)
    return json.loads(r.stdout)


def find(scans, sid, view):
    for s in scans:
        for c in s[view]:
            if c["session_id"] == sid:
                return c
    return None


def states(env, ids):
    scans = scan(env)
    return {t: (find(scans, i, "sessions") or {}).get("state") for t, i in ids.items()}


def wait_for(pred, timeout, step=1.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return pred()


def marker(kind, tool, sid=None):
    """The newest ~/.fake-cli/<kind>/<tool>-<sid>.json of the stand-ins, as a dict."""
    files = sorted((MARKS / kind).glob(f"{tool}-{sid or '*'}.json"), key=lambda p: p.stat().st_mtime)
    return json.loads(files[-1].read_text()) if files else None


def screenshot(name):
    path = OUT / name
    r = subprocess.run(["screencapture", "-x", str(path)], capture_output=True, text=True)
    print(f"     screenshot {path.name}: {'ok' if r.returncode == 0 and path.exists() else r.stderr.strip()}")


def stop(proc, what):
    """Ends a window this test started: SIGTERM, then SIGKILL if it hasn't gone in 30 s (a busy runner once
    took longer than 10 s, and the test died there instead of reporting)."""
    if proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        print(f"     {what} still running 30 s after SIGTERM: killing it")
        proc.kill()
        proc.wait(timeout=30)


def pgrep(pattern):
    r = subprocess.run(["pgrep", "-f", pattern], capture_output=True, text=True)
    return [int(x) for x in r.stdout.split() if x.isdigit() and int(x) != os.getpid()]


# -- starting and stopping sessions --------------------------------------------------------------------
def start_stand_ins(dirs, cl_id, ex_id):
    logs = open(OUT / "macos-stand-ins.log", "w")

    def start(argv, cwd):
        return subprocess.Popen(argv, cwd=cwd, stdout=logs, stderr=subprocess.STDOUT, env=clean_env())

    procs = {
        "claude": start(["claude", "--session-id", cl_id], dirs["claude"]),
        "exit": start(["claude", "--session-id", ex_id], dirs["exit"]),
        "codex": start(["codex", "Reply with just the word OK"], dirs["codex"]),
        "agy": start(["agy", "-i", "Reply with just the word OK"], dirs["agy"]),
    }
    ok = wait_for(lambda: all(marker("started", t) for t in ("claude", "codex", "agy"))
                  and len(list((MARKS / "started").glob("claude-*.json"))) == 2, timeout=30)
    if not check("4 stand-in sessions started", ok):
        return None
    procs["exit"].send_signal(signal.SIGTERM)  # a clean exit removes its registry entry, like /exit
    procs["exit"].wait(timeout=10)
    return procs, marker("started", "codex")["sid"], marker("started", "agy")["sid"]


def start_real(dirs, cl_id, ex_id):
    env = clean_env()
    r = subprocess.run(["bash", str(WSL_SCRIPTS / "start-sessions.sh"), f"{cl_id}={dirs['claude']}",
                        f"{ex_id}={dirs['exit']}"], capture_output=True, text=True, timeout=300, env=env)
    if not check("2 Claude sessions started and answered", "ALL_STARTED" in r.stdout,
                 (r.stderr or "").strip()[-800:]):
        return None
    for keys in (["/exit", "Enter"], ["Enter"]):  # the slash-command menu may need a second Enter
        subprocess.run([*TMUX, "send-keys", "-t", "cr2", *keys])
        time.sleep(2)
    r = subprocess.run(["bash", str(WSL_SCRIPTS / "start-agent-sessions.sh"), str(dirs["codex"]), str(dirs["agy"])],
                       capture_output=True, text=True, timeout=400, env=env)
    ids = dict(re.findall(r"(CODEX_ID|AGY_ID)=(\S+)", r.stdout))
    if not check("Codex and Antigravity sessions started and answered", "AGENTS_STARTED" in r.stdout and len(ids) == 2,
                 (r.stdout + r.stderr).strip()[-1500:]):
        return None
    wait_for(lambda: not any(json.loads(f.read_text()).get("sessionId") == ex_id
                             for f in (HOME / ".claude" / "sessions").glob("*.json")), timeout=20)
    return None, ids["CODEX_ID"], ids["AGY_ID"]


def power_cut(real, procs, cl_id):
    if not real:
        for t in ("claude", "codex", "agy"):
            procs[t].kill()
            procs[t].wait(timeout=10)
        return
    pids = []
    for f in (HOME / ".claude" / "sessions").glob("*.json"):
        d = json.loads(f.read_text())
        if d.get("sessionId") == cl_id:
            pids.append(int(d["pid"]))
    # Codex's background app-server too: a reboot ends it, and it would keep the thread (and lock) alive
    pids += pgrep("codex") + pgrep(r"(^|/)agy( |$)")
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    subprocess.run([*TMUX, "kill-server"], capture_output=True)  # only the test's tmux server


def agy_diagnostics(cid: str) -> None:
    """Why has an Antigravity conversation no folder? Shows no titles or prompts."""
    print("     --- Antigravity diagnostics ---")
    db = AGY_DIR / "conversation_summaries.db"
    try:
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=2)
        try:
            cols = {r[1] for r in con.execute("pragma table_info(conversation_summaries)")}
            want = [c for c in ("workspace_uris", "status", "source", "step_count") if c in cols]
            row = con.execute(f"select {', '.join(want)} from conversation_summaries where conversation_id=?",
                              (cid,)).fetchone() if want else None
            print(f"     db row of {cid}: {dict(zip(want, row, strict=True)) if row else None}")
            print(f"     db columns: {sorted(cols)}")
        finally:
            con.close()
    except sqlite3.Error as exc:
        print(f"     {db}: {exc}")
    try:
        lines = (AGY_DIR / "history.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()[-3:]
        for line in lines:
            try:
                rec = json.loads(line)
            except ValueError:
                print("     history.jsonl line: (not JSON)")
                continue
            if isinstance(rec, dict):
                print(f"     history.jsonl line: keys={sorted(rec)} workspace={rec.get('workspace')!r}")
    except OSError as exc:
        print(f"     history.jsonl: {exc}")
    for d in (AGY_DIR, AGY_DIR / "conversations"):
        try:
            names = sorted(p.name for p in d.iterdir())
        except OSError as exc:
            print(f"     {d}: {exc}")
            continue
        print(f"     {d}/ ({len(names)}): {names[:60]}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--real", action="store_true", help="the real, signed-in CLIs instead of the stand-ins")
    ap.add_argument("--i-know-this-is-a-throwaway-mac", action="store_true", dest="throwaway",
                    help="run outside CI: kills codex/agy processes, changes ~/.claude, ~/.codex, ~/.gemini and "
                         "the clai-reopen LaunchAgent")
    args = ap.parse_args()
    if not os.environ.get("CI") and not args.throwaway:
        print("refusing to run outside CI: this test kills every codex/agy process, writes into ~/.claude, "
              "~/.codex and ~/.gemini, and removes the clai-reopen LaunchAgent.", file=sys.stderr)
        print("On a throwaway Mac, pass --i-know-this-is-a-throwaway-mac.", file=sys.stderr)
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    state = OUT / "state-macos"
    shutil.rmtree(state, ignore_errors=True)
    shutil.rmtree(MARKS, ignore_errors=True)
    env = dict(clean_env(), CLAI_REOPEN_STATE_DIR=str(state), CLAI_REOPEN_CONFIG_DIR=str(OUT / "config-macos"),
               PYTHONPATH=str(REPO / "src"))
    what = "real" if args.real else "stand-in"
    for tool in ("claude", "codex", "agy"):
        if not check(f"{what} `{tool}` is on PATH", shutil.which(tool), str(shutil.which(tool))):
            return report()

    # 1. start ----------------------------------------------------------------------------------------
    base = HOME / "e2e"
    dirs = {"claude": base / "claude one", "exit": base / "claude-exit", "codex": base / "cx", "agy": base / "ag 1"}
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    cl_id, ex_id = str(uuid.uuid4()), str(uuid.uuid4())
    started = (start_real if args.real else start_stand_ins)(dirs, cl_id, ex_id)
    if not started:
        return report()
    procs, cx_id, ag_id = started
    ids = {"claude": cl_id, "codex": cx_id, "agy": ag_id}
    cx_lock = HOME / ".codex" / "thread-writer-locks" / f"{cx_id}.lock"
    ag_lock = AGY_DIR / "presence" / f"{ag_id}.lock"
    check("Codex and Antigravity locks are held (flock)", is_locked(cx_lock) and is_locked(ag_lock))

    # 2. running + snapshot ---------------------------------------------------------------------------
    scans = scan(env)
    st = {t: (find(scans, i, "sessions") or {}) for t, i in ids.items()}
    check("the 3 open sessions are reported running (ps for Claude, locks for the others)",
          all(v.get("state") == "running" for v in st.values()), str({t: v.get("state") for t, v in st.items()}))
    check("each carries its tool", all(st[t].get("tool") == t for t in ids), str({t: st[t].get("tool") for t in ids}))
    ex = find(scans, ex_id, "sessions") or {}
    check("the cleanly closed session is not running", ex.get("state") not in (None, "running"), str(ex.get("state")))
    r = app("snapshot", env=env)
    check("agent heartbeat snapshot", r.returncode == 0, r.stdout.strip())

    # 3. power cut + restart --------------------------------------------------------------------------
    power_cut(args.real, procs, cl_id)
    # is_locked() is None when the file is missing or unreadable: that is not "released"
    ok = wait_for(lambda: is_locked(cx_lock) is False and is_locked(ag_lock) is False, timeout=20)
    check("locks released after the kill", ok, "" if ok else f"codex={is_locked(cx_lock)} agy={is_locked(ag_lock)}")
    env_restart = dict(env, CLAI_REOPEN_FAKE_EPOCH_MS=str(int(time.time() * 1000)))

    # 4. detection ------------------------------------------------------------------------------------
    scans = scan(env_restart, all_=False)
    found = {t: find(scans, i, "candidates") for t, i in ids.items()}
    for t, c in found.items():
        print(f"     {t:<7} {c and (c['tier'], c['state'], c['title'], c['cwd'], c['reasons'])}")
    check("Claude, Codex and Antigravity offered as tier A",
          all(c and c["tier"] == "A" and c["preselect"] for c in found.values()),
          str({t: c and c["tier"] for t, c in found.items()}))
    in_place = {t: bool(c and c["cwd"] and Path(c["cwd"]) == dirs[t]) for t, c in found.items()}
    check("in their original folders", all(in_place.values()), str({t: c and c["cwd"] for t, c in found.items()}))
    if not in_place["agy"]:
        agy_diagnostics(ag_id)
    ex = find(scans, ex_id, "candidates")
    check("the cleanly closed session is not preselected", not (ex and ex["preselect"]), str(ex and ex["tier"]))

    # 5. the window -----------------------------------------------------------------------------------
    for theme in ("light", "dark"):
        gui = subprocess.Popen([sys.executable, "-m", "clai_reopen", "gui", "--theme", theme], env=env_restart)
        time.sleep(8)
        alive = gui.poll() is None
        check(f"window opens ({theme})", alive, "" if alive else f"exit code {gui.returncode}")
        screenshot(f"macos-{what}-gui-{theme}.png")  # the menu bar shows the tray icon too
        if theme == "light" and alive:
            # a second launch brings the running window forward instead of opening another one
            second = subprocess.Popen([sys.executable, "-m", "clai_reopen", "gui"], env=env_restart)
            try:
                rc = second.wait(timeout=30)  # a window of its own would keep it running
            except subprocess.TimeoutExpired:
                stop(second, "the second launch")
                rc = None
            check("a second launch hands over to the open window", rc == 0 and gui.poll() is None, f"exit {rc}")
        stop(gui, f"the {theme} window")

    # 6. reopen in Terminal.app -----------------------------------------------------------------------
    r = app("open", *ids.values(), env=env_restart, timeout=600)
    print("     " + r.stdout.strip().replace("\n", "\n     "))
    check("open command succeeded", r.returncode == 0 and "ERROR" not in r.stdout, (r.stderr or r.stdout).strip()[-400:])
    if not args.real:
        ok = wait_for(lambda: all(marker("resumed", t, i) for t, i in ids.items()), timeout=90)
        res = {t: marker("resumed", t, i) for t, i in ids.items()}
        check("all 3 resumed in Terminal.app", ok, str({t: bool(v) for t, v in res.items()}))
        want = {"claude": ["--resume", cl_id], "codex": ["resume", cx_id], "agy": ["--conversation", ag_id]}
        check("with the right resume command", all(v and v["argv"] == want[t] for t, v in res.items()),
              str({t: v and v["argv"] for t, v in res.items()}))
        check("in the original folders", all(v and Path(v["cwd"]) == dirs[t] for t, v in res.items()),
              str({t: v and v["cwd"] for t, v in res.items()}))
    last = {}

    def all_running():
        last.update(states(env_restart, ids))
        return all(v == "running" for v in last.values())

    ok = wait_for(all_running, timeout=150, step=5)
    screenshot(f"macos-{what}-terminal-after-reopen.png")
    check("all 3 running again after the reopen", ok, str(last))

    # 7. autostart ------------------------------------------------------------------------------------
    r = app("autostart", "enable", env=env)
    plist = HOME / "Library" / "LaunchAgents" / "io.github.clai-reopen.agent.plist"
    check("autostart enable writes a LaunchAgent", r.returncode == 0 and plist.exists(), r.stdout.strip())
    if plist.exists():
        lint = subprocess.run(["plutil", "-lint", str(plist)], capture_output=True, text=True)
        check("the plist is valid", lint.returncode == 0, lint.stdout.strip())
        label = plistlib.loads(plist.read_bytes())["Label"]
        target = f"gui/{os.getuid()}/{label}"
        subprocess.run(["launchctl", "bootout", target], capture_output=True)
        boot = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)], capture_output=True, text=True)
        running = wait_for(lambda: "state = running" in subprocess.run(
            ["launchctl", "print", target], capture_output=True, text=True).stdout, timeout=20)
        info = subprocess.run(["launchctl", "print", target], capture_output=True, text=True).stdout
        check("launchd starts the agent from it", boot.returncode == 0 and running,
              (boot.stderr.strip() or next((ln.strip() for ln in info.splitlines() if "state =" in ln), ""))[:200])
        subprocess.run(["launchctl", "bootout", target], capture_output=True)
    r = app("autostart", "disable", env=env)
    check("autostart disable removes it", r.returncode == 0 and not plist.exists(), r.stdout.strip())

    print("\n--- doctor ---\n" + app("doctor", env=env_restart).stdout)
    return report()


def report() -> int:
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
