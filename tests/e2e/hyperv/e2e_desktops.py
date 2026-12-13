"""clai-reopen's Linux packages in real desktops: Hyper-V VMs made by distro_vm.py (and New-TestVM.ps1).

    .venv\\Scripts\\python tests\\e2e\\hyperv\\e2e_desktops.py VM STEP [args]

Steps, in order (each prints PASS/FAIL lines and saves screenshots to out/<VM>/):
  prepare      copy the packages (out/pkgs/A, out/pkgs/B from CI's linux-update-packages), the helpers and the
               stand-in CLI into the VM
  install      install A with the distribution's package manager
  menu         start clai-reopen from the desktop's app launcher (keyboard, as a person would)
  close        minimize into the tray and back with its icon; Alt+F4 also goes there, and Quit in the
               icon's menu ends it (without a tray, Alt+F4 quits)
  powercut     turn startup at sign-in on, start 3 stand-in Claude sessions, pull the plug, and check that the
               window comes up after the automatic sign-in with them
  reopen       click into that window, Ctrl+Enter: each session resumes in the desktop's terminal, in its folder
  update       a stand-in GitHub offers B; the window shows it (then click Install yourself, see below)
  update-stale the offer is out of date: the window offers M (between A and B), then B comes out; click
               Install (as with update): it asks GitHub again and installs B, not M; then run `updated`
  updated      after Install: the package, the program and the running window are B
  uninstall    remove the package
  language CODE [VAR]  the installed window, as a desktop in that language starts it, with
               $LANGUAGE=CODE, or VAR=value (e.g. LANG=de_DE.UTF-8): its tray menu is in that language
               (screenshot to look at the window)
  shot NAME    just a screenshot;  key COMBO / type TEXT / click X Y: console input

The VM's screen, keyboard and mouse are Hyper-V's (console.py), so this works on X11 and Wayland alike.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
import time
from pathlib import Path

import console
import distro_vm

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
OUT = HERE / "out"
PKGS = OUT / "pkgs"
TOOLS = "~/e2e-tools"
RESULTS: list[tuple[bool, str, str]] = []

# how each VM's desktop opens its app launcher, and what it should use
DESKTOPS = {
    "claude-reopen-vm": {"pkg": "deb", "launcher": ["ESC", "SUPER"], "terminal": "gnome-terminal"},
    "clai-debian13": {"pkg": "deb", "launcher": ["ESC", "alt+F3"], "terminal": "xfce4-terminal"},
    "clai-fedora45": {"pkg": "rpm", "launcher": ["ESC", "SUPER"], "terminal": "ptyxis"},
    "clai-leap16": {"pkg": "rpm", "launcher": ["ESC", "SUPER"], "terminal": "konsole"},
}


def check(ok: bool, what: str, detail: str = "") -> bool:
    RESULTS.append((bool(ok), what, detail))
    print(f"{'PASS' if ok else 'FAIL'} {what}" + (f"  ({detail})" if detail else ""), flush=True)
    return bool(ok)


class Guest:
    def __init__(self, name: str):
        self.name = name
        self.desk = DESKTOPS[name]
        self.ip = distro_vm.vm_ip(name)
        if not self.ip:
            raise SystemExit(f"{name}: no IP address (is it running?)")
        self.out = OUT / name
        self.out.mkdir(parents=True, exist_ok=True)

    def _ssh(self) -> list[str]:
        return ["ssh", "-i", str(distro_vm.KEY), "-o", "StrictHostKeyChecking=no", "-o", f"UserKnownHostsFile={distro_vm.KNOWN_HOSTS}",
                "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", "-o", "LogLevel=ERROR", f"tester@{self.ip}"]

    def sh(self, cmd: str, timeout: float = 300) -> subprocess.CompletedProcess:
        return subprocess.run([*self._ssh(), cmd], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout)

    def put(self, local: Path, remote: str) -> None:
        subprocess.run(["scp", "-q", "-i", str(distro_vm.KEY), "-o", "StrictHostKeyChecking=no", "-o",
                        f"UserKnownHostsFile={distro_vm.KNOWN_HOSTS}", "-o", "LogLevel=ERROR", str(local), f"tester@{self.ip}:{remote}"],
                       check=True, timeout=300)

    def guest(self, *args: str, timeout: float = 120) -> subprocess.CompletedProcess:
        return self.sh(f"python3 {TOOLS}/guest.py " + " ".join(shlex.quote(a) for a in args), timeout=timeout)

    def status(self) -> dict:
        r = self.guest("status")
        try:
            return json.loads(r.stdout)
        except ValueError:
            raise RuntimeError(f"status: {r.stdout[-500:]} {r.stderr[-500:]}") from None

    def shot(self, label: str) -> Path:
        n = len(list(self.out.glob("*.png"))) + 1
        p = console.shot(self.name, self.out / f"{n:02d}-{label}.png")
        print(f"     screenshot {p}", flush=True)
        return p

    def wait_session(self, minutes: float = 6) -> bool:
        end = time.time() + minutes * 60
        while time.time() < end:
            self.ip = distro_vm.vm_ip(self.name) or self.ip
            try:
                r = self.sh("loginctl list-sessions --no-legend | grep -w tester | grep -q seat0 && echo up",
                            timeout=20)
                if r.stdout.strip() == "up":
                    return True
            except subprocess.TimeoutExpired:
                pass
            time.sleep(10)
        return False


def wait_for(pred, timeout: float, step: float = 2):
    end = time.time() + timeout
    while True:
        v = pred()
        if v or time.time() > end:
            return v
        time.sleep(step)


# -- steps ---------------------------------------------------------------------------------------------
def prepare(g: Guest) -> None:
    g.sh(f"rm -rf ~/pkgs/A ~/pkgs/B; mkdir -p {TOOLS} ~/pkgs/A ~/pkgs/B")  # no packages left from an earlier run
    for f in (HERE / "guest.py", HERE / "serve_release.py", REPO / "tests/e2e/update/fake_github.py",
              REPO / "tests/e2e/macos/fake_cli.py"):
        g.put(f, f"{TOOLS}/{f.name}")
    ext = g.desk["pkg"]
    for v in ("A", "B"):
        for f in (PKGS / v).glob(f"clai-reopen-*-linux-x64.{ext}"):
            g.put(f, f"~/pkgs/{v}/{f.name}")
    r = g.guest("stand-in")
    check(r.stdout.strip().endswith("/claude"), "the stand-in `claude` is on PATH", r.stdout.strip() or r.stderr[-300:])


def _pkg(g: Guest, version: str) -> str:
    return g.sh(f"ls ~/pkgs/{version}/").stdout.split()[0]


def _version(g: Guest, which: str) -> str:
    """The version in a package's file name: clai-reopen-<version>-linux-x64.<ext>."""
    return _pkg(g, which).removeprefix("clai-reopen-").split("-linux-x64.")[0]


