"""The XDG autostart entry (Linux): what the desktop runs at sign-in."""

from clai_reopen import autostart


def test_the_entry_starts_the_agent_and_is_skipped_once_the_program_is_gone(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    msg = autostart._linux_enable(["/usr/bin/clai-reopen", "agent", "--autostart"])
    f = tmp_path / "autostart" / "clai-reopen.desktop"
    assert str(f) in msg
    lines = f.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "[Desktop Entry]"
    assert "Exec=/usr/bin/clai-reopen agent --autostart" in lines
    assert "TryExec=/usr/bin/clai-reopen" in lines  # after `apt remove`, no failing start at each sign-in
    assert "Type=Application" in lines and "Terminal=false" in lines


def test_a_path_with_spaces_is_quoted_in_exec(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    autostart._linux_enable(["/home/me/My Apps/clai-reopen/clai-reopen", "agent", "--autostart"])
    text = (tmp_path / "autostart" / "clai-reopen.desktop").read_text(encoding="utf-8")
    assert "Exec='/home/me/My Apps/clai-reopen/clai-reopen' agent --autostart\n" in text
    assert "TryExec=/home/me/My Apps/clai-reopen/clai-reopen\n" in text
