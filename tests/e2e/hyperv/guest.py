#!/usr/bin/env python3
"""The desktop test's helper inside a test VM, run over SSH as the signed-in desktop user (stdlib only).

    python3 guest.py stand-in            install fake_cli.py as `claude` (sudo; the real one is set aside)
    python3 guest.py start N             start N stand-in Claude sessions, each in its own folder; prints them
    python3 guest.py status              JSON: versions, package, window, tray, startup entry, sessions
    python3 guest.py run ARGS...         start a program in the desktop session (as if from its menu)
    python3 guest.py fake-github V DIR   serve the release files of version V in DIR as a stand-in GitHub
    python3 guest.py fake-github-next V DIR   the stand-in now has a newer release, V (its files in DIR)
    python3 guest.py quit                stop every clai-reopen of this user
    python3 guest.py minimize            minimize the clai-reopen window (the window manager's own minimize)
    python3 guest.py tray-activate PID   what a click on clai-reopen's tray icon sends (StatusNotifierItem)
    python3 guest.py tray-labels         the items of every clai-reopen tray menu (com.canonical.dbusmenu)
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

HOME = Path.home()
HERE = Path(__file__).resolve().parent
MARKS = HOME / ".fake-cli"
STATE = Path(os.environ.get("XDG_STATE_HOME") or HOME / ".local" / "state") / "clai-reopen"
MENU_ENTRY = Path("/usr/share/applications/clai-reopen.desktop")
AUTOSTART = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config") / "autostart" / "clai-reopen.desktop"
PROGRAM = "/usr/bin/clai-reopen"
UID = os.getuid()
BUS = f"unix:path=/run/user/{UID}/bus"
APP = r"^([^ ]*/)?clai-reopen( |$)"  # the program itself (its launcher and the app), not a command naming it;
# started from the app menu its command line is just "clai-reopen"


def sh(cmd: list[str], timeout: float = 60, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw)


def session_env() -> dict[str, str]:
    """The desktop session's environment, as its systemd user manager has it (DISPLAY, WAYLAND_DISPLAY...)."""
    env = dict(os.environ, DBUS_SESSION_BUS_ADDRESS=BUS, XDG_RUNTIME_DIR=f"/run/user/{UID}")
    r = sh(["systemctl", "--user", "show-environment"], env=env)
    for line in r.stdout.splitlines():
        k, _, v = line.partition("=")
        if k in ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE",
                 "XDG_SESSION_DESKTOP", "DESKTOP_SESSION", "GDK_BACKEND", "QT_QPA_PLATFORM", "PATH"):
            env[k] = v.strip("'")
    return env


def pids(pattern: str) -> list[int]:
    r = sh(["pgrep", "-u", str(UID), "-f", pattern])
    return [int(p) for p in r.stdout.split() if p.isdigit() and int(p) != os.getpid()]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def stand_in() -> None:
    real = HOME / ".local" / "bin" / "claude"
    if real.exists() or real.is_symlink():  # the VM's own Claude Code: back after the test with `mv`
        real.rename(real.with_name("claude.real-before-test"))
    src = HERE / "fake_cli.py"
    for name in ("claude", "codex", "agy"):
        sh(["sudo", "install", "-m", "755", str(src), f"/usr/local/bin/{name}"], check=True)
    print(shutil.which("claude"))


def start(n: int) -> None:
    out = []
    for i in range(n):
        sid = str(uuid.uuid4())
        cwd = HOME / "e2e" / (f"project {i + 1}" if i % 2 else f"proj-{i + 1}")
        cwd.mkdir(parents=True, exist_ok=True)
        # its own scope, so it outlives this SSH session (as a terminal's would)
        sh(["systemd-run", "--user", "--collect", "--quiet", f"--working-directory={cwd}",
            "/usr/local/bin/claude", "--session-id", sid], env=session_env(), check=True)
        out.append({"sid": sid, "cwd": str(cwd)})
    end = time.time() + 30
    while time.time() < end and len(list((MARKS / "started").glob("claude-*.json"))) < n:
        time.sleep(0.5)
    print(json.dumps(out))


def marks(kind: str) -> list[dict]:
    res = []
    for p in sorted((MARKS / kind).glob("*.json")):
        try:
            res.append(json.loads(p.read_text()))
        except (OSError, ValueError):
            pass
    return res


