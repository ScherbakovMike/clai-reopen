"""The Windows installer's steps (src/clai_reopen/installer.py) with fake processes, and the MSI source's
fixed identifiers. The real install, update and uninstall run in tests/e2e/windows/e2e_msi.py (CI)."""

import json
import os
import re
import sys
import time
from pathlib import Path

import pytest

from clai_reopen import autostart, installer, instance

ROOT = Path(__file__).resolve().parents[2]
WXS = ROOT / "packaging" / "msi" / "clai-reopen.wxs"


# -- the MSI's identity ----------------------------------------------------------------------------
def test_the_upgrade_code_never_changes():
    """Every version must carry this UpgradeCode, or a new MSI installs next to the old one instead of
    replacing it."""
    assert 'UpgradeCode="BBFA2661-7B2E-4E78-B0BA-55A3E0A5C3D0"' in WXS.read_text(encoding="utf-8")


def test_components_with_files_keep_their_guids():
    guids = dict(re.findall(r'<Component Id="(\w+)" Guid="([0-9A-F-]+)"', WXS.read_text(encoding="utf-8")))
    assert guids == {"GuiExe": "E63FE251-CFD9-4458-9B4E-CF98CF9F58B9",
                     "CliExe": "97FF2731-EFA2-456B-B71B-65028A110815",
                     "LicenseFile": "8683894E-1463-431E-A059-FEFA9D60922B"}


def test_the_installer_does_not_wait_for_the_finish_step():
    # it may start the background watcher again, which runs until sign-out: waiting for it hung the update
    actions = dict(re.findall(r'<CustomAction Id="(\w+)"[^>]*?Return="(\w+)"', WXS.read_text(encoding="utf-8"),
                              re.S))
    assert actions["FinishInstall"] == "asyncNoWait" and actions["LaunchApp"] == "asyncNoWait"
    assert actions["CloseRunningApp"] == "ignore"  # this one must finish before the files are replaced


def test_msi_is_per_user_and_replaces_older_versions():
    wxs = WXS.read_text(encoding="utf-8")
    assert 'Scope="perUser"' in wxs and "<MajorUpgrade" in wxs and "DowngradeErrorMessage" in wxs
    assert 'StandardDirectory Id="LocalAppDataFolder"' in wxs  # no admin rights needed


# -- close / finish / remove -----------------------------------------------------------------------
class FakeSystem:
    """Processes by pid -> exe; a quit request or a terminate removes them."""

    def __init__(self, folder: Path, procs: dict[int, str]):
        self.folder = folder
        self.procs = dict(procs)
        self.terminated: list[int] = []
        self.spawned: list[list[str]] = []

    def processes(self):
        return list(self.procs.items())

    def terminate(self, pid):
        self.terminated.append(pid)
        return self.procs.pop(pid, None) is not None

    def spawn(self, cmd):
        self.spawned.append(cmd)


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "Programs" / "clai-reopen"
    d.mkdir(parents=True)
    return d


def _installer(sys_: FakeSystem):
    clock = [0.0]

    def sleep(s):
        clock[0] += s

    return installer.Installer(sys_.folder, processes=sys_.processes, terminate=sys_.terminate,
                               spawn=sys_.spawn, sleep=sleep, clock=lambda: clock[0])


def _window(monkeypatch, sys_: FakeSystem, pid: int, agent: bool, quits: bool = True):
    """window.json names `pid`; a quit request ends that process and its launcher (pid + 1)."""
    asked = []
    monkeypatch.setattr(instance, "running_window",
                        lambda: {"pid": pid, "port": 1, "token": "t", "agent": agent})

    def quit_(info):
        asked.append(info["pid"])
        if quits:
            sys_.procs.pop(pid, None)
            sys_.procs.pop(pid + 1, None)
        return True

    monkeypatch.setattr(instance, "ask_running_window_to_quit", quit_)
    return asked


def test_close_with_nothing_running_does_nothing(folder, monkeypatch):
    sys_ = FakeSystem(folder, {500: r"C:\Other\clai-reopen-gui.exe"})
    asked = _window(monkeypatch, sys_, 500, agent=True)
    assert _installer(sys_).close() == []
    assert asked == [] and sys_.terminated == [] and not installer._take_restart()


def test_close_asks_the_agent_window_to_quit_and_remembers_to_start_it_again(folder, monkeypatch):
    exe = str(folder / "clai-reopen-gui.exe")
    sys_ = FakeSystem(folder, {100: exe, 101: exe, 500: r"C:\Users\me\Downloads\clai-reopen\clai-reopen-gui.exe"})
    asked = _window(monkeypatch, sys_, 100, agent=True)
    assert _installer(sys_).close() == []  # it quit by itself: nothing had to be ended
    assert asked == [100] and 500 in sys_.procs  # a copy run from elsewhere is left alone
    assert installer._take_restart()
    assert not installer._take_restart()  # used up


def test_close_ends_an_agent_without_a_window(folder, monkeypatch):
    exe = str(folder / "clai-reopen-gui.exe")
    sys_ = FakeSystem(folder, {200: exe, 201: exe, 500: r"C:\Other\clai-reopen-gui.exe"})
    monkeypatch.setattr(instance, "running_window", lambda: None)
    assert sorted(_installer(sys_).close()) == [200, 201]
    assert 500 in sys_.procs and installer._take_restart()


def test_close_ends_a_window_that_does_not_quit(folder, monkeypatch):
    exe = str(folder / "clai-reopen-gui.exe")
    sys_ = FakeSystem(folder, {300: exe})
    _window(monkeypatch, sys_, 300, agent=False, quits=False)
    assert _installer(sys_).close() == [300]


