"""End-to-end test on macOS (GitHub's macOS runners): Claude Code, Codex and Antigravity sessions.

Nobody can sign in to the real CLIs on a throwaway CI machine, so stand-ins (fake_cli.py, installed as
`claude`, `codex` and `agy` in /usr/local/bin) write the same files and hold the same locks. Everything
macOS-specific is real: process liveness (ps), the boot epoch (sysctl), flock lock tests, the Tk window,
reopening through Terminal.app (osascript) and the LaunchAgent autostart.

  1. start 4 stand-in sessions: 2 Claude (one is closed cleanly later, like /exit), 1 Codex, 1 Antigravity
  2. all reported running with the right tool; the agent heartbeat snapshots them
  3. "power cut": SIGKILL the 3, SIGTERM the 4th; restart simulated with CLAI_REOPEN_FAKE_EPOCH_MS=now
  4. the 3 are offered as tier A in their folders, the closed one is not preselected
  5. screenshots of the window (light and dark)
  6. `clai-reopen open` resumes them in Terminal.app: each stand-in reports the command and folder it ran in
  7. autostart: the LaunchAgent plist is valid and launchd starts the agent from it

Run on a Mac from the repo root:  python tests/e2e/macos/e2e_macos.py
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
OUT = REPO / "tests" / "e2e" / "out"
sys.path.insert(0, str(REPO / "src"))

from clai_reopen.launch.envclean import clean_env  # noqa: E402
from clai_reopen.sysinfo.locks import is_locked  # noqa: E402

HOME = Path.home()
MARKS = HOME / ".fake-cli"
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


def wait_for(pred, timeout, step=1.0):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return pred()


def marker(kind, tool, sid=None):
    """The newest ~/.fake-cli/<kind>/<tool>-<sid>.json, as a dict."""
    files = sorted((MARKS / kind).glob(f"{tool}-{sid or '*'}.json"), key=lambda p: p.stat().st_mtime)
    return json.loads(files[-1].read_text()) if files else None


def screenshot(name):
    path = OUT / name
    r = subprocess.run(["screencapture", "-x", str(path)], capture_output=True, text=True)
    print(f"     screenshot {path.name}: {'ok' if r.returncode == 0 and path.exists() else r.stderr.strip()}")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    state = OUT / "state-macos"
    shutil.rmtree(state, ignore_errors=True)
    shutil.rmtree(MARKS, ignore_errors=True)
    env = dict(clean_env(), CLAI_REOPEN_STATE_DIR=str(state), CLAI_REOPEN_CONFIG_DIR=str(OUT / "config-macos"),
               PYTHONPATH=str(REPO / "src"))
    for tool in ("claude", "codex", "agy"):
        if not check(f"stand-in `{tool}` is on PATH", shutil.which(tool), str(shutil.which(tool))):
            return report()

    # 1. start ----------------------------------------------------------------------------------------
    base = HOME / "e2e"
    dirs = {"claude": base / "claude one", "exit": base / "claude-exit", "codex": base / "cx", "agy": base / "ag 1"}
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    cl_id, ex_id = str(uuid.uuid4()), str(uuid.uuid4())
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
        return report()
    cx_id, ag_id = marker("started", "codex")["sid"], marker("started", "agy")["sid"]
    ids = {"claude": cl_id, "codex": cx_id, "agy": ag_id}
    cx_lock = HOME / ".codex" / "thread-writer-locks" / f"{cx_id}.lock"
    ag_lock = HOME / ".gemini" / "antigravity-cli" / "presence" / f"{ag_id}.lock"
    check("Codex and Antigravity locks are held (flock)", is_locked(cx_lock) and is_locked(ag_lock))

    # 2. running + snapshot ---------------------------------------------------------------------------
    scans = scan(env)
    st = {t: (find(scans, i, "sessions") or {}) for t, i in [*ids.items(), ("exit", ex_id)]}
    check("all 4 reported running (ps liveness for Claude, locks for the others)",
          all(v.get("state") == "running" for v in st.values()), str({t: v.get("state") for t, v in st.items()}))
    check("each carries its tool", all(st[t].get("tool") == t for t in ids), str({t: st[t].get("tool") for t in ids}))
    r = app("snapshot", env=env)
    check("agent heartbeat snapshot", r.returncode == 0, r.stdout.strip())

    # 3. power cut + restart --------------------------------------------------------------------------
    procs["exit"].send_signal(signal.SIGTERM)  # a clean exit: removes its registry entry, like /exit
    for t in ("claude", "codex", "agy"):
        procs[t].kill()
    for p in procs.values():
        p.wait(timeout=10)
    check("locks released after the kill", not is_locked(cx_lock) and not is_locked(ag_lock))
    env_restart = dict(env, CLAI_REOPEN_FAKE_EPOCH_MS=str(int(time.time() * 1000)))

    # 4. detection ------------------------------------------------------------------------------------
    scans = scan(env_restart, all_=False)
    found = {t: find(scans, i, "candidates") for t, i in ids.items()}
    for t, c in found.items():
        print(f"     {t:<7} {c and (c['tier'], c['state'], c['cwd'], c['reasons'])}")
    check("Claude, Codex and Antigravity offered as tier A",
          all(c and c["tier"] == "A" and c["preselect"] for c in found.values()),
          str({t: c and c["tier"] for t, c in found.items()}))
    check("in their original folders", all(c and Path(c["cwd"]) == dirs[t] for t, c in found.items()),
          str({t: c and c["cwd"] for t, c in found.items()}))
    ex = find(scans, ex_id, "candidates")
    check("the cleanly closed session is not preselected", not (ex and ex["preselect"]), str(ex and ex["tier"]))

    # 5. the window -----------------------------------------------------------------------------------
    for theme in ("light", "dark"):
        gui = subprocess.Popen([sys.executable, "-m", "clai_reopen", "gui", "--theme", theme], env=env_restart)
        time.sleep(8)
        alive = gui.poll() is None
        check(f"window opens ({theme})", alive, "" if alive else f"exit code {gui.returncode}")
        screenshot(f"macos-gui-{theme}.png")
        gui.terminate()
        gui.wait(timeout=10)

    # 6. reopen in Terminal.app -----------------------------------------------------------------------
    r = app("open", *ids.values(), env=env_restart, timeout=600)
    print("     " + r.stdout.strip().replace("\n", "\n     "))
    check("open command succeeded", r.returncode == 0 and "ERROR" not in r.stdout, (r.stderr or r.stdout).strip()[-400:])
    ok = wait_for(lambda: all(marker("resumed", t, i) for t, i in ids.items()), timeout=90)
    res = {t: marker("resumed", t, i) for t, i in ids.items()}
    check("all 3 resumed in Terminal.app", ok, str({t: bool(v) for t, v in res.items()}))
    want = {"claude": ["--resume", cl_id], "codex": ["resume", cx_id], "agy": ["--conversation", ag_id]}
    check("with the right resume command", all(v and v["argv"] == want[t] for t, v in res.items()),
          str({t: v and v["argv"] for t, v in res.items()}))
    check("in the original folders", all(v and Path(v["cwd"]) == dirs[t] for t, v in res.items()),
          str({t: v and v["cwd"] for t, v in res.items()}))
    time.sleep(2)
    screenshot("macos-terminal-after-reopen.png")
    scans = scan(env_restart)
    st = {t: (find(scans, i, "sessions") or {}).get("state") for t, i in ids.items()}
    check("reported running again", all(v in ("running", "reopened") for v in st.values()), str(st))

    # 7. autostart ------------------------------------------------------------------------------------
    r = app("autostart", "enable", env=env)
    plist = HOME / "Library" / "LaunchAgents" / "io.github.clai-reopen.agent.plist"
    plist = next(iter((HOME / "Library" / "LaunchAgents").glob("*clai-reopen*.plist")), plist)
    check("autostart enable writes a LaunchAgent", r.returncode == 0 and plist.exists(), r.stdout.strip())
    if plist.exists():
        lint = subprocess.run(["plutil", "-lint", str(plist)], capture_output=True, text=True)
        check("the plist is valid", lint.returncode == 0, lint.stdout.strip())
        label = plistlib.loads(plist.read_bytes())["Label"]
        domain = f"gui/{os.getuid()}"
        subprocess.run(["launchctl", "bootout", f"{domain}/{label}"], capture_output=True)
        boot = subprocess.run(["launchctl", "bootstrap", domain, str(plist)], capture_output=True, text=True)
        running = wait_for(lambda: "state = running" in subprocess.run(
            ["launchctl", "print", f"{domain}/{label}"], capture_output=True, text=True).stdout, timeout=20)
        info = subprocess.run(["launchctl", "print", f"{domain}/{label}"], capture_output=True, text=True).stdout
        check("launchd starts the agent from it", boot.returncode == 0 and running,
              (boot.stderr.strip() or next((ln.strip() for ln in info.splitlines() if "state =" in ln), ""))[:200])
        subprocess.run(["launchctl", "bootout", f"{domain}/{label}"], capture_output=True)
    r = app("autostart", "disable", env=env)
    check("autostart disable removes it", r.returncode == 0 and not plist.exists(), r.stdout.strip())

    print("\n--- doctor ---\n" + app("doctor", env=env_restart).stdout)
    for v in res.values():  # stop the resumed stand-ins
        if v:
            try:
                os.kill(v["pid"], signal.SIGKILL)
            except OSError:
                pass
    return report()


def report() -> int:
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
