import json

import pytest

from clai_reopen import hook
from clai_reopen.model import RegistryEntry
from clai_reopen.sources import wsl
from clai_reopen.sysinfo import proc


def test_hook_install_into_missing_file(tmp_path):
    p = tmp_path / "settings.json"
    msg = hook.install(p, windows=False)
    assert "installed" in msg
    data = json.loads(p.read_text())
    start = data["hooks"]["SessionStart"][0]["hooks"][0]
    end = data["hooks"]["SessionEnd"][0]["hooks"][0]
    assert start["async"] is True and "shell" not in start
    assert end["timeout"] == 10 and hook.MARKER in end["command"]
    assert hook.is_installed(p)


def test_hook_install_preserves_other_settings_and_is_idempotent(tmp_path):
    p = tmp_path / "settings.json"
    other = {"type": "command", "command": "echo mine"}
    p.write_text(json.dumps({"model": "opus", "hooks": {"SessionStart": [{"matcher": "startup", "hooks": [other]}],
                                                         "PreToolUse": [{"matcher": "Bash", "hooks": [other]}]}}))
    hook.install(p, windows=True)
    hook.install(p, windows=True)
    data = json.loads(p.read_text())
    assert data["model"] == "opus"
    ours = [h for g in data["hooks"]["SessionStart"] for h in g["hooks"] if hook.MARKER in h["command"]]
    assert len(ours) == 1 and ours[0]["shell"] == "powershell"
    assert data["hooks"]["SessionStart"][0]["hooks"] == [other]
    assert data["hooks"]["PreToolUse"][0]["hooks"] == [other]
    assert list(tmp_path.glob("settings.json.clai-reopen-*.bak"))

    hook.uninstall(p)
    data = json.loads(p.read_text())
    assert data == {"model": "opus", "hooks": {"SessionStart": [{"matcher": "startup", "hooks": [other]}],
                                               "PreToolUse": [{"matcher": "Bash", "hooks": [other]}]}}
    assert "not installed" in hook.uninstall(p)


