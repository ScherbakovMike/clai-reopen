"""Start at login on macOS: which program the LaunchAgent runs."""
import sys
from pathlib import Path

from clai_reopen import autostart


def test_a_homebrew_copy_starts_the_app_not_the_versioned_command(tmp_path, monkeypatch):
    """Homebrew deletes Caskroom/clai-reopen/<version>/ at the next upgrade; the app in Applications stays."""
    home = tmp_path / "home"
    cli = tmp_path / "opt" / "homebrew" / "Caskroom" / "clai-reopen" / "0.6.2" / "clai-reopen" / "clai-reopen"
    cli.parent.mkdir(parents=True)
    cli.write_bytes(b"")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(cli))
    monkeypatch.setattr(sys, "platform", "darwin")
    # no app in either Applications folder: the command is all there is
    assert autostart.agent_command() == [str(cli), "agent", "--autostart"]
    app_exe = home / "Applications" / "clai-reopen.app" / "Contents" / "MacOS" / "clai-reopen"
    app_exe.parent.mkdir(parents=True)
    app_exe.write_bytes(b"")
    if not Path("/Applications/clai-reopen.app/Contents/MacOS/clai-reopen").is_file():
        assert autostart.agent_command() == [str(app_exe), "agent", "--autostart"]


def test_a_copy_outside_homebrew_starts_itself(tmp_path, monkeypatch):
    exe = tmp_path / "Downloads" / "clai-reopen" / "clai-reopen"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(sys, "platform", "darwin")
    assert autostart.agent_command() == [str(exe), "agent", "--autostart"]