def tray_items(env: dict[str, str]) -> str | None:
    r = sh(["gdbus", "call", "--session", "--dest", "org.kde.StatusNotifierWatcher", "--object-path",
            "/StatusNotifierWatcher", "--method", "org.freedesktop.DBus.Properties.Get",
            "org.kde.StatusNotifierWatcher", "RegisteredStatusNotifierItems"], env=env)
    return r.stdout.strip() if r.returncode == 0 else None


def xdotool(*args: str) -> list[str]:
    """Windows of the X server (XWayland on Wayland desktops, where Tk runs too)."""
    if not shutil.which("xdotool"):
        return []
    r = sh(["xdotool", *args], env=session_env())
    return r.stdout.split() if r.returncode == 0 else []


def window_geometry() -> dict | None:
    """The visible clai-reopen main window: where it is on screen (None while hidden)."""
    for wid in xdotool("search", "--onlyvisible", "--name", "^clai-reopen$"):
        r = sh(["xdotool", "getwindowgeometry", "--shell", wid], env=session_env())
        g = dict(ln.split("=", 1) for ln in r.stdout.split() if "=" in ln)
        if int(g.get("WIDTH", 0)) > 300:  # not a dialog or a 1x1 helper window
            return {"id": wid, "x": int(g["X"]), "y": int(g["Y"]), "w": int(g["WIDTH"]), "h": int(g["HEIGHT"])}
    return None


def gnome_overview(env: dict[str, str]) -> bool | None:
    r = sh(["gdbus", "call", "--session", "--dest", "org.gnome.Shell", "--object-path", "/org/gnome/Shell",
            "--method", "org.freedesktop.DBus.Properties.Get", "org.gnome.Shell", "OverviewActive"], env=env)
    return "true" in r.stdout if r.returncode == 0 else None


def minimize() -> None:
    g = window_geometry()
    if g:
        sh(["xdotool", "windowminimize", g["id"]], env=session_env())
    print(json.dumps(g))


def tray_activate(pid: str) -> None:
    r = sh(["gdbus", "call", "--session", "--dest", f"org.kde.StatusNotifierItem-{pid}-1", "--object-path",
            "/StatusNotifierItem", "--method", "org.kde.StatusNotifierItem.Activate", "0", "0"], env=session_env())
    print(r.returncode, (r.stdout + r.stderr).strip())


def package_version() -> str | None:
    if shutil.which("dpkg-query"):
        r = sh(["dpkg-query", "-W", "-f=${Version}", "clai-reopen"])
    else:
        r = sh(["rpm", "-q", "--qf", "%{VERSION}", "clai-reopen"])
    return r.stdout.strip() if r.returncode == 0 else None


def status() -> None:
    env = session_env()
    info = None
    try:
        info = json.loads((STATE / "window.json").read_text())
        info["alive"] = alive(int(info.get("pid", 0)))
    except (OSError, ValueError):
        pass
    version = sh([PROGRAM, "--version"]).stdout.strip() if os.path.exists(PROGRAM) else None
    autostart = AUTOSTART.read_text() if AUTOSTART.exists() else None
    print(json.dumps({
        "desktop": env.get("XDG_CURRENT_DESKTOP"), "session": env.get("XDG_SESSION_TYPE"),
        "program": version, "package": package_version(),
        "menu_entry": MENU_ENTRY.exists(),
        "menu_exec": next((ln for ln in (MENU_ENTRY.read_text() if MENU_ENTRY.exists() else "").splitlines()
                           if ln.startswith("Exec=")), None),
        "icon": any(Path("/usr/share/icons/hicolor").glob("*/apps/clai-reopen.png")),
        "processes": [sh(["ps", "-o", "args=", "-p", str(p)]).stdout.strip() for p in pids(APP)],
        "window": info,
        "tray_watcher": tray_items(env),
        "geometry": window_geometry(),
        "overview": gnome_overview(env),
        "splash": bool(pids("ksplashqml")),  # Plasma's start-up splash covers the screen until it's ready
        "autostart": next((ln for ln in (autostart or "").splitlines() if ln.startswith("Exec=")), None),
        "started": [{"sid": m.get("sid"), "cwd": m.get("cwd")} for m in marks("started")],
        "resumed": [{"sid": m.get("sid"), "cwd": m.get("cwd"), "argv": m.get("argv")} for m in marks("resumed")],
        "stand_ins": len(pids("/usr/local/bin/claude")),
        "terminals": [sh(["ps", "-o", "comm=", "-p", str(p)]).stdout.strip()
                      for p in pids("ptyxis|gnome-terminal|konsole|xfce4-terminal")],
        "log_tail": (STATE / "clai-reopen.log").read_text(errors="replace").splitlines()[-25:]
        if (STATE / "clai-reopen.log").exists() else [],
    }, indent=1))