def install(g: Guest) -> None:
    f = f"~/pkgs/A/{_pkg(g, 'A')}"
    if g.desk["pkg"] == "deb":
        cmd = f"sudo DEBIAN_FRONTEND=noninteractive apt-get install -y {f}"
    elif "fedora" in g.name:
        cmd = f"sudo dnf install -y {f}"
    else:
        cmd = f"sudo zypper -n install --allow-unsigned-rpm {f}"
    r = g.sh(cmd, timeout=600)
    print("     " + "\n     ".join((r.stdout + r.stderr).strip().splitlines()[-6:]))
    check(r.returncode == 0, f"`{cmd.split(' ', 1)[1].split(' ~')[0]}` installs A")
    s = g.status()
    a = _version(g, "A")
    check(s["program"] == f"clai-reopen {a}", "/usr/bin/clai-reopen is A", str(s["program"]))
    check(s["package"] == a, "the package manager lists A", str(s["package"]))
    check(s["menu_entry"] and s["icon"], "app-menu entry and icon")
    check(s["menu_exec"] == "Exec=clai-reopen gui", "the menu entry opens the window", str(s["menu_exec"]))
    r = g.sh("clai-reopen", timeout=60)
    check(r.returncode == 0 and r.stdout.startswith("To open the window: clai-reopen gui")
          and "usage: clai-reopen" in r.stdout, "typed alone, `clai-reopen` lists the commands",
          r.stdout[:120] + r.stderr[-200:])
    check(s["desktop"], "the desktop session", f"{s['desktop']}, {s['session']}")


def menu(g: Guest) -> None:
    before = g.status()
    for k in g.desk["launcher"]:
        console.key(g.name, k)
    time.sleep(2)
    console.type_text(g.name, "clai-reopen")
    time.sleep(2.5)
    g.shot("launcher-search")
    console.key(g.name, "ENTER")
    installed = g.status()["program"]  # "clai-reopen X.Y.Z"; a window.json left by an earlier run doesn't count
    s = wait_for(lambda: ((st := g.status())["window"] and st["window"].get("alive")
                          and f"clai-reopen {st['window'].get('version')}" == installed and st), 40)
    check(bool(s), "started from the app launcher, the window opens", json.dumps((s or {}).get("window")))
    time.sleep(4)
    g.shot("window")
    if s:
        tray_before, tray_now = before["tray_watcher"], s["tray_watcher"]
        if tray_now is None:
            print("     no StatusNotifierWatcher on this desktop: no tray icon expected")
        else:
            check(tray_now != tray_before, "its tray icon registers with the desktop", tray_now)


