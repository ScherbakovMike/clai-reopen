import subprocess
from pathlib import Path

import pytest

from clai_reopen.launch import linux, macos, template, tmux, windows
from clai_reopen.launch.spec import LaunchItem
from clai_reopen.model import Env

SID = "0f5b9d6e-1111-4c4c-9a9a-123456789abc"
WIN = Env("win:pc", "windows", "Windows", Path("C:/x"), Path("C:/h"))
WSL = Env("wsl:Ubuntu:alice", "wsl", "WSL · Ubuntu", Path("//wsl/x"), Path("//wsl/h"), "/home/alice",
          distro="Ubuntu", user="alice", login_shell="/usr/bin/zsh")
LNX = Env("linux:m", "linux", "Linux", Path("/x"), Path("/h"), "/home/bob", login_shell="/bin/bash")


def test_invalid_session_id_rejected():
    with pytest.raises(ValueError):
        LaunchItem(WIN, "abc; rm -rf /", "C:\\", "t")


def test_posix_command_keep_open_avoids_semicolon():
    it = LaunchItem(LNX, SID, "/p", "t")
    assert it.posix_command(True) == f"claude --resume {SID} || true && exec /bin/bash -l"
    assert ";" not in it.posix_command(True)
    assert it.posix_command(False) == f"claude --resume {SID}"
    assert it.posix_argv(False) == ["/bin/bash", "-l", "-i", "-c", f"claude --resume {SID}"]
    odd = LaunchItem(LNX, SID, "/p", "t", cmd="/opt/my tools/claude")
    assert odd.posix_command(False).startswith("'/opt/my tools/claude' --resume")


@pytest.mark.parametrize("tool,cmd,expected", [
    ("claude", "claude", f"claude --resume {SID}"),
    ("codex", "codex", f"codex resume {SID}"),
    ("agy", "agy", f"agy --conversation {SID}"),
])
def test_resume_command_per_tool(tool, cmd, expected):
    it = LaunchItem(LNX, SID, "/p", "t", cmd=cmd, tool=tool)
    assert it.command_line() == expected
    assert it.posix_command(True) == expected + " || true && exec /bin/bash -l"
    w = LaunchItem(WIN, SID, "C:\\p", "t", cmd=cmd, tool=tool)
    assert windows.windows_inner(w, True, "pwsh")[-len(expected.split()):] == expected.split()
    wsl = LaunchItem(WSL, SID, "/home/alice/p", "t", cmd=cmd, tool=tool)
    assert windows.wsl_inner(wsl, False)[-1] == expected


@pytest.mark.parametrize("raw,expected", [
    ("plain", "plain"),
    ("a;b", "a\\;b"),
    ('say "hi"', "say 'hi'"),
    ("C:\\some dir\\", "C:\\some dir"),
    ("C:\\", "C:\\."),
    ("x || true && exec bash -l", "x || true && exec bash -l"),
])
def test_wt_safe(raw, expected):
    assert windows.wt_safe(raw) == expected


def test_wt_argv_mixed_windows_and_wsl():
    items = [
        LaunchItem(WIN, SID, "F:\\Dev\\my proj", "Fix; things"),
        LaunchItem(WSL, SID, "/home/alice/p 2", "wsl one"),
    ]
    argv = windows.build_wt_argv(items, keep_open=True, shell="pwsh", window="clai-reopen", wt="wt.exe")
    assert argv[:3] == ["wt.exe", "-w", "clai-reopen"]
    assert argv.count(";") == 1  # exactly one separator, between the two tabs
    first = argv[3:argv.index(";")]
    second = argv[argv.index(";") + 1:]
    assert first == ["nt", "--title", "Fix\\; things", "-d", "F:\\Dev\\my proj", "pwsh", "-NoLogo", "-NoExit",
                     "-Command", "claude", "--resume", SID]
    assert second[:3] == ["nt", "--title", "wsl one"]
    assert second[3] == "wsl.exe"  # no wt -d: WSL tabs get their cwd from wsl.exe --cd
    assert second[3:] ==["wsl.exe", "-d", "Ubuntu", "-u", "alice", "--cd", "/home/alice/p 2", "-e",
                          "/usr/bin/zsh", "-l", "-i", "-c", f"claude --resume {SID} || true && exec /usr/bin/zsh -l"]
    # no argument may contain an unescaped ';' or a double quote (wt mangles both)
    for a in argv:
        assert '"' not in a
        assert a == ";" or ";" not in a.replace("\\;", "")


def test_windows_inner_cmd_and_powershell():
    it = LaunchItem(WIN, SID, "C:\\p", "t")
    assert windows.windows_inner(it, True, "cmd") == ["cmd", "/k", "claude", "--resume", SID]
    assert windows.windows_inner(it, False, "powershell") == ["powershell", "-NoLogo", "-Command", "claude", "--resume", SID]


def test_console_dry_run():
    out = windows.launch_console([LaunchItem(WIN, SID, "C:\\p q", "t")], True, "pwsh", dry_run=True)
    assert out[0].endswith("(cwd=C:\\p q)")


@pytest.mark.parametrize("term", ["gnome-terminal", "ptyxis", "konsole", "xfce4-terminal", "kitty", "wezterm",
                                  "alacritty", "foot", "ghostty", "tilix", "x-terminal-emulator", "xterm"])
def test_linux_terminals_carry_cwd_and_command(term):
    it = LaunchItem(LNX, SID, "/home/bob/my proj", "title")
    argv = linux.build_argv(term, it, keep_open=True)
    assert argv[0] == term
    joined = subprocess.list2cmdline(argv)
    assert SID in joined
    if term not in ("x-terminal-emulator", "xterm"):
        assert any("/home/bob/my proj" in a for a in argv)


def test_tmux_commands():
    items = [LaunchItem(LNX, SID, "/a b", "one"), LaunchItem(LNX, SID, "/c", "two")]
    cmds = tmux.build_commands(items, keep_open=False, session_exists=False)
    assert cmds[0][:6] == ["tmux", "new-session", "-d", "-s", "clai-reopen", "-n"]
    assert ["-c", "/a b"] == cmds[0][7:9]
    assert cmds[1][:4] == ["tmux", "new-window", "-t", "clai-reopen:"]
    assert cmds[0][-1] == f"/bin/bash -l -i -c 'claude --resume {SID}'"


def test_macos_argv():
    it = LaunchItem(Env("mac:m", "macos", "macOS", Path("/x"), Path("/h")), SID, "/Users/me/my proj", "t")
    argv = macos.build_argv(it, True, "terminal")
    assert argv[0] == "osascript" and argv[3] == "/Users/me/my proj" and argv[4] == f"claude --resume {SID}"
    assert "quoted form of theCwd" in argv[2]
    assert "iTerm" in macos.build_argv(it, True, "iterm")[2]


def test_macos_permission_error_is_explained():
    msg = macos.explain_osascript_error("execution error: Not authorized to send Apple events to Terminal. (-1743)",
                                        "terminal")
    assert "Privacy & Security" in msg and "Terminal" in msg
    assert macos.explain_osascript_error("boom", "iterm") == "osascript: boom"


def test_template_render():
    it = LaunchItem(LNX, SID, "/w", "T")
    out = template.render(["kitty", "--directory", "{cwd}", "--title", "{title}", "sh", "-c", "{cmd}"], it, False)
    assert out == ["kitty", "--directory", "/w", "--title", "T", "sh", "-c", f"claude --resume {SID}"]