def test_a_plain_window_is_closed_but_not_started_again(folder, monkeypatch):
    exe = str(folder / "clai-reopen-gui.exe")
    sys_ = FakeSystem(folder, {100: exe})
    _window(monkeypatch, sys_, 100, agent=False)
    _installer(sys_).close()
    assert not installer._take_restart()


def test_close_never_touches_itself(folder, monkeypatch):
    exe = str(folder / "clai-reopen-gui.exe")
    sys_ = FakeSystem(folder, {os.getpid(): exe, os.getppid(): exe})
    monkeypatch.setattr(instance, "running_window", lambda: None)
    assert _installer(sys_).close() == [] and sys_.terminated == []


def test_finish_starts_the_agent_again_in_the_background(folder, monkeypatch):
    monkeypatch.setattr(autostart, "status_command", lambda: None)
    sys_ = FakeSystem(folder, {})
    installer._write_restart()
    _installer(sys_).finish()
    assert sys_.spawned == [[str(folder / "clai-reopen-gui.exe"), "agent", "--background"]]
    _installer(sys_).finish()  # a repair later on: nothing to start again
    assert len(sys_.spawned) == 1


def test_finish_ignores_an_old_restart_note(folder, monkeypatch):
    monkeypatch.setattr(autostart, "status_command", lambda: None)
    p = installer._restart_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"at": time.time() - 2 * installer.RESTART_MAX_AGE_S}), encoding="utf-8")
    sys_ = FakeSystem(folder, {})
    _installer(sys_).finish()
    assert sys_.spawned == [] and not p.exists()


def test_finish_points_startup_at_the_installed_copy(folder, monkeypatch):
    enabled = []
    monkeypatch.setattr(autostart, "agent_command", lambda: [str(folder / "clai-reopen-gui.exe"), "agent", "--autostart"])
    monkeypatch.setattr(autostart, "enable", lambda: enabled.append(True) or "enabled")
    sys_ = FakeSystem(folder, {})
    monkeypatch.setattr(autostart, "status_command",
                        lambda: r'"C:\Users\me\Downloads\clai-reopen\clai-reopen-gui.exe" agent --autostart')
    _installer(sys_).finish()
    assert enabled == [True]  # an unzipped copy: startup now runs the installed one
    monkeypatch.setattr(autostart, "status_command",
                        lambda: autostart.command_line(autostart.agent_command()))
    _installer(sys_).finish()
    assert enabled == [True]  # already this copy
    monkeypatch.setattr(autostart, "status_command", lambda: None)
    _installer(sys_).finish()
    assert enabled == [True]  # startup is off: it stays off


def test_remove_turns_startup_off_only_for_this_copy(folder, monkeypatch):
    disabled = []
    monkeypatch.setattr(autostart, "disable", lambda: disabled.append(True) or "disabled")
    monkeypatch.setattr(instance, "running_window", lambda: None)
    sys_ = FakeSystem(folder, {})
    monkeypatch.setattr(autostart, "status_command", lambda: r'"C:\Other\clai-reopen-gui.exe" agent --autostart')
    _installer(sys_).remove()
    assert disabled == []
    monkeypatch.setattr(autostart, "status_command",
                        lambda: f'"{folder / "clai-reopen-gui.exe"}" agent --autostart')
    _installer(sys_).remove()
    assert disabled == [True]


def test_remove_follows_links_like_scoops_current(tmp_path, monkeypatch):
    """Scoop runs `remove` from apps/clai-reopen/<version>/, while startup at sign-in names the program
    through the apps/clai-reopen/current link: that is still this copy."""
    version_dir = tmp_path / "apps" / "clai-reopen" / "0.6.2"
    version_dir.mkdir(parents=True)
    (version_dir / "clai-reopen-gui.exe").write_bytes(b"")
    current = version_dir.parent / "current"
    if sys.platform == "win32":
        import _winapi
        _winapi.CreateJunction(str(version_dir), str(current))
    else:
        current.symlink_to(version_dir, target_is_directory=True)
    disabled = []
    monkeypatch.setattr(autostart, "disable", lambda: disabled.append(True) or "disabled")
    monkeypatch.setattr(instance, "running_window", lambda: None)
    monkeypatch.setattr(autostart, "status_command", lambda: f'"{current / "clai-reopen-gui.exe"}" agent --autostart')
    _installer(FakeSystem(version_dir, {})).remove()
    assert disabled == [True]
    # a copy of the same version somewhere else is not this one
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "clai-reopen-gui.exe").write_bytes(b"")
    monkeypatch.setattr(autostart, "status_command", lambda: f'{other / "clai-reopen-gui.exe"} agent --autostart')
    _installer(FakeSystem(version_dir, {})).remove()
    assert disabled == [True]


def test_program_of_a_command_line():
    assert installer._program_of(r'"C:\A B\clai-reopen-gui.exe" agent --autostart') == r"C:\A B\clai-reopen-gui.exe"
    assert installer._program_of(r"C:\A\clai-reopen-gui.exe agent --autostart") == r"C:\A\clai-reopen-gui.exe"


def test_remove_does_not_leave_a_restart_note(folder, monkeypatch):
    exe = str(folder / "clai-reopen-gui.exe")
    sys_ = FakeSystem(folder, {100: exe})
    _window(monkeypatch, sys_, 100, agent=True)
    monkeypatch.setattr(autostart, "status_command", lambda: None)
    _installer(sys_).remove()
    assert not installer._restart_file().exists()


def test_installer_command_only_runs_from_the_installed_program(capsys):
    assert installer.run("close") == 2
    assert "Windows installer" in capsys.readouterr().err
