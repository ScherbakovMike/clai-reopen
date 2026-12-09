import shlex
import subprocess
from pathlib import Path

import pytest

from clai_reopen.launch import linux, template, tmux, windows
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
    assert windows.windows_inner(w, True, "pwsh")[-1] == f"& '{cmd}' " + expected.split(" ", 1)[1]
    assert windows.windows_inner(w, True, "cmd")[-len(expected.split()):] == expected.split()
    wsl = LaunchItem(WSL, SID, "/home/alice/p", "t", cmd=cmd, tool=tool)
    assert windows.wsl_inner(wsl, False)[-1] == expected


@pytest.mark.parametrize("tool,expected", [
    ("claude", f"claude --resume {SID} --fork-session"),
    ("codex", f"codex fork {SID}"),
])
def test_fork_command_per_tool(tool, expected):
    """A fork starts a new session from the conversation; every launcher runs the same arguments."""
    it = LaunchItem(LNX, SID, "/p", "t", cmd=tool, tool=tool, fork=True)
    assert it.command_line() == expected
    assert it.posix_command(True) == expected + " || true && exec /bin/bash -l"
    w = LaunchItem(WIN, SID, "C:\\p", "t", cmd=tool, tool=tool, fork=True)
    assert windows.windows_inner(w, True, "pwsh")[-1] == f"& '{tool}' " + expected.split(" ", 1)[1]
    assert windows.windows_inner(w, True, "cmd")[-len(expected.split()):] == expected.split()
    wsl = LaunchItem(WSL, SID, "/home/alice/p", "t", cmd=tool, tool=tool, fork=True)
    assert windows.wsl_inner(wsl, False)[-1] == expected
    tpl = template.render(["term", "-e", "{cmd}"], it, False)
    assert tpl == ["term", "-e", expected]


def test_antigravity_cannot_fork():
    from clai_reopen import tools

    assert tools.get("claude").can_fork and tools.get("codex").can_fork and not tools.get("agy").can_fork
    with pytest.raises(ValueError, match="can't fork"):
        LaunchItem(LNX, SID, "/p", "t", cmd="agy", tool="agy", fork=True)


def test_fork_tab_title_and_store(monkeypatch, store):
    """A fork's tab says so, and the original is not recorded as reopened: it was left as it was."""
    from clai_reopen import launch
    from clai_reopen.launch.spec import item_from_candidate
    from clai_reopen.model import Candidate

    cand = Candidate(env=LNX, session_id=SID, state="interrupted", cwd="/", title="Fix the build")
    assert item_from_candidate(cand, fork=True).title == "Fork: Fix the build"
    assert item_from_candidate(cand).title == "Fix the build"
    seen = []
    monkeypatch.setattr(launch, "launch_items", lambda items, cfg, dry_run=False: seen.extend(items) or ["opened"])
    launch.open_sessions([cand], {}, store=store, fork=True)
    assert [i.fork for i in seen] == [True]
    assert not store.load().get("reopened")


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
                     "-ExecutionPolicy", "Bypass", "-Command", f"& 'claude' --resume {SID}"]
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
    assert windows.windows_inner(it, False, "powershell") == [
        "powershell", "-NoLogo", "-ExecutionPolicy", "Bypass", "-Command", f"& 'claude' --resume {SID}"]


SPACED = "C:\\Users\\John O'Brien\\.local\\bin\\claude.exe"


def test_windows_commands_with_spaces_and_quotes_in_the_path():
    """8.3 names can be disabled, so the CLI path may hold spaces (and quotes)."""
    it = LaunchItem(WIN, SID, "C:\\p", "t", cmd=SPACED)
    ps = windows.windows_inner(it, True, "pwsh")
    assert ps[-1] == f"& 'C:\\Users\\John O''Brien\\.local\\bin\\claude.exe' --resume {SID}"
    curly = LaunchItem(WIN, SID, "C:\\p", "t", cmd="C:\\a\u2019b\\c.exe")
    assert curly.powershell_command().startswith("& 'C:\\a\u2019\u2019b\\c.exe'")  # also ends a '...' string
    # through wt: the -Command string is one argument without double quotes (wt strips those)
    argv = windows.build_wt_argv([it], shell="pwsh", wt="wt.exe")
    assert argv[-1] == ps[-1] and all('"' not in a for a in argv)
    # cmd: the path is its own argument; wt / list2cmdline wrap it in double quotes
    cmd = windows.windows_inner(it, True, "cmd")
    assert cmd == ["cmd", "/k", SPACED, "--resume", SID]
    assert f'"{SPACED}" --resume' in subprocess.list2cmdline(cmd)


def test_template_cmd_for_windows_items_uses_windows_quoting():
    it = LaunchItem(WIN, SID, "C:\\p", "t", cmd=SPACED)
    assert template.render(["wt", "cmd", "/k", "{cmd}"], it, True)[-1] == f'"{SPACED}" --resume {SID}'
    short = "C:\\Users\\ADMIN~1\\.local\\bin\\claude.exe"
    it2 = LaunchItem(WIN, SID, "C:\\p", "t", cmd=short)
    assert template.render(["{cmd}"], it2, True) == [f"{short} --resume {SID}"]  # no shell-style '...'


def test_template_values_are_substituted_once():
    it = LaunchItem(LNX, SID, "/w/{title}", "T")
    assert template.render(["{cwd}", "{title}"], it, False) == ["/w/{title}", "T"]


