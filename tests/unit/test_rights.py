"""Settings files this user may not change: the denied write, the elevated job (Windows), root in WSL, and the
questions in the window (clai_reopen.rights, clai_reopen.gui.rightsui)."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest

from clai_reopen import hook, rights

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows paths and attributes")


def test_a_denied_write_keeps_the_wanted_text_and_leaves_nothing_behind(tmp_path, monkeypatch):
    f = tmp_path / "settings.json"
    f.write_text('{"a": 1}\n', "utf-8")

    def denied(src, dst):
        raise PermissionError(13, "Access is denied", str(dst))

    monkeypatch.setattr(hook.os, "replace", denied)
    with pytest.raises(hook.WriteDenied) as e:
        hook.write_text(f, '{"a": 2}\n')
    assert e.value.path == f and e.value.text == '{"a": 2}\n'
    assert isinstance(e.value, hook.HookError) and str(f) in str(e.value)
    assert f.read_text("utf-8") == '{"a": 1}\n'
    assert sorted(p.name for p in tmp_path.iterdir()) == ["settings.json"]  # no backup, no temporary file


def test_a_folder_without_write_rights_is_a_denied_write(tmp_path, monkeypatch):
    f = tmp_path / "settings.json"
    real = Path.write_bytes

    def no_new_files(self, data):
        if self.name != "settings.json":
            raise PermissionError(13, "Permission denied", str(self))
        return real(self, data)

    f.write_text("{}\n", "utf-8")
    monkeypatch.setattr(Path, "write_bytes", no_new_files)
    with pytest.raises(hook.WriteDenied):
        hook.write_settings(f, {"b": 1})


@windows_only
def test_a_read_only_file_is_written_and_stays_read_only(tmp_path):
    f = tmp_path / "settings.json"
    f.write_text("{}\n", "utf-8")
    os.chmod(f, stat.S_IREAD)
    try:
        backup = hook.write_settings(f, {"cleanupPeriodDays": 36500})
        assert json.loads(f.read_text("utf-8")) == {"cleanupPeriodDays": 36500}
        assert backup is not None and backup.read_text("utf-8") == "{}\n"
        assert f.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY
        assert not (tmp_path / "settings.json.clai-reopen.tmp").exists()
    finally:
        os.chmod(f, stat.S_IREAD | stat.S_IWRITE)


def test_the_elevated_copy_writes_only_settings_files_on_local_drives():
    assert rights.allowed_target(r"C:\Users\me\.claude\settings.json") is None
    assert rights.allowed_target(r"D:\cfg\codex\CONFIG.TOML") is None
    assert rights.allowed_target(r"\\wsl.localhost\Ubuntu\home\me\.claude\settings.json")  # not via UAC
    assert rights.allowed_target(r"\\server\share\settings.json")
    assert rights.allowed_target(r"relative\settings.json")
    assert rights.allowed_target(r"C:\Windows\System32\drivers\etc\hosts")
    assert rights.allowed_target(r"C:\Users\me\.claude\settings.json.bat")


def _elevated_runner(calls, tamper=None):
    """Stands in for ShellExecuteEx(runas): runs the hidden command in this process."""
    def run(program, args, hwnd):
        calls.append((program, args, hwnd))
        i = args.index(rights.JOB_COMMAND)
        job, digest = args[i + 1], args[i + 2]
        if tamper:
            tamper(Path(job))
        return rights.run_job(job, digest)
    return run


@windows_only
def test_the_elevated_job_writes_each_file_after_a_backup(tmp_path):
    claude, codex = tmp_path / ".claude", tmp_path / ".codex"
    claude.mkdir()
    codex.mkdir()
    (claude / "settings.json").write_text("{}\n", "utf-8")
    calls = []
    written, problems = rights.write_elevated(
        [(claude / "settings.json", '{"x": 1}\n'), (codex / "config.toml", "a = 1\n")], 1234,
        runner=_elevated_runner(calls))
    assert problems == [] and written == [str(claude / "settings.json"), str(codex / "config.toml")]
    assert (claude / "settings.json").read_text("utf-8") == '{"x": 1}\n'
    assert (codex / "config.toml").read_text("utf-8") == "a = 1\n"
    assert [p.name for p in claude.glob("settings.json.clai-reopen-*.bak")]  # backed up first
    program, args, hwnd = calls[0]
    assert hwnd == 1234 and rights.JOB_COMMAND in args
    assert not Path(args[args.index(rights.JOB_COMMAND) + 1]).exists()  # the job folder is removed afterwards


@windows_only
def test_a_job_changed_after_the_prompt_is_not_run(tmp_path):
    f = tmp_path / "settings.json"
    f.write_text("{}\n", "utf-8")

    def swap(job: Path):
        job.write_text(json.dumps([{"path": str(f), "text": "evil"}]), "utf-8")

    written, problems = rights.write_elevated([(f, '{"x": 1}\n')], runner=_elevated_runner([], swap))
    assert written == [] and "changed after it was made" in problems[0]
    assert f.read_text("utf-8") == "{}\n"


@windows_only
def test_the_elevated_job_refuses_other_files(tmp_path):
    job = tmp_path / "job.json"
    data = json.dumps([{"path": r"C:\Windows\win.ini", "text": "x"},
                       {"path": r"Z:\no\such\folder\settings.json", "text": "x"}]).encode()
    job.write_bytes(data)
    import hashlib

    assert rights.run_job(str(job), hashlib.sha256(data).hexdigest()) == 1
    result = json.loads((tmp_path / "result.json").read_text("utf-8"))
    assert result["written"] == [] and len(result["problems"]) == 2


def test_a_declined_prompt_and_a_missing_result():
    def cancelled(program, args, hwnd):
        raise rights.Cancelled("declined")

    with pytest.raises(rights.Cancelled):
        rights.write_elevated([(Path(r"C:\x\settings.json"), "{}")], runner=cancelled)
    with pytest.raises(rights.RightsError, match="exit code 5"):
        rights.write_elevated([(Path(r"C:\x\settings.json"), "{}")], runner=lambda *a: 5)
    with pytest.raises(rights.RightsError):  # refused before anything runs
        rights.write_elevated([(Path(r"\\wsl.localhost\U\settings.json"), "{}")], runner=lambda *a: 0)


def test_the_elevated_program_is_the_windowed_one(tmp_path, monkeypatch):
    gui = tmp_path / "clai-reopen-gui.exe"
    gui.write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "clai-reopen.exe"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert rights.elevated_program() == (str(gui), [])
    monkeypatch.setattr(sys, "frozen", False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
    (tmp_path / "pythonw.exe").write_bytes(b"")
    assert rights.elevated_program() == (str(tmp_path / "pythonw.exe"), ["-m", "clai_reopen"])


def _wsl_env():
    root = PureWindowsPath(r"\\wsl.localhost\Ubuntu")
    return SimpleNamespace(kind="wsl", distro="Ubuntu", fs_root=root, label="WSL · Ubuntu")


def test_writing_as_root_in_wsl():
    env = _wsl_env()
    path = PureWindowsPath(r"\\wsl.localhost\Ubuntu\root\.claude\settings.json")
    assert rights.native_path(env, path) == "/root/.claude/settings.json"
    calls = []

    def run(args, input_text=None, timeout=0):
        calls.append((args, input_text))
        return subprocess.CompletedProcess(args, 0, b"", b"")

    rights.write_as_root(env, path, '{"a": 1}\n', run=run)
    args, text = calls[0]
    assert args[:6] == ["-d", "Ubuntu", "-u", "root", "-e", "sh"] and args[9] == "/root/.claude/settings.json"
    assert text == '{"a": 1}\n'
    with pytest.raises(rights.RightsError, match="no space"):
        rights.write_as_root(env, path, "{}", run=lambda *a, **k: subprocess.CompletedProcess(a, 1, b"", b"no space"))
    with pytest.raises(rights.RightsError):
        rights.write_as_root(env, PureWindowsPath(r"\\wsl.localhost\Ubuntu\etc\passwd"), "x", run=run)
    with pytest.raises(rights.RightsError):
        rights.write_as_root(env, PureWindowsPath(r"\\wsl.localhost\Debian\root\settings.json"), "x", run=run)


@pytest.mark.skipif(not sys.platform.startswith("linux") or not shutil.which("sh"), reason="GNU stat (WSL)")
def test_the_wsl_script_keeps_owner_and_mode_and_backs_up(tmp_path):
    f = tmp_path / "settings.json"
    f.write_text("{}\n")
    os.chmod(f, 0o640)
    cp = subprocess.run(["sh", "-c", rights.WSL_ROOT_SCRIPT, "sh", str(f), "20261212-120000"],
                        input=b'{"a": 1}\n', capture_output=True)
    assert cp.returncode == 0, cp.stderr
    assert f.read_text() == '{"a": 1}\n' and stat.S_IMODE(f.stat().st_mode) == 0o640
    assert (tmp_path / "settings.json.clai-reopen-20261212-120000.bak").read_text() == "{}\n"
    assert not (tmp_path / "settings.json.clai-reopen.tmp").exists()
    new = tmp_path / "config.toml"  # a new file
    cp = subprocess.run(["sh", "-c", rights.WSL_ROOT_SCRIPT, "sh", str(new), "x"], input=b"a = 1\n",
                        capture_output=True)
    assert cp.returncode == 0 and new.read_text() == "a = 1\n"
    cp = subprocess.run(["sh", "-c", rights.WSL_ROOT_SCRIPT, "sh", str(tmp_path / "no" / "settings.json"), "x"],
                        input=b"", capture_output=True)
    assert cp.returncode == 3


# --- the questions in the window --------------------------------------------------------------------

class _Widget:
    def update(self):
        pass


def _denied(path, text="{}"):
    return hook.WriteDenied(Path(path), text, PermissionError(13, "denied"))


def test_windows_files_are_written_with_administrator_rights_after_asking(monkeypatch):
    from clai_reopen.gui import rightsui

    monkeypatch.setattr(rights, "method", lambda env: env.how)
    win = SimpleNamespace(how="uac", label="Windows")
    asked, elevated = [], []
    d1, d2 = _denied(r"C:\u\.claude\settings.json"), _denied(r"C:\u\.codex\config.toml")

    def elevate(items):
        elevated.append(items)
        return [str(items[0][0])], [f"{items[1][0]}: locked"]

    done, problems = rightsui.offer_more_rights(_Widget(), [(win, d1), (win, d2)],
                                                ask=lambda text: asked.append(text) or True, elevate=elevate)
    assert len(asked) == 1 and "these files" in asked[0] and "administrator" in asked[0]
    assert r"C:\u\.claude\settings.json" in asked[0] and r"C:\u\.codex\config.toml" in asked[0]
    assert elevated == [[(d1.path, d1.text), (d2.path, d2.text)]]
    assert done == [r"C:\u\.claude\settings.json"] and problems == [r"C:\u\.codex\config.toml: locked"]


def test_declining_or_cancelling_changes_nothing(monkeypatch):
    from clai_reopen.gui import rightsui

    monkeypatch.setattr(rights, "method", lambda env: env.how)
    win = SimpleNamespace(how="uac", label="Windows")
    d = _denied(r"C:\u\.claude\settings.json")

    def never(items):
        raise AssertionError("not asked to")

    done, problems = rightsui.offer_more_rights(_Widget(), [(win, d)], ask=lambda t: False, elevate=never)
    assert done == [] and problems == [f"Windows: {d}"]

    def cancelled(items):
        raise rights.Cancelled("The administrator prompt was cancelled, so nothing was changed.")

    done, problems = rightsui.offer_more_rights(_Widget(), [(win, d)], ask=lambda t: True, elevate=cancelled)
    assert done == [] and "cancelled" in problems[0]


def test_wsl_files_are_written_as_root_and_others_are_reported(monkeypatch):
    from clai_reopen.gui import rightsui

    monkeypatch.setattr(rights, "method", lambda env: env.how)
    wsl = SimpleNamespace(how="wsl-root", label="WSL · Ubuntu", distro="Ubuntu")
    mac = SimpleNamespace(how=None, label="macOS")
    dw, dm = _denied(r"\\wsl.localhost\Ubuntu\root\.claude\settings.json"), _denied("/Users/me/.claude/settings.json")
    asked, wrote = [], []
    done, problems = rightsui.offer_more_rights(
        _Widget(), [(wsl, dw), (mac, dm)], ask=lambda t: asked.append(t) or True,
        as_root=lambda env, path, text: wrote.append((env.distro, path, text)))
    assert len(asked) == 1 and "root" in asked[0] and "another user" in asked[0]
    assert wrote == [("Ubuntu", dw.path, dw.text)] and done == [str(dw.path)]
    assert problems == [f"macOS: {dm}"]


def test_the_way_depends_on_the_environment():
    assert rights.method(SimpleNamespace(kind="windows"), "win32") == "uac"
    assert rights.method(SimpleNamespace(kind="wsl", distro="U", fs_root=Path(".")), "win32") == "wsl-root"
    assert rights.method(SimpleNamespace(kind="wsl", distro="U", fs_root=None), "win32") is None
    assert rights.method(SimpleNamespace(kind="windows"), "linux") is None  # the app inside WSL
    assert rights.method(SimpleNamespace(kind="linux"), "linux") is None
