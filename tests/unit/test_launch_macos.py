"""macOS launcher: Terminal.app through a self-deleting .command file, iTerm2 through osascript."""

import os
import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from clai_reopen.launch import macos
from clai_reopen.launch.spec import LaunchItem
from clai_reopen.model import Env

SID = "0f5b9d6e-1111-4c4c-9a9a-123456789abc"
MAC = Env("mac:m", "macos", "macOS", Path("/x"), Path("/h"), "/Users/me")


def item(cwd="/Users/me/it's a proj", title="Fix $HOME `x` \x1b[31m;", tool="claude", cmd="claude"):
    return LaunchItem(MAC, SID, cwd, title, cmd=cmd, tool=tool)


def test_command_script_quotes_everything():
    s = macos.command_script(item(), keep_open=True)
    lines = s.splitlines()
    assert lines[0] == "#!/bin/sh" and lines[2] == 'rm -f -- "$0"'
    assert lines[3] == "printf '\\033]0;%s\\007' 'Fix $HOME `x` [31m;'"  # control chars dropped, single-quoted
    assert lines[4] == "cd -- '/Users/me/it'\"'\"'s a proj' || exit 1"
    # through the interactive login shell, so a `claude` alias or shell function from ~/.zshrc works
    assert lines[5] == f"\"${{SHELL:-/bin/zsh}}\" -l -i -c 'claude --resume {SID}'"
    assert lines[6] == 'exec "${SHELL:-/bin/zsh}" -l'
    assert not macos.command_script(item(), keep_open=False).rstrip().endswith("-l")


def test_command_script_for_other_tools():
    assert f"codex resume {SID}" in macos.command_script(item(tool="codex", cmd="codex"), True)
    # quoted for the path, then again as the login shell's -c argument
    assert "-c " + shlex.quote(f"'/opt/my tools/agy' --conversation {SID}") in macos.command_script(
        item(tool="agy", cmd="/opt/my tools/agy"), True)


def test_write_command_file_is_private_and_executable(tmp_path, monkeypatch):
    monkeypatch.setattr(macos.tempfile, "tempdir", str(tmp_path))
    p = macos.write_command_file(item(), True)
    assert p.endswith(".command") and Path(p).read_text(encoding="utf-8").startswith("#!/bin/sh")
    if os.name == "posix":
        assert os.stat(p).st_mode & 0o777 == 0o700


def test_terminal_launch_uses_open_not_apple_events(tmp_path, monkeypatch):
    monkeypatch.setattr(macos.tempfile, "tempdir", str(tmp_path))
    calls = []
    monkeypatch.setattr(macos.subprocess, "run",
                        lambda argv, **kw: calls.append(argv) or SimpleNamespace(returncode=0, stderr=""))
    out = macos.launch([item(), item()], keep_open=True, preferred="terminal")
    assert out == [f"opened in Terminal: {SID[:8]}"] * 2
    assert all(c[:3] == ["open", "-a", "Terminal"] and c[3].endswith(".command") for c in calls)


def test_terminal_failure_is_reported_and_file_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(macos.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(macos.subprocess, "run",
                        lambda argv, **kw: SimpleNamespace(returncode=1, stderr="Unable to find application"))
    out = macos.launch([item()], keep_open=True, preferred="terminal")
    assert out[0].startswith(f"ERROR {SID[:8]}: Terminal could not be opened (Unable to find")
    assert not list(tmp_path.glob("*.command"))



TIMED_OUT = "_LSOpenURLsWithCompletionHandler() failed ... with error -1712 for the file x.command."


def test_timed_out_open_that_terminal_ran_later_is_not_opened_again(tmp_path, monkeypatch):
    """-1712 while Terminal is busy: it may still run the script (which deletes itself): no second copy."""
    monkeypatch.setattr(macos.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(macos, "RAN_WAIT_S", 0.5)
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        os.unlink(argv[3])  # Terminal handles the late event and the script deletes itself
        return SimpleNamespace(returncode=1, stderr=TIMED_OUT)

    monkeypatch.setattr(macos.subprocess, "run", run)
    assert macos.launch([item()], keep_open=True, preferred="terminal") == [f"opened in Terminal: {SID[:8]}"]
    assert len(calls) == 1


def test_timed_out_open_is_tried_again_when_the_script_did_not_run(tmp_path, monkeypatch):
    monkeypatch.setattr(macos.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(macos, "RAN_WAIT_S", 0.3)
    results = [SimpleNamespace(returncode=1, stderr=TIMED_OUT), SimpleNamespace(returncode=0, stderr="")]
    calls = []
    monkeypatch.setattr(macos.subprocess, "run", lambda argv, **kw: calls.append(argv) or results.pop(0))
    assert macos.launch([item()], keep_open=True, preferred="terminal") == [f"opened in Terminal: {SID[:8]}"]
    assert len(calls) == 2 and calls[0] == calls[1]


def test_open_that_keeps_timing_out_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(macos.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(macos, "RAN_WAIT_S", 0.1)
    calls = []
    monkeypatch.setattr(macos.subprocess, "run",
                        lambda argv, **kw: calls.append(argv) or SimpleNamespace(returncode=1, stderr=TIMED_OUT))
    out = macos.launch([item()], keep_open=True, preferred="terminal")
    assert out[0].startswith(f"ERROR {SID[:8]}: Terminal could not be opened") and len(calls) == macos.OPEN_ATTEMPTS
    assert not list(tmp_path.glob("*.command"))

def test_iterm_permission_refused_falls_back_to_terminal_once(tmp_path, monkeypatch):
    monkeypatch.setattr(macos.tempfile, "tempdir", str(tmp_path))
    calls = []

    def run(argv, **kw):
        calls.append(argv[0])
        if argv[0] == "osascript":
            return SimpleNamespace(returncode=1, stderr="Not authorized to send Apple events to iTerm. (-1743)")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(macos.subprocess, "run", run)
    out = macos.launch([item(), item(), item()], keep_open=True, preferred="iterm")
    assert calls == ["osascript", "open", "open", "open"]  # asked iTerm once, not once per session
    assert out[0].startswith("note: macOS did not allow controlling iTerm")
    assert out[1:] == [f"opened in Terminal: {SID[:8]}"] * 3


def test_iterm_unanswered_prompt_times_out_into_terminal(tmp_path, monkeypatch):
    monkeypatch.setattr(macos.tempfile, "tempdir", str(tmp_path))

    def run(argv, **kw):
        if argv[0] == "osascript":
            raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(macos.subprocess, "run", run)
    out = macos.launch([item()], keep_open=True, preferred="iterm")
    assert out[-1] == f"opened in Terminal: {SID[:8]}"


def test_iterm_argv_passes_values_as_arguments():
    argv = macos.iterm_argv(item())
    assert argv[:2] == ["osascript", "-e"] and "quoted form of theCwd" in argv[2]
    assert argv[3:] == ["/Users/me/it's a proj", f"claude --resume {SID}"]


@pytest.mark.parametrize("app", ["terminal", "iterm"])
def test_dry_run_runs_nothing(app, monkeypatch):
    monkeypatch.setattr(macos.subprocess, "run", lambda *a, **k: pytest.fail("ran something"))
    out = macos.launch([item()], keep_open=True, preferred=app, dry_run=True)
    assert len(out) == 1 and SID in out[0] and "it" in out[0]


def test_permission_errors_are_explained():
    msg = macos.explain_osascript_error("execution error: Not authorized to send Apple events to iTerm. (-1743)",
                                        "iterm")
    assert "Privacy & Security" in msg and "iTerm" in msg
    assert macos.explain_osascript_error("boom", "iterm") == "osascript: boom"