def click_into(g: Guest) -> None:
    """What a person does before using the keyboard in a window they didn't open themselves: click into it.
    (GNOME on Wayland doesn't give the keyboard to a window that a program raised on its own.)"""
    s = g.status()
    if s.get("overview"):  # GNOME starts in the overview after signing in
        console.key(g.name, "ESC")
        time.sleep(1.5)
        s = g.status()
    geo = s.get("geometry")
    if geo:
        console.click(g.name, geo["x"] + 12, geo["y"] + 12)  # the window's empty top-left margin
        time.sleep(1)


def close(g: Guest) -> None:
    """A window you opened yourself: minimizing and closing put it in the tray (where there is one), its tray
    icon brings it back, and Quit in the icon's menu ends it. Without a tray, closing it quits."""
    s = g.status()
    pid = (s.get("window") or {}).get("pid")
    g.guest("minimize")
    time.sleep(3)
    s2 = g.status()
    alive = bool(s2["window"] and s2["window"].get("alive") and s2["window"].get("pid") == pid)
    if s["tray_watcher"] is not None:
        check(alive and s2["geometry"] is None, "minimizing hides the window in the tray",
              f"alive={alive}, visible={s2['geometry'] is not None}")
        g.shot("minimized-to-tray")
        g.guest("tray-activate", str(pid))
        s3 = wait_for(lambda: (st := g.status())["geometry"] and st, 10)
        check(bool(s3), "the tray icon brings it back", json.dumps((s3 or {}).get("geometry")))
        g.shot("back-from-tray")
    else:
        check(alive, "without a tray, minimizing just minimizes; clai-reopen keeps running", f"alive={alive}")
        g.shot("minimized")
        g.guest("run", "/usr/bin/clai-reopen")  # a second launch, as from the app menu: the window comes back
        s3 = wait_for(lambda: (st := g.status())["geometry"] and st, 15)
        check(bool(s3) and len(s3["processes"]) == len(s2["processes"]),
              "a second launch brings the minimized window back (no second copy)",
              json.dumps((s3 or {}).get("geometry")))
        g.shot("second-launch")
    click_into(g)
    console.key(g.name, "alt+F4")
    time.sleep(3)
    s4 = g.status()
    g.shot("after-alt-f4")
    if s["tray_watcher"] is not None:
        alive = bool(s4["window"] and s4["window"].get("alive") and s4["window"].get("pid") == pid)
        check(alive and s4["geometry"] is None, "Alt+F4 hides the window in the tray; clai-reopen keeps running",
              f"alive={alive}, visible={s4['geometry'] is not None}, processes={s4['processes']}")
        check(bool(s4["window"] and s4["window"].get("agent")), "a window you opened is the background watcher too",
              json.dumps(s4["window"]))
        g.guest("tray-quit", str(pid))
        s5 = wait_for(lambda: not (st := g.status())["processes"] and st, 10)
        check(bool(s5), "Quit in the tray icon's menu ends it", str(g.status()["processes"]))
    else:
        check(not s4["processes"], "without a tray, Alt+F4 quits a window you opened yourself", str(s4["processes"]))


def powercut(g: Guest) -> None:
    r = g.sh("/usr/bin/clai-reopen autostart enable")
    check(r.returncode == 0, "startup at sign-in turned on", r.stdout.strip())
    s = g.status()
    check(s["autostart"] == "Exec=/usr/bin/clai-reopen agent --autostart", "it starts the installed program",
          str(s["autostart"]))
    r = g.guest("start", "3")
    sessions = json.loads(r.stdout or "[]")
    (g.out / "sessions.json").write_text(json.dumps(sessions))
    s = g.status()
    check(len(s["started"]) >= 3 and s["stand_ins"] >= 3, "3 stand-in Claude sessions run",
          f"{s['stand_ins']} running")
    g.shot("before-power-cut")
    g.sh("sync")
    distro_vm.ps(f"Restart-VM -Name '{g.name}' -Force")
    print("     the VM was reset (power cut)", flush=True)
    time.sleep(20)
    check(g.wait_session(), "the desktop signs in again after the restart")
    s = wait_for(lambda: (st := g.status())["window"] and st["window"].get("alive") and st, 90, step=5)
    check(bool(s), "the startup agent opens the window with the interrupted sessions",
          json.dumps((s or {}).get("window")))
    wait_for(lambda: not g.status()["splash"], 90, step=3)  # until then the splash takes clicks and keys
    time.sleep(3)
    g.shot("after-restart")