def run(args: list[str]) -> None:
    extra = []
    while args and args[0].startswith("--setenv="):
        extra.append(args.pop(0))
    # ExitType=cgroup, as in the units systemd makes for autostart entries: the unit lives on while any of
    # its processes do, so the copy that an update restarts isn't killed when the old one exits
    sh(["systemd-run", "--user", "--collect", "--quiet", "--property=ExitType=cgroup", *extra, *args],
       env=session_env(), check=True)


def fake_github(version: str, folder: str) -> None:
    files = sorted(str(p) for p in Path(folder).iterdir() if p.name.startswith(f"clai-reopen-{version}-"))
    url_file = HOME / ".fake-github-url"
    url_file.unlink(missing_ok=True)
    sh(["systemctl", "--user", "stop", "clai-fake-github"], env=session_env())
    run(["--unit=clai-fake-github", "python3", str(HERE / "serve_release.py"), version, str(url_file), *files])
    end = time.time() + 20
    while time.time() < end and not url_file.exists():
        time.sleep(0.3)
    print(url_file.read_text())


def fake_github_next(version: str, folder: str) -> None:
    nxt = HOME / ".fake-github-url.next"
    nxt.write_text(f"{version} {folder}")
    end = time.time() + 10
    while time.time() < end and nxt.exists():
        time.sleep(0.2)
    print("switched" if not nxt.exists() else "not switched")


def tray_quit(pid: str) -> None:
    """Choose Quit in the tray icon's menu (its com.canonical.dbusmenu), as a click there would."""
    import re

    dest = ["--dest", f"org.kde.StatusNotifierItem-{pid}-1", "--object-path", "/MenuBar"]
    r = sh(["gdbus", "call", "--session", *dest, "--method", "com.canonical.dbusmenu.GetLayout", "--", "0", "-1",
            "[]"], env=session_env())  # "--": else gdbus takes -1 for an option
    m = re.search(r"\((\d+), \{'label': <'Quit\b", r.stdout)
    if not m:
        print("no Quit item:", (r.stdout + r.stderr).strip()[:300])
        return
    r = sh(["gdbus", "call", "--session", *dest, "--method", "com.canonical.dbusmenu.Event", "--", m.group(1),
            "clicked", "<int32 0>", "0"], env=session_env())
    print(r.returncode, (r.stdout + r.stderr).strip())


def tray_labels() -> None:
    """The menu items of each tray icon clai-reopen shows, to see which language they are in."""
    import re

    env = session_env()
    # the names on the bus, not the watcher's list: Xfce's panel shows the icon but lists no items there
    names = sh(["gdbus", "call", "--session", "--dest", "org.freedesktop.DBus", "--object-path",
                "/org/freedesktop/DBus", "--method", "org.freedesktop.DBus.ListNames"], env=env).stdout
    for name in re.findall(r"org\.kde\.StatusNotifierItem-\d+-\d+", names):
        r = sh(["gdbus", "call", "--session", "--dest", name, "--object-path", "/MenuBar", "--method",
                "com.canonical.dbusmenu.GetLayout", "--", "0", "-1", "[]"], env=env)
        print(json.dumps({"item": name, "labels": re.findall(r"'label': <'([^']*)'>", r.stdout)},
                         ensure_ascii=False))


def quit_all() -> None:
    for p in pids(APP):
        try:
            os.kill(p, 15)
        except ProcessLookupError:
            pass
    time.sleep(2)
    print(json.dumps(pids(APP)))


def main() -> int:
    cmd, *rest = sys.argv[1:]
    if cmd == "stand-in":
        stand_in()
    elif cmd == "start":
        start(int(rest[0]))
    elif cmd == "status":
        status()
    elif cmd == "run":
        run(rest)
    elif cmd == "fake-github":
        fake_github(rest[0], rest[1])
    elif cmd == "fake-github-next":
        fake_github_next(rest[0], rest[1])
    elif cmd == "tray-labels":
        tray_labels()
    elif cmd == "quit":
        quit_all()
    elif cmd == "minimize":
        minimize()
    elif cmd == "tray-activate":
        tray_activate(rest[0])
    elif cmd == "tray-quit":
        tray_quit(rest[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
