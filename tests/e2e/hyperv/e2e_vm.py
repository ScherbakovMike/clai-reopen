"""End-to-end test on a real Linux desktop (the Hyper-V VM made by New-TestVM.ps1).

  1. copy the working tree into the VM, `pipx install` it, enable login autostart
  2. start 3 interactive Claude sessions (tmux), each with one prompt
  3. let the agent snapshot them, then restart the VM: --mode hard (Restart-VM -Force, like a power
     cut) or --mode graceful (sudo reboot, processes get SIGTERM/SIGHUP)
  4. after the automatic desktop login, the autostart window must appear with the 3 sessions
     pre-checked; Ctrl+Enter in the window must reopen them in gnome-terminal
  5. `clai-reopen list --all` must show all 3 running again

Screenshots before/after are saved to tests/e2e/hyperv/out/. Claude must be logged in inside the
VM (run `--login` once to open an SSH terminal for that).
  .venv\\Scripts\\python tests\\e2e\\hyperv\\e2e_vm.py [--mode hard|graceful] [--login] [--skip-provision]
"""

from __future__ import annotations

import argparse
import io
import json
import shlex
import subprocess
import sys
import tarfile
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
OUT = HERE / "out"
KNOWN_HOSTS = OUT / "known_hosts"  # see distro_vm.KNOWN_HOSTS
RESULTS: list[tuple[str, bool, str]] = []
GUI_ENV = "export DISPLAY=:0 XAUTHORITY=/run/user/$(id -u)/gdm/Xauthority DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u)/bus;"


def check(name, ok, detail=""):
    RESULTS.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -- {detail}" if detail else ""), flush=True)
    return ok


