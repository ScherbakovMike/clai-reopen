"""End-to-end test of `clai-reopen update` with a built program, against a local stand-in for GitHub.

Version A is installed (a portable copy, or the .deb/.rpm package); the stand-in offers version B with the
release files in --assets (see two_versions.py). Then:

  1. A asks the real GitHub (--real-github): its HTTPS works in the built program (certificates)
  2. `update` finds B
  3. a download that doesn't match its published SHA-256 is refused, and A is untouched
  4. `update --install --yes` installs B the way A was installed; the program reports B
  5. (--agent) a running background watcher is restarted into B
  6. the next start removes what the update left behind (the old programs, the download)
  7. `update` finds nothing newer

    python tests/e2e/update/e2e_update.py --kind portable --program ~/apps/clai-reopen/clai-reopen \\
        --version-a 0.2.0 --version-b 0.2.1 --assets e2e/B [--agent] [--real-github]

The deb and rpm kinds install packages: only on a throwaway machine or container (CI does this). It runs
with its own state and settings folders, so a clai-reopen of the machine's user is never touched.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_github import FakeGitHub  # noqa: E402

results: list[tuple[bool, str]] = []


def check(ok, what: str, detail: str = "") -> bool:
    results.append((bool(ok), what))
    print(f"{'PASS' if ok else 'FAIL'} {what}" + (f"  ({detail})" if detail else ""), flush=True)
    return bool(ok)


def wait_for(cond, timeout: float, step: float = 0.5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = cond()
        if v:
            return v
        time.sleep(step)
    return cond()


class Program:
    def __init__(self, path: Path, env: dict[str, str]):
        self.path, self.env = path, env

    def run(self, *args: str, timeout: float = 600, **env) -> subprocess.CompletedProcess:
        r = subprocess.run([str(self.path), *args], capture_output=True, text=True, timeout=timeout,
                           env={**self.env, **env}, stdin=subprocess.DEVNULL)
        print(f"$ clai-reopen {' '.join(args)}  -> exit {r.returncode}\n" + "".join(
            f"  | {line}\n" for line in (r.stdout + r.stderr).splitlines()), end="", flush=True)
        return r

    def version(self) -> str:
        return self.run("--version").stdout.strip()


def package_version(kind: str) -> str:
    cmd = (["dpkg-query", "-W", "-f=${Version}", "clai-reopen"] if kind == "deb"
           else ["rpm", "-q", "--qf", "%{VERSION}", "clai-reopen"])
    return subprocess.run(cmd, capture_output=True, text=True).stdout.strip()


def leftovers(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.name.endswith(".old") or ".old." in p.name
                  or p.name.startswith(".clai-reopen-update"))


def downloads(state: Path, version: str = "") -> list[str]:
    folder = state / "updates"
    return sorted(p.name for p in folder.glob(f"clai-reopen-{version}*")) if folder.exists() else []


def window_info(state: Path) -> dict:
    try:
        return json.loads((state / "window.json").read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def agent_pid(state: Path) -> int:
    return int(window_info(state).get("pid") or 0)


def pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
        return str(pid) in r.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def gui_program(program: Path) -> Path:
    """What starts the background watcher: the windowed exe on Windows, the app bundle's on macOS."""
    if sys.platform == "win32":
        return program.with_name("clai-reopen-gui.exe")
    app = program.with_name("clai-reopen.app") / "Contents" / "MacOS" / "clai-reopen"
    return app if app.exists() else program


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kind", choices=["portable", "deb", "rpm"], required=True)
    ap.add_argument("--program", type=Path, required=True, help="the installed command-line program (version A)")
    ap.add_argument("--version-a", required=True)
    ap.add_argument("--version-b", required=True)
    ap.add_argument("--assets", type=Path, required=True, help="version B's release files")
    ap.add_argument("--agent", action="store_true", help="also check that a running watcher restarts into B")
    ap.add_argument("--real-github", action="store_true", help="also ask the real GitHub once")
    args = ap.parse_args()
    a, b = args.version_a, args.version_b
    program = args.program.resolve() if args.kind == "portable" else args.program
    work = Path(tempfile.mkdtemp(prefix="clai-reopen-e2e-update-"))
    state = work / "state"
    env = {**os.environ, "CLAI_REOPEN_STATE_DIR": str(state), "CLAI_REOPEN_CONFIG_DIR": str(work / "cfg")}
    env.pop("CLAI_REOPEN_UPDATE_API", None)
    prog = Program(program, env)

    check(prog.version() == f"clai-reopen {a}", "version A is installed", prog.version())

    # 1. the real GitHub, over HTTPS from the built program
    if args.real_github:
        r = prog.run("update")
        out = r.stdout + r.stderr
        check("certificate" not in out.lower() and "ssl" not in out.lower(), "HTTPS to GitHub works (certificates)")
        # GitHub allows 60 unauthenticated checks an hour per address, and a CI runner shares its address:
        # update.RATE_LIMITED (not imported: the built program is tested, and this may run without the source)
        limited = "limit on checks from this network is used up" in out
        if limited:
            print("NOTE the real GitHub refused: this network used up its unauthenticated checks; not counted",
                  flush=True)
        check(r.returncode == 0 or limited, "the real GitHub answers", out.strip()[:120])

    files = {p.name: p for p in args.assets.iterdir() if p.is_file() and p.name.startswith(f"clai-reopen-{b}-")}
    print("offering", sorted(files), flush=True)
    with FakeGitHub(b, files) as gh:
        prog.env["CLAI_REOPEN_UPDATE_API"] = gh.api_url
        agent = 0
        if args.agent:
            subprocess.Popen([str(gui_program(program)), "agent", "--background"], env=prog.env, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            agent = wait_for(lambda: agent_pid(state), 60)
            check(agent and pid_alive(agent), "the background watcher (A) runs", str(agent))
            time.sleep(3)

        # 2. found
        r = prog.run("update")
        check(r.returncode == 0 and f"clai-reopen {b} is available (this is {a})" in r.stdout, "update finds B")
        check("update --install" in r.stdout, "... and can install it itself")

        # 3. a wrong checksum: refused, nothing changed
        gh.wrong_digest = True
        r = prog.run("update", "--install", "--yes", "--quiet")
        check(r.returncode == 1 and "checksum" in r.stderr, "a download with the wrong checksum is refused")
        check(prog.version() == f"clai-reopen {a}", "... and A is untouched")
        if args.kind == "portable":
            check(not leftovers(program.parent), "... with nothing left behind", str(leftovers(program.parent)))
        check(not downloads(state), "... and no download kept", str(downloads(state)))
        gh.wrong_digest = False

        # 4. install B
        before = len(gh.requests)
        r = prog.run("update", "--install", "--yes", "--quiet")
        check(r.returncode == 0 and f"clai-reopen {b} is installed." in r.stdout, "update --install installs B")
        check(any(p.startswith("/download/") for p, _ in gh.requests[before:]), "... downloaded from the release")
        check(prog.version() == f"clai-reopen {b}", "the program reports B", prog.version())
        if args.kind != "portable":
            check(package_version(args.kind) == b, f"the {args.kind} package is B", package_version(args.kind))

        # 5. the running watcher restarts into B
        if args.agent:
            check("restarts with the new version" in r.stdout, "the running watcher was asked to restart")
            new = wait_for(lambda: (p := agent_pid(state)) != agent and p and pid_alive(p) and p, 90)
            check(new, "the watcher runs again, as a new process", f"{agent} -> {new}")
            check(not pid_alive(agent), "the old watcher has ended")
            # not the old code in a new process (a launcher reusing the old copy's unpacked files)
            check(window_info(state).get("version") == b, "the new watcher runs B's code",
                  str(window_info(state).get("version")))

        # 6. the next start cleans up
        def cleaned() -> bool:  # any start but --version cleans up; the old watcher may hold its file a moment
            prog.run("autostart", "status")
            return args.kind != "portable" or not leftovers(program.parent)

        if args.kind == "portable":
            check(wait_for(cleaned, 60, step=3), "the old programs are removed at the next start",
                  str(leftovers(program.parent)))
        else:
            cleaned()
        check(not downloads(state, b), "the installed download is removed", str(downloads(state, b)))

        # 7. nothing newer
        r = prog.run("update")
        check(r.returncode == 0 and f"clai-reopen {b} is up to date" in r.stdout, "B is up to date")

        if args.agent:  # end the watcher this test started (the new one, by the pid it wrote)
            pid = agent_pid(state)
            if pid and pid_alive(pid):
                if sys.platform == "win32":
                    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
                else:
                    os.kill(pid, 15)

    shutil.rmtree(work, ignore_errors=True)
    failed = [w for ok, w in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed" + (f"; failed: {failed}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