def reopen(g: Guest) -> None:
    sessions = json.loads((g.out / "sessions.json").read_text())
    click_into(g)
    console.key(g.name, "ctrl+ENTER")
    want = {x["sid"]: x["cwd"] for x in sessions}

    def resumed():
        got = {m["sid"]: m for m in g.status()["resumed"] if m["sid"] in want}
        return got if len(got) == len(want) else None

    got = wait_for(resumed, 60, step=3)
    check(bool(got), "Ctrl+Enter resumes all 3 sessions", f"{len(got or {})} of {len(want)}")
    if got:
        check(all(m["argv"] == ["--resume", sid] for sid, m in got.items()), "with `claude --resume <id>`")
        check(all(m["cwd"] == want[sid] for sid, m in got.items()), "each in its own folder")
    s = g.status()
    check(g.desk["terminal"] in " ".join(s["terminals"]), f"in {g.desk['terminal']}", str(s["terminals"]))
    time.sleep(2)
    g.shot("reopened")


def update(g: Guest) -> None:
    g.guest("quit")
    # a fresh start: an offer remembered from an earlier run points at that run's stand-in (another port),
    # and the app rightly refuses to download from anywhere but the address it asked
    g.sh("rm -rf ~/.local/state/clai-reopen/update.json ~/.local/state/clai-reopen/updates")
    url = g.guest("fake-github", _version(g, "B"), "/home/tester/pkgs/B").stdout.strip()
    check(url.startswith("http://127.0.0.1:"), "a stand-in GitHub offers B", url)
    g.guest("run", f"--setenv=CLAI_REOPEN_UPDATE_API={url}", "/usr/bin/clai-reopen", "gui")
    s = wait_for(lambda: (st := g.status())["window"] and st["window"].get("alive") and st, 40)
    check(bool(s), "the window opens (A)", json.dumps((s or {}).get("window")))
    time.sleep(35)  # the first check runs 20 s after the start
    g.shot("update-offered")
    print("     now click Install in the window (look at the screenshot), then run the `updated` step")


def update_stale(g: Guest) -> None:
    """0.3.0 offered 0.6.0, the version out at its last check, when 0.6.2 was out; Install must take the newest."""
    a, b = _version(g, "A"), _version(g, "B")
    m = a + ".1"  # newer than A, older than B
    g.guest("quit")
    g.sh("rm -rf ~/.local/state/clai-reopen/update.json ~/.local/state/clai-reopen/updates ~/pkgs/M && "
         f"mkdir -p ~/pkgs/M && for f in ~/pkgs/B/clai-reopen-{b}-*; do "
         f'cp "$f" ~/pkgs/M/"$(basename "$f" | sed "s/-{b}-/-{m}-/")"; done')
    url = g.guest("fake-github", m, "/home/tester/pkgs/M").stdout.strip()
    check(url.startswith("http://127.0.0.1:"), f"a stand-in GitHub offers {m}", url)
    g.guest("run", f"--setenv=CLAI_REOPEN_UPDATE_API={url}", "/usr/bin/clai-reopen", "gui")
    s = wait_for(lambda: (st := g.status())["window"] and st["window"].get("alive") and st, 40)
    check(bool(s), "the window opens (A)", json.dumps((s or {}).get("window")))

    def offered():
        r = g.sh("cat ~/.local/state/clai-reopen/update.json 2>/dev/null")
        try:
            return json.loads(r.stdout).get("latest", {}).get("version")
        except ValueError:
            return None

    check(wait_for(lambda: offered() == m, 60, step=3), f"the window's check found {m}", str(offered()))
    time.sleep(3)
    g.shot("stale-offered")
    r = g.guest("fake-github-next", b, "/home/tester/pkgs/B")
    check("switched" in r.stdout, f"then {b} comes out", r.stdout.strip())
    print(f"     now click Install in the window (look at stale-offered.png): it should ask about {b}, then run "
          "`updated`")