def test_hook_uninstall_removes_empty_hooks_key(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text('{"theme": "dark"}')
    hook.install(p, windows=False)
    hook.uninstall(p)
    assert json.loads(p.read_text()) == {"theme": "dark"}


def test_hook_refuses_invalid_json(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text("{ oops")
    with pytest.raises(hook.HookError):
        hook.install(p, windows=False)
    assert p.read_text() == "{ oops"


def test_posix_hook_command_shape():
    assert hook.POSIX_CMD.startswith('d="$HOME/.clai-reopen/events"')
    assert "cat >" in hook.POSIX_CMD


def test_decode_wsl_output():
    raw = "Ubuntu\r\nDebian\r\n".encode("utf-16-le")
    assert wsl.decode_wsl_output(raw).split() == ["Ubuntu", "Debian"]
    assert wsl.decode_wsl_output(b"Ubuntu\n").split() == ["Ubuntu"]
    assert wsl.decode_wsl_output(b"") == ""


def test_parse_passwd():
    text = ("root:x:0:0:root:/root:/bin/bash\n"
            "daemon:x:1:1::/usr/sbin:/usr/sbin/nologin\n"
            "alice:x:1000:1000:,,,:/home/alice:/usr/bin/zsh\n"
            "nobody:x:65534:65534::/nonexistent:/usr/sbin/nologin\n")
    users = wsl.parse_passwd(text)
    assert [(u.name, u.home, u.shell) for u in users] == [("root", "/root", "/bin/bash"),
                                                          ("alice", "/home/alice", "/usr/bin/zsh")]


STAT = "4242 (claude (main)) S 1 4242 4242 0 -1 4194560 100 0 0 0 5 3 0 0 20 0 11 0 987654 123 456"


def test_stat_starttime_with_spaces_and_parens_in_comm():
    assert proc.stat_starttime_ticks(STAT) == 987654
    assert proc.stat_starttime_ticks("garbage") is None


def test_parse_probe():
    text = ("btime 1796100000\n"
            "init 1 (init) S 0 1 1 0 -1 4194560 0 0 0 0 0 0 0 0 20 0 1 0 250 0 0\n"
            "clk 100\n"
            f"pid 4242\t{STAT}\t/home/a/.local/share/claude/versions/2.1.333 --resume x \n")
    r = wsl.parse_probe(text)
    assert r.btime == 1796100000 and r.clk == 100
    assert r.epoch_ms == 1796100000 * 1000 + 2500
    assert r.procs[4242][0] == 987654 and "claude" in r.procs[4242][1]


def test_linux_match():
    btime, clk = 1796100000, 100
    start_ms = btime * 1000 + 987654 * 10
    e = RegistryEntry(pid=4242, session_id="s", cwd="/", started_at=start_ms + 3000)
    assert proc.linux_match(e, 987654, btime, clk, "claude --x")
    assert not proc.linux_match(e, 987654, btime, clk, "/usr/bin/python3 other")  # pid reused by another program
    e2 = RegistryEntry(pid=4242, session_id="s", cwd="/", started_at=start_ms + 3_600_000)
    assert not proc.linux_match(e2, 987654, btime, clk, "claude")  # same pid, different process
    e3 = RegistryEntry(pid=4242, session_id="s", cwd="/", started_at=0, proc_start="987654")
    assert proc.linux_match(e3, 987654, btime, clk, "claude")
    assert not proc.linux_match(e, None, btime, clk, "claude")


def test_distro_sources_finds_users_with_claude(tmp_path):
    root = tmp_path / "distro"
    (root / "etc").mkdir(parents=True)
    (root / "etc" / "passwd").write_text("root:x:0:0:root:/root:/bin/bash\n"
                                         "alice:x:1000:1000::/home/alice:/usr/bin/zsh\n"
                                         "bob:x:1001:1001::/home/bob:/bin/bash\n")
    (root / "home" / "alice" / ".claude" / "projects").mkdir(parents=True)
    (root / "home" / "alice" / ".local" / "bin").mkdir(parents=True)
    (root / "home" / "alice" / ".local" / "bin" / "claude").write_text("")
    (root / "home" / "bob").mkdir(parents=True)  # no Claude
    (root / "root").mkdir()
    distro = wsl.WslDistro(wsl.DistroInfo("Ubuntu"), running_before=False)
    distro.root = root
    srcs = wsl.distro_sources(distro)
    assert len(srcs) == 1
    env = srcs[0].env
    assert (env.env_id, env.kind, env.user, env.login_shell, env.native_home) == (
        "wsl:Ubuntu:alice", "wsl", "alice", "/usr/bin/zsh", "/home/alice")
    assert env.claude_dir == root / "home" / "alice" / ".claude"
    assert env.reachable_path("/home/alice/proj x") == root / "home" / "alice" / "proj x"
    assert srcs[0].claude_command() == "/home/alice/.local/bin/claude"
    # Linux copies are preferred; without one the bare name is left to the login shell
    (root / "usr" / "local" / "bin").mkdir(parents=True)
    (root / "usr" / "local" / "bin" / "codex").write_text("")
    assert srcs[0].tool_command("codex") == "/usr/local/bin/codex"
    assert srcs[0].tool_command("agy") == "agy"
    assert srcs[0].was_stopped
    # a stopped distro: everything in its registry is dead, epoch = discovery time
    epoch, alive = srcs[0].epoch_and_liveness([RegistryEntry(pid=5, session_id="s", cwd="/")])
    assert alive == {5: False} and epoch == distro.discovered_at


def test_windows_path_to_wsl():
    assert wsl.windows_path_to_wsl("C:\\Users\\Bob Smith") == "/mnt/c/Users/Bob Smith"
    assert wsl.windows_path_to_wsl("/already/linux") == "/already/linux"


def test_parse_etime():
    assert proc.parse_etime("05:07") == 307
    assert proc.parse_etime("1:02:03") == 3723
    assert proc.parse_etime("2-01:00:00") == 2 * 86400 + 3600