def test_wt_launch_failure_reports_every_session(monkeypatch):
    def boom(*a, **kw):
        raise FileNotFoundError("wt.exe not found")

    monkeypatch.setattr(windows.subprocess, "Popen", boom)
    items = [LaunchItem(WIN, SID, "C:\\p", "one"), LaunchItem(WSL, SID.replace("0f5b", "1f5b"), "/p", "two")]
    out = windows.launch_wt(items, True, "pwsh", "clai-reopen", wt="wt.exe")
    assert [r.split()[:2] for r in out] == [["ERROR", "0f5b9d6e:"], ["ERROR", "1f5b9d6e:"]]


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


def test_linux_terminal_from_an_absolute_path_and_dash_titles():
    it = LaunchItem(LNX, SID, "/w", "--fix the tests")
    argv = linux.build_argv("/opt/kitty/bin/kitty", it, keep_open=False)
    assert argv[0] == "/opt/kitty/bin/kitty" and "--directory" in argv  # kitty syntax, full path kept
    assert "--title=--fix the tests" in linux.build_argv("alacritty", it, keep_open=False)


def test_xfce_opens_all_sessions_as_tabs_of_one_window_in_one_call(monkeypatch):
    sid2 = SID.replace("0f5b", "1f5b")
    items = [LaunchItem(LNX, SID, "/home/bob/my proj", "one"), LaunchItem(LNX, sid2, "/w", "--two")]
    monkeypatch.setattr(linux, "has_display", lambda: True)
    calls = []
    monkeypatch.setattr(linux, "spawn", lambda argv, **kw: calls.append(argv))
    out = linux.launch(items, keep_open=False, preferred="xfce4-terminal")
    (argv,) = calls
    assert argv[:4] == ["xfce4-terminal", "--disable-server", "--title=one", "--working-directory=/home/bob/my proj"]
    assert argv[4] == f"--command={shlex.join(items[0].posix_argv(False))}"
    assert argv[5:8] == ["--tab", "--title=--two", "--working-directory=/w"] and sid2 in argv[8]
    assert len(argv) == 9
    assert len(out) == 2 and all(o.startswith("opened in xfce4-terminal") for o in out)


def test_detect_terminal_keeps_an_absolute_terminal_path(monkeypatch, tmp_path):
    exe = str(tmp_path / "kitty")
    monkeypatch.setenv("TERMINAL", exe)
    monkeypatch.setattr(linux.shutil, "which", lambda name: exe if name == exe else None)
    assert linux.detect_terminal() == exe


def test_tmux_commands():
    items = [LaunchItem(LNX, SID, "/a b", "one"), LaunchItem(LNX, SID, "/c", "two")]
    cmds = tmux.build_commands(items, keep_open=False, session_exists=False)
    assert cmds[0][:6] == ["tmux", "new-session", "-d", "-s", "clai-reopen", "-n"]
    assert ["-c", "/a b"] == cmds[0][7:9]
    assert cmds[1][:4] == ["tmux", "new-window", "-t", "clai-reopen:"]
    assert cmds[0][-1] == f"/bin/bash -l -i -c 'claude --resume {SID}'"


def test_tmux_escapes_formats_in_names_and_folders():
    """tmux expands formats in -n and -c, and #(...) would run a shell command."""
    it = LaunchItem(LNX, SID, "/w/#(id)", "#(touch /tmp/pwn) #{host}")
    cmd = tmux.build_commands([it], keep_open=False, session_exists=True)[0]
    assert cmd[cmd.index("-n") + 1] == "##(touch /tmp/pwn) ##{host}"
    assert cmd[cmd.index("-c") + 1] == "/w/##(id)"


def test_tmux_missing_gives_one_error_per_session(monkeypatch):
    monkeypatch.setattr(tmux.shutil, "which", lambda name: None)
    items = [LaunchItem(LNX, SID, "/a b", "one"), LaunchItem(LNX, SID.replace("0f5b", "1f5b"), "", "two")]
    out = tmux.launch(items, keep_open=True)
    assert len(out) == 2
    assert out[0].startswith("ERROR 0f5b9d6e: ") and f"cd '/a b' && claude --resume {SID}" in out[0]
    assert out[1].startswith("ERROR 1f5b9d6e: ") and "cd " not in out[1]


def test_failed_ids():
    from clai_reopen.launch import failed_ids

    assert failed_ids(["opened x", "note 0f5b9d6e: folder gone"]) == set()
    assert failed_ids(["ERROR 0f5b9d6e: tmux: boom", "opened"]) == {"0f5b9d6e"}
    assert failed_ids(["ERROR no terminal found"]) is None  # names no session: all of them failed


def test_open_sessions_does_not_mark_failed_launches_as_reopened(monkeypatch, store):
    from clai_reopen import launch
    from clai_reopen.model import Candidate

    cand = Candidate(env=LNX, session_id=SID, state="interrupted", cwd="/", title="t")
    monkeypatch.setattr(launch, "launch_items", lambda items, cfg, dry_run=False: ["ERROR no terminal at all"])
    launch.open_sessions([cand], {}, store=store)
    assert not store.load().get("reopened")
    monkeypatch.setattr(launch, "launch_items", lambda items, cfg, dry_run=False: ["opened"])
    launch.open_sessions([cand], {}, store=store)
    assert SID in store.load()["reopened"][LNX.env_id]


def test_template_render():
    it = LaunchItem(LNX, SID, "/w", "T")
    out = template.render(["kitty", "--directory", "{cwd}", "--title", "{title}", "sh", "-c", "{cmd}"], it, False)
    assert out == ["kitty", "--directory", "/w", "--title", "T", "sh", "-c", f"claude --resume {SID}"]
