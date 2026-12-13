"""The two programs: `clai-reopen` for a terminal (no command: the list of commands), and the window, which
on Windows the console program hands to clai-reopen-gui.exe."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from clai_reopen import cli, update
from clai_reopen.sysinfo.winapi import ProcInfo


@pytest.fixture
def quiet_main(monkeypatch):
    """main() without the log file and the after-update chores, and with the window recorded, not opened."""
    monkeypatch.setattr(cli, "_setup_logging", lambda verbose: None)
    monkeypatch.setattr(update, "wait_for_previous", lambda: None)
    monkeypatch.setattr(update, "cleanup_after_update", lambda: None)
    opened, spawned = [], []
    from clai_reopen.gui import app

    monkeypatch.setattr(app, "run_gui", lambda **kw: opened.append(kw) or 0)
    monkeypatch.setattr(update, "spawn_detached", lambda cmd, env=None: spawned.append(cmd))
    return opened, spawned


def test_no_command_in_a_terminal_prints_the_commands(quiet_main, monkeypatch, capsys):
    opened, spawned = quiet_main
    monkeypatch.setattr(cli, "console_made_for_us", lambda: False)
    assert cli.main([]) == 0
    out = capsys.readouterr().out
    assert out.startswith(cli.NO_COMMAND_HINT)  # the first line says how to open the window
    assert "usage: clai-reopen" in out and "doctor" in out
    assert "installer" not in out.split("usage:")[1].split("\n")[0]  # the hidden commands stay hidden
    assert opened == [] and spawned == []


def test_no_command_with_a_console_of_its_own_opens_the_window(quiet_main, monkeypatch, capsys):
    """Double-clicked: nobody would see printed help, the console closes when the program ends."""
    opened, spawned = quiet_main
    monkeypatch.setattr(cli, "console_made_for_us", lambda: True)
    monkeypatch.setattr(cli, "windowed_program", lambda: None)
    assert cli.main([]) == 0
    assert len(opened) == 1 and spawned == []
    assert capsys.readouterr().out == ""


def test_the_console_program_hands_the_window_over(quiet_main, monkeypatch):
    opened, spawned = quiet_main
    monkeypatch.setattr(cli, "windowed_program", lambda: ["C:/clai-reopen/clai-reopen-gui.exe"])
    assert cli.main(["-v", "gui", "--view", "all"]) == 0
    assert spawned == [["C:/clai-reopen/clai-reopen-gui.exe", "-v", "gui", "--view", "all"]]
    assert opened == []


def test_double_clicked_console_program_hands_over_gui(quiet_main, monkeypatch):
    opened, spawned = quiet_main
    monkeypatch.setattr(cli, "console_made_for_us", lambda: True)
    monkeypatch.setattr(cli, "windowed_program", lambda: ["C:/clai-reopen/clai-reopen-gui.exe"])
    assert cli.main([]) == 0
    assert spawned == [["C:/clai-reopen/clai-reopen-gui.exe", "gui"]] and opened == []


def test_without_a_windowed_program_gui_opens_here(quiet_main, monkeypatch):
    opened, spawned = quiet_main
    monkeypatch.setattr(cli, "windowed_program", lambda: None)
    assert cli.main(["gui", "--theme", "dark"]) == 0
    assert opened == [{"autostart": False, "demo": False, "theme": "dark", "view": "before"}] and spawned == []


@pytest.fixture
def windows_build(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(cli, "_windowed", False)
    (tmp_path / "clai-reopen.exe").write_bytes(b"")
    (tmp_path / "clai-reopen-gui.exe").write_bytes(b"")
    return tmp_path


def test_windowed_program_of_a_built_console_program(windows_build, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(windows_build / "clai-reopen.exe"))
    assert cli.windowed_program() == [str(windows_build / "clai-reopen-gui.exe")]


def test_windowed_program_of_a_pipx_launcher(windows_build, monkeypatch):
    """pipx/uv launchers run Python with their own path in sys.argv[0]."""
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "argv", [str(windows_build / "CLAI-REOPEN.EXE"), "gui"])
    assert cli.windowed_program() == [str(windows_build / "clai-reopen-gui.exe")]


def test_no_hand_over_from_the_windowed_program_itself(windows_build, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(windows_build / "clai-reopen-gui.exe"))
    assert cli.windowed_program() is None
    monkeypatch.setattr(sys, "executable", str(windows_build / "clai-reopen.exe"))
    monkeypatch.setattr(cli, "_windowed", True)  # gui_main ran: never hand on, whatever the name
    assert cli.windowed_program() is None


def test_no_hand_over_without_the_windowed_program_or_off_windows(windows_build, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(windows_build / "clai-reopen.exe"))
    (windows_build / "clai-reopen-gui.exe").unlink()
    assert cli.windowed_program() is None  # only clai-reopen.exe was copied somewhere
    monkeypatch.setattr(sys, "platform", "linux")
    assert cli.windowed_program() is None
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(sys, "argv", ["/usr/lib/python3/clai_reopen/__main__.py"])
    assert cli.windowed_program() is None


def test_gui_main_marks_the_windowed_program(monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "_windowed", False)
    monkeypatch.setattr(sys, "argv", ["clai-reopen-gui"])
    monkeypatch.setattr(cli, "main", lambda argv: seen.update(argv=argv, windowed=cli._windowed) or 0)
    assert cli.gui_main() == 0
    assert seen == {"argv": ["gui"], "windowed": True}


# -- console_made_for_us, with real consoles ---------------------------------------------------------------

PROBE = "from clai_reopen.cli import console_made_for_us; print(console_made_for_us())"


def _hidden_new_console() -> dict:
    si = subprocess.STARTUPINFO()  # type: ignore[attr-defined]
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW  # type: ignore[attr-defined]
    si.wShowWindow = 0  # SW_HIDE: the console exists, nobody sees it flash
    return {"creationflags": subprocess.CREATE_NEW_CONSOLE, "startupinfo": si}  # type: ignore[attr-defined]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows consoles")
def test_a_console_of_its_own():
    """Explorer, Win+R or a shortcut: a new console with only this program on it."""
    r = subprocess.run([sys.executable, "-c", PROBE], capture_output=True, text=True, timeout=60,
                       **_hidden_new_console())
    assert r.stdout.strip() == "True", r.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="Windows consoles")
def test_a_console_shared_with_a_shell():
    """Typed in a terminal: the shell is on the same console."""
    r = subprocess.run(["cmd", "/d", "/c", sys.executable, "-c", PROBE], capture_output=True, text=True,
                       timeout=60, **_hidden_new_console())
    assert r.stdout.strip() == "False", r.stderr


@pytest.mark.skipif(sys.platform != "win32", reason="Windows consoles")
def test_no_console_at_all():
    """The base interpreter, so no venv launcher sits in between to get a console of its own."""
    base = getattr(sys, "_base_executable", sys.executable)
    env = {**os.environ, "PYTHONPATH": str(Path(cli.__file__).parents[1])}
    r = subprocess.run([base, "-c", PROBE], capture_output=True, text=True, timeout=60, env=env,
                       creationflags=subprocess.DETACHED_PROCESS)  # type: ignore[attr-defined]
    assert r.stdout.strip() == "False", r.stderr


def P(pid, ppid, exe):  # noqa: N802
    return ProcInfo(pid, ppid, exe)


EXPLORER, CMD = P(10, 1, "explorer.exe"), P(20, 10, "cmd.exe")


@pytest.mark.parametrize("console, procs, ours", [
    # double-clicked built program: the one-file launcher and the program itself
    ({100, 101}, [EXPLORER, P(100, 10, "clai-reopen.exe"), P(101, 100, "clai-reopen.exe")], True),
    # double-clicked pipx/uv launcher -> venv python.exe -> base python.exe
    ({100, 101, 102}, [EXPLORER, P(100, 10, "clai-reopen.exe"), P(101, 100, "python.exe"),
                       P(102, 101, "python.exe")], True),
    # typed in cmd: the shell is on the console
    ({20, 100, 101}, [EXPLORER, CMD, P(100, 20, "clai-reopen.exe"), P(101, 100, "clai-reopen.exe")], False),
    # typed in PowerShell, through py.exe
    ({30, 100, 101}, [P(30, 10, "pwsh.exe"), P(100, 30, "py.exe"), P(101, 100, "python3.13.exe")], False),
    # a launcher-named program on the console that isn't our ancestor still counts
    ({100, 101, 200}, [EXPLORER, P(100, 10, "clai-reopen.exe"), P(101, 100, "clai-reopen.exe"),
                       P(200, 10, "python.exe")], False),
    # our parent pid was reused by an unrelated program not on the console: nothing to discount, still ours
    ({101}, [P(100, 10, "clai-reopen.exe"), P(101, 100, "clai-reopen.exe")], True),
])
def test_only_us_on_console(console, procs, ours):
    assert cli.only_us_on_console(console, 101 if 102 not in console else 102, procs) is ours