class VM:
    def __init__(self):
        info = json.loads((OUT / "vm.json").read_text(encoding="utf-8-sig"))
        self.name, self.ip, self.key = info["name"], info["ip"], info["key"]

    def refresh_ip(self):
        # @(...): with a single match PowerShell returns a string, and $ips[0] would be its first character
        ps = (f"$ips=@((Get-VMNetworkAdapter -VMName '{self.name}').IPAddresses | ? {{ $_ -match '^\\d+\\.\\d+\\.\\d+\\.\\d+$' }});"
              f" if($ips.Count){{$ips[0]}}")
        r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], capture_output=True, text=True)
        ip = r.stdout.strip()
        if ip:
            self.ip = ip

    def base(self, tty=False):
        return ["ssh", "-i", self.key, "-o", "StrictHostKeyChecking=no", "-o", f"UserKnownHostsFile={KNOWN_HOSTS}",
                "-o", "ConnectTimeout=8", "-o", "LogLevel=ERROR", *(["-t"] if tty else ["-o", "BatchMode=yes"]),
                f"tester@{self.ip}"]

    def sh(self, cmd: str, timeout=300, check_rc=False) -> subprocess.CompletedProcess:
        r = subprocess.run([*self.base(), cmd], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
        if check_rc and r.returncode != 0:
            raise RuntimeError(f"{cmd!r} failed: {r.stderr.strip()[-500:]}")
        return r

    def put(self, local: Path, remote: str):
        subprocess.run(["scp", "-q", "-i", self.key, "-o", "StrictHostKeyChecking=no", "-o", f"UserKnownHostsFile={KNOWN_HOSTS}",
                        "-o", "LogLevel=ERROR", str(local), f"tester@{self.ip}:{remote}"], check=True, timeout=120)

    def get(self, remote: str, local: Path):
        subprocess.run(["scp", "-q", "-i", self.key, "-o", "StrictHostKeyChecking=no", "-o", f"UserKnownHostsFile={KNOWN_HOSTS}",
                        "-o", "LogLevel=ERROR", f"tester@{self.ip}:{remote}", str(local)], timeout=120)

    def wait_ssh(self, timeout=420) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            self.refresh_ip()
            try:
                if self.sh("echo up", timeout=15).stdout.strip() == "up":
                    return True
            except subprocess.TimeoutExpired:
                pass
            time.sleep(5)
        return False

    def screenshot(self, name: str) -> Path:
        self.sh(GUI_ENV + " import -window root /tmp/shot.png", timeout=60)
        p = OUT / f"{name}.png"
        self.get("/tmp/shot.png", p)
        return p

    def app_json(self, *args) -> list[dict]:
        r = self.sh(f"export PATH=$HOME/.local/bin:$PATH; clai-reopen list --json {' '.join(args)}", timeout=120)
        return json.loads(r.stdout)


def _normalize(ti: tarfile.TarInfo) -> tarfile.TarInfo | None:
    if "__pycache__" in ti.name or ti.name.endswith(".egg-info"):
        return None
    # Windows file modes don't map to POSIX: make the tree writable/readable for the VM user.
    ti.mode = 0o755 if ti.isdir() else 0o644
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    return ti


def source_tarball() -> Path:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for rel in ("pyproject.toml", "README.md", "src"):
            tar.add(REPO / rel, arcname=rel, filter=_normalize)
    p = OUT / "clai-reopen-src.tgz"
    p.write_bytes(buf.getvalue())
    return p


def find(scans, sid, view):
    for s in scans:
        for c in s[view]:
            if c["session_id"] == sid:
                return c
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["hard", "graceful"], default="hard")
    ap.add_argument("--login", action="store_true", help="open an SSH terminal to log Claude in, then exit")
    ap.add_argument("--skip-provision", action="store_true")
    args = ap.parse_args()
    vm = VM()
    if not check("VM reachable over SSH", vm.wait_ssh(60), vm.ip):
        return report()

    if not args.skip_provision:
        vm.put(source_tarball(), "clai-reopen-src.tgz")
        vm.put(HERE / "provision.sh", "provision.sh")
        r = vm.sh("bash provision.sh", timeout=600)
        if not check("app installed in the VM, autostart enabled", "PROVISIONED" in r.stdout, (r.stdout + r.stderr)[-400:]):
            return report()

    if args.login:
        subprocess.Popen(["wt.exe", "-w", "clai-reopen-login", "nt", "--title", "Claude login - Hyper-V VM",
                          *vm.base(tty=True), "bash -lic claude"])
        print("Log in to Claude in the new terminal tab, then rerun without --login.")
        return 0
    logged_in = vm.sh("test -s ~/.claude/.credentials.json && echo yes").stdout.strip() == "yes"
    if not check("Claude is logged in inside the VM", logged_in, "run with --login first" if not logged_in else ""):
        return report()

    # 2. sessions ------------------------------------------------------------------------------------
    ids = [str(uuid.uuid4()) for _ in range(3)]
    dirs = ["/home/tester/v1", "/home/tester/v 2", "/home/tester/v3"]
    vm.put(REPO / "tests" / "e2e" / "wsl" / "start-sessions.sh", "start-sessions.sh")
    specs = " ".join(shlex.quote(f"{s}={d}") for s, d in zip(ids, dirs, strict=True))
    r = vm.sh(f"bash start-sessions.sh {specs}", timeout=400)
    if not check("3 sessions started and answered", "ALL_STARTED" in r.stdout, r.stderr[-300:]):
        return report()
    scans = vm.app_json("--all")
    check("all 3 reported running", all((find(scans, s, "sessions") or {}).get("state") == "running" for s in ids))
    print("waiting 75 s so the resident agent snapshots the live sessions…", flush=True)
    time.sleep(75)
    vm.screenshot("before-restart")

    # 3. restart -------------------------------------------------------------------------------------
    if args.mode == "hard":
        subprocess.run(["powershell.exe", "-NoProfile", "-Command", f"Restart-VM -Name '{vm.name}' -Force"], check=True)
    else:
        vm.sh("sudo systemctl reboot", timeout=30)
    time.sleep(20)
    if not check(f"VM back after {args.mode} restart", vm.wait_ssh()):
        return report()

    # 4. autostart window ----------------------------------------------------------------------------
    win = ""
    end = time.time() + 180
    while time.time() < end and not win:
        time.sleep(5)
        win = vm.sh(GUI_ENV + " xdotool search --name '^clai-reopen' 2>/dev/null | head -1").stdout.strip()
    shot = vm.screenshot(f"autostart-{args.mode}")
    log = vm.sh("tail -n 20 ~/.local/state/clai-reopen/clai-reopen.log").stdout
    check("autostart window appeared after login", bool(win), f"screenshot: {shot}")
    print("app log:\n" + log)

    scans = vm.app_json()
    found = {s: find(scans, s, "candidates") for s in ids}
    check("all 3 offered as interrupted (tier A/B, preselected)",
          all(c and c["state"] == "interrupted" and c["preselect"] for c in found.values()),
          str({s[:8]: (c or {}).get("tier") for s, c in found.items()}))
    for s, c in found.items():
        if c:
            print(f"     {s[:8]} tier {c['tier']} {c['cwd']}: {c['reasons']}")

    # 5. reopen via the window -----------------------------------------------------------------------
    if win:
        vm.sh(GUI_ENV + f" xdotool windowactivate --sync {win} key --clearmodifiers ctrl+Return", timeout=30)
    # Claude registers a resumed session only once it has fully started; in this VM that took ~2.5 min.
    ok = False
    end = time.time() + 300
    states = {}
    while time.time() < end:
        time.sleep(6)
        scans = vm.app_json("--all")
        states = {s[:8]: (find(scans, s, "sessions") or {}).get("state") for s in ids}
        if all(v == "running" for v in states.values()):
            ok = True
            break
    check("Ctrl+Enter in the window reopened all 3 (running again)", ok, str(states))
    vm.screenshot(f"reopened-{args.mode}")
    return report()


def report() -> int:
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