def updated(g: Guest) -> None:
    b = _version(g, "B")
    s = wait_for(lambda: (st := g.status())["package"] == b and st, 180, step=5) or g.status()
    check(s["package"] == b, "the package manager lists B", str(s["package"]))
    check(s["program"] == f"clai-reopen {b}", "/usr/bin/clai-reopen is B", str(s["program"]))
    s = wait_for(lambda: (st := g.status())["window"] and st["window"].get("version") == b
                 and st["window"].get("alive") and st, 60, step=3) or g.status()
    check(bool(s["window"] and s["window"].get("version") == b), "clai-reopen restarted as B",
          json.dumps(s["window"]))
    g.shot("updated")
    if g.sh("test -d ~/pkgs/M && echo stale").stdout.strip() == "stale":  # after update-stale
        r = g.sh("grep -h 'newer version than the offered' ~/.local/state/clai-reopen/clai-reopen.log* | tail -1")
        check(f"is out: {b}" in r.stdout, f"Install asked GitHub again and took {b}, not the offered one",
              r.stdout.strip()[-160:])
        g.sh("rm -rf ~/pkgs/M")
    print("     " + "\n     ".join(s["log_tail"][-12:]))


def uninstall(g: Guest) -> None:
    g.guest("quit")
    if g.desk["pkg"] == "deb":
        cmd = "sudo DEBIAN_FRONTEND=noninteractive apt-get remove -y clai-reopen"
    elif "fedora" in g.name:
        cmd = "sudo dnf remove -y clai-reopen"
    else:
        cmd = "sudo zypper -n remove clai-reopen"
    r = g.sh(cmd, timeout=600)
    check(r.returncode == 0, "the package is removed", (r.stdout + r.stderr).strip().splitlines()[-1:][0]
          if (r.stdout + r.stderr).strip() else "")
    s = g.status()
    check(s["program"] is None and not s["menu_entry"] and not s["icon"], "program, menu entry and icon are gone")
    print(f"     startup entry left in ~/.config/autostart: {s['autostart']}")


WINDOW = "'^([^ ]*/)?clai-reopen gui --theme light'"  # the windows these steps start, not anything else


def language(g: Guest, code: str = "ru", var: str = "") -> None:
    catalog = json.loads((REPO / "src" / "clai_reopen" / "i18n" / f"{code}.json").read_text("utf-8"))["messages"]
    want = [catalog[m].format(app="clai-reopen") for m in ("Open {app}", "Quit {app}")]
    g.put(HERE / "guest.py", f"{TOOLS}/guest.py")
    # every clai-reopen, not just our windows: one still running (the startup agent, the copy an update restarted)
    # would get this start handed over and answer in its own language
    g.guest("quit")
    env = [f"--setenv={var}", "--setenv=LANGUAGE="] if var else [f"--setenv=LANGUAGE={code}"]
    # the real window, not --demo: the demo shows no tray icon
    g.guest("run", *env, "clai-reopen", "gui", "--theme", "light")
    check(bool(wait_for(lambda: g.status()["geometry"], 90)), f"the window opens ({var or 'LANGUAGE=' + code})")
    time.sleep(4)
    labels = g.guest("tray-labels").stdout.strip()
    print("     " + labels.replace("\n", "\n     "))
    if "fedora" in g.name:  # GNOME has no tray without an extension
        print("     (no tray on this desktop)")
    else:
        check(all(w in labels for w in want), f"the tray menu is in {code}", " / ".join(want))
    g.shot(f"language-{code}")


def language_end(g: Guest) -> None:
    g.sh(f"pkill -f {WINDOW}; sleep 1")
    check(not g.sh(f"pgrep -f {WINDOW}").stdout.strip(), "the window has quit")


STEPS = {"language": language, "language-end": language_end,
         "prepare": prepare, "install": install, "menu": menu, "close": close, "powercut": powercut,
         "reopen": reopen, "update": update, "update-stale": update_stale, "updated": updated,
         "uninstall": uninstall}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):  # a console that can't show some language: escapes, not a crash
        sys.stdout.reconfigure(errors="backslashreplace")  # type: ignore[union-attr]
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    name, step, *rest = sys.argv[1:]
    g = Guest(name)
    if step == "shot":
        g.shot(rest[0] if rest else "shot")
    elif step == "key":
        console.key(name, rest[0])
    elif step == "type":
        console.type_text(name, rest[0])
    elif step == "click":
        console.click(name, int(rest[0]), int(rest[1]), *(rest[2:3] or ["left"]))
    elif step == "status":
        print(json.dumps(g.status(), indent=1))
    else:
        STEPS[step](g, *rest)
    failed = [w for ok, w, _ in RESULTS if not ok]
    if RESULTS:
        print(f"{len(RESULTS) - len(failed)}/{len(RESULTS)} passed" + (f"; failed: {failed}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
