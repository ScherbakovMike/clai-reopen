"""End-to-end test of the primary scenario: Windows + WSL sessions at the same time.

  1. start real interactive Claude sessions: 2 on Windows (Windows Terminal tabs) and 3 in a WSL
     test distro (tmux), each with one prompt so a transcript exists
  2. `clai-reopen list --all` must show all 5 running, in one list, under win: and wsl:
  3. simulate a hard restart: kill the Windows test processes, `wsl --terminate` the distro
  4. `clai-reopen list` must offer all 5 as tier A (certainly open)
  5. `clai-reopen open <ids>` must bring all 5 back (one WT window), and a new `list` must show
     them running again

With --agents, a Codex and an Antigravity session in the distro go through the same steps (run
install-agents.sh in the distro and sign in to both first). With --with-hook, the tracking hook is
installed in the distro first.

Run on the Windows host from the repo root (Claude must be logged in on Windows and in the distro):
  .venv\\Scripts\\python tests\\e2e\\wsl\\e2e_wsl.py [--distro claude-reopen-test] [--user tester]
      [--with-hook] [--agents] [--keep]
Your own Claude sessions are never touched: only the processes of the test session ids are killed, and
the distro's sessions run on their own tmux server (tmux -L clai-e2e).
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
OUT = REPO / "tests" / "e2e" / "out"
HERE = Path(__file__).resolve().parent
PROMPT = "Reply with just the word OK and nothing else."
TMUX = ["tmux", "-L", "clai-e2e"]  # the tmux server of start-sessions.sh
CLI_MARKERS = (".claude/projects", ".claude/sessions", ".codex/sessions",
               ".gemini/antigravity-cli/conversation_summaries.db")
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail else ""), flush=True)
    return ok


def to_wsl(p: Path) -> str:
    s = str(p)
    return "/mnt/" + s[0].lower() + s[2:].replace("\\", "/")


def app(*args: str, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "clai_reopen", *args], capture_output=True, text=True,
                          env=env, encoding="utf-8", errors="replace", timeout=300)


def scan(env: dict, all_: bool = True) -> list[dict]:
    res = app("list", "--json", *(["--all"] if all_ else []), env=env)
    if res.returncode != 0:
        raise RuntimeError(res.stderr)
    return json.loads(res.stdout)


def find(scans: list[dict], sid: str, view: str) -> dict | None:
    for s in scans:
        for c in s[view]:
            if c["session_id"] == sid:
                return c
    return None


def windows_registry() -> dict[str, dict]:
    out = {}
    for f in (Path.home() / ".claude" / "sessions").glob("*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            out[d["sessionId"]] = d
        except (OSError, ValueError, KeyError):
            pass
    return out


def wait_for(pred, timeout: float, step: float = 2.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return pred()


def distro_has_cli_data(distro: str) -> bool | None:
    """Does any home (/root, /home/*) in the distro hold Claude Code, Codex or Antigravity data?
    Checked over \\\\wsl.localhost, independently of clai-reopen's own discovery. None: unreadable."""
    root = Path("\\\\wsl.localhost\\" + distro)
    try:
        homes = [root / "root", *[h for h in (root / "home").iterdir() if h.is_dir()]]
        return any((h / m).exists() for h in homes for m in CLI_MARKERS)
    except OSError:
        return None


def transcript_answered(sid: str) -> bool:
    for f in (Path.home() / ".claude" / "projects").glob(f"*/{sid}.jsonl"):
        try:
            return '"type":"assistant"' in f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
    return False


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # screens of the CLIs end up in the log
    ap = argparse.ArgumentParser()
    ap.add_argument("--distro", default="claude-reopen-test")
    ap.add_argument("--user", default="tester")
    ap.add_argument("--with-hook", action="store_true", help="install the tracking hook in the test distro first")
    ap.add_argument("--keep", action="store_true", help="leave the reopened sessions running")
    ap.add_argument("--agents", action="store_true",
                    help="also run Codex and Antigravity sessions in the distro (install-agents.sh + logins first)")
    args = ap.parse_args()

    state = OUT / "state"
    shutil.rmtree(state, ignore_errors=True)
    sys.path.insert(0, str(REPO / "src"))
    from clai_reopen.launch.envclean import clean_env

    # If this test itself runs inside a Claude Code session, test sessions must not inherit its markers
    # (they would stop saving transcripts and not register).
    env = dict(clean_env(), CLAI_REOPEN_STATE_DIR=str(state), CLAI_REOPEN_CONFIG_DIR=str(OUT / "config"),
               PYTHONPATH=str(REPO / "src"), WSL_UTF8="1")
    win_ids = [str(uuid.uuid4()) for _ in range(2)]
    wsl_ids = [str(uuid.uuid4()) for _ in range(3)]
    tmp_dir = f"/tmp/x-{wsl_ids[2][:8]}"
    wsl_dirs = [f"/home/{args.user}/p1", f"/home/{args.user}/p 2", tmp_dir]
    win_dirs = [OUT / "w1", OUT / "w 2"]
    for d in win_dirs:
        d.mkdir(parents=True, exist_ok=True)

    if args.with_hook:
        r = app("hook", "install", "--env", f"wsl:{args.distro}", env=env)
        check("hook installed in the test distro", r.returncode == 0 and "installed" in r.stdout, r.stdout.strip())
    else:  # a previous --with-hook run may have left it installed
        app("hook", "uninstall", "--env", f"wsl:{args.distro}", env=env)
        subprocess.run(["wsl.exe", "-d", args.distro, "-u", args.user, "-e", "sh", "-c", "rm -rf ~/.clai-reopen/events"],
                       capture_output=True)

    # 1. start sessions ------------------------------------------------------------------------
    # A 4th WSL session is closed deliberately with /exit before the "restart": it must not be preselected.
    exited_id = str(uuid.uuid4())
    print("starting 4 WSL sessions (tmux)…", flush=True)
    specs = [f"{sid}={d}" for sid, d in zip(wsl_ids, wsl_dirs, strict=True)] + [f"{exited_id}=/home/{args.user}/p4"]
    r = subprocess.run(["wsl.exe", "-d", args.distro, "-u", args.user, "-e", "bash",
                        to_wsl(HERE / "start-sessions.sh"), *specs], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=400, env=env)
    if not check("WSL sessions started and answered", "ALL_STARTED" in r.stdout, r.stderr.strip()[-400:]):
        return report()
    subprocess.run(["wsl.exe", "-d", args.distro, "-u", args.user, "-e", *TMUX, "send-keys", "-t", "cr4", "/exit",
                    "Enter"], capture_output=True)
    time.sleep(1)
    subprocess.run(["wsl.exe", "-d", args.distro, "-u", args.user, "-e", *TMUX, "send-keys", "-t", "cr4", "Enter"],
                   capture_output=True)  # the slash-command menu may need a second Enter
    time.sleep(6)

    agent_ids: list[str] = []
    if args.agents:
        print("starting Codex and Antigravity sessions in WSL (tmux)…", flush=True)
        r = subprocess.run(["wsl.exe", "-d", args.distro, "-u", args.user, "-e", "bash",
                            to_wsl(HERE / "start-agent-sessions.sh"), f"/home/{args.user}/cx1",
                            f"/home/{args.user}/ag 1"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=400, env=env)
        ids = dict(re.findall(r"(CODEX_ID|AGY_ID)=(\S+)", r.stdout))
        if not check("Codex and Antigravity sessions started in WSL",
                     "AGENTS_STARTED" in r.stdout and len(ids) == 2, (r.stdout + r.stderr).strip()[-600:]):
            return report()
        agent_ids = [ids["CODEX_ID"], ids["AGY_ID"]]
    all_wsl = wsl_ids + agent_ids
    n_all = len(win_ids) + len(all_wsl)

    print("starting 2 Windows sessions (Windows Terminal)…", flush=True)
    wt = [shutil.which("wt.exe") or "wt.exe", "-w", "clai-reopen-e2e"]
    for i, (sid, d) in enumerate(zip(win_ids, win_dirs, strict=True)):
        if i:
            wt.append(";")
        wt += ["nt", "--title", f"e2e {i + 1}", "-d", str(d), "pwsh", "-NoExit", "-Command", "claude",
               "--session-id", sid, f"'{PROMPT}'"]
    subprocess.Popen(wt, env=env)
    ok = wait_for(lambda: all(s in windows_registry() for s in win_ids) and all(transcript_answered(s) for s in win_ids),
                  timeout=150)
    if not check("Windows sessions started and answered", ok):
        return report()

    # 2. everything is running, in one list --------------------------------------------------
    scans = scan(env)
    env_ids = [s["env_id"] for s in scans]
    check("one scan covers Windows and the WSL distro",
          any(e.startswith("win:") for e in env_ids) and f"wsl:{args.distro}:{args.user}" in env_ids, str(env_ids))
    # Of the running distros (reading a stopped one over \\wsl.localhost would start it, and clai-reopen
    # deliberately leaves distros it found without CLI data alone for a while), exactly those with some
    # CLI's data are listed. The test distro is running, so this always checks at least one.
    from clai_reopen.config import DEFAULTS
    from clai_reopen.sources.wsl import decode_wsl_output

    listed = subprocess.run(["wsl.exe", "-l", "--running", "-q"], capture_output=True, env=env)
    excluded = [x.lower() for x in DEFAULTS["wsl"]["exclude"]]
    running = [d.strip() for d in decode_wsl_output(listed.stdout).splitlines() if d.strip()]
    has_data = {d: distro_has_cli_data(d) for d in running
                if not any(fnmatch.fnmatch(d.lower(), x) for x in excluded)}
    scanned = {e.split(":")[1] for e in env_ids if e.startswith("wsl:")}
    expected = {d for d, v in has_data.items() if v}
    check("of the running distros, exactly those with CLI data are listed",
          args.distro in has_data and None not in has_data.values() and scanned & set(has_data) == expected,
          f"listed {sorted(scanned)}, running with CLI data {sorted(expected)}, running {has_data}")
    states = {sid: (find(scans, sid, "sessions") or {}).get("state") for sid in win_ids + all_wsl}
    check(f"all {n_all} test sessions are reported running", all(v == "running" for v in states.values()), str(states))
    if agent_ids:
        tools_seen = {sid[:8]: (find(scans, sid, "sessions") or {}).get("tool") for sid in agent_ids}
        check("WSL Codex/Antigravity sessions carry their tool", list(tools_seen.values()) == ["codex", "agy"],
              str(tools_seen))
    ex = find(scans, exited_id, "sessions") or {}
    check("the /exit-ed session is not running", ex.get("state") not in (None, "running"), str(ex.get("state")))
    if agent_ids:
        # the login agent's heartbeat: Antigravity never deletes its presence locks, so after the restart
        # only this snapshot tells which of its conversations were open
        r = app("snapshot", env=env)
        check("agent heartbeat snapshot", r.returncode == 0, r.stdout.strip())

    # 3. simulated hard restart ----------------------------------------------------------------
    reg = windows_registry()
    for sid in win_ids:
        subprocess.run(["taskkill", "/F", "/PID", str(reg[sid]["pid"])], capture_output=True)
    subprocess.run(["wsl.exe", "--terminate", args.distro], capture_output=True)
    time.sleep(2)

    # 4. detection -----------------------------------------------------------------------------
    scans = scan(env, all_=False)
    found = {sid: find(scans, sid, "candidates") for sid in win_ids + all_wsl}
    detail = {sid[:8]: (c or {}).get("tier", "-") + "/" + (c or {}).get("state", "missing") for sid, c in found.items()}
    check(f"all {n_all} offered as tier A after the restart",
          all(c and c["tier"] == "A" and c["state"] == "interrupted" and c["preselect"] for c in found.values()), str(detail))
    for sid, c in found.items():
        if c:
            print(f"     {sid[:8]} {c['env_id']:<32} {c['cwd']:<40} {c['reasons']}")
    ex = find(scans, exited_id, "candidates")
    print(f"     /exit-ed session: {ex and (ex['tier'], ex['state'], ex['reasons'])}")
    check("the /exit-ed session is not preselected", not (ex and ex["preselect"]), str(ex and ex["state"]))
    if args.with_hook:
        check("the hook marks the /exit-ed session as closed by the user", bool(ex) and ex["state"] == "closed",
              str(ex and ex["reasons"]))
    if args.with_hook:
        wsl_reasons = " ".join(" ".join((found[s] or {}).get("reasons", [])) for s in wsl_ids)
        check("tracking hook evidence is used", "tracking hook" in wsl_reasons, wsl_reasons[:200])

    # 5. reopen --------------------------------------------------------------------------------
    r = app("open", *win_ids, *all_wsl, env=env)
    print(r.stdout.strip())
    check("open command succeeded", r.returncode == 0, r.stderr.strip()[-300:])

    def all_running():
        sc = scan(env)
        st = {sid: (find(sc, sid, "sessions") or {}).get("state") for sid in win_ids + all_wsl}
        all_running.last = st
        return all(v == "running" for v in st.values())

    all_running.last = {}
    ok = wait_for(all_running, timeout=180, step=5)
    check(f"all {n_all} sessions are running again after reopen", ok, str(all_running.last))
    sc = scan(env, all_=False)
    offered = [sid for sid in win_ids + all_wsl if (find(sc, sid, "candidates") or {}).get("state") == "interrupted"]
    check("reopened sessions are no longer offered", not offered, str(offered))
    reg = windows_registry()
    check("Windows sessions resumed in their original folders",
          all(Path(reg.get(s, {}).get("cwd", "")) == d for s, d in zip(win_ids, win_dirs, strict=True)),
          str({s[:8]: reg.get(s, {}).get("cwd") for s in win_ids}))

    if not args.keep:
        for sid in win_ids:
            if sid in reg:
                subprocess.run(["taskkill", "/F", "/PID", str(reg[sid]["pid"])], capture_output=True)
        subprocess.run(["wsl.exe", "--terminate", args.distro], capture_output=True)
        print("cleaned up (test sessions stopped; you can close the 'clai-reopen' test tabs)")
    return report()


def report() -> int:
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
