import json
import os
import subprocess
from pathlib import Path

import pytest

from clai_reopen import hook
from clai_reopen.model import Env, RegistryEntry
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


@pytest.fixture(autouse=True)
def no_real_wsl(monkeypatch, tmp_path):
    """Unit tests never touch real distros: UNC stats and wsl.exe calls could boot one."""
    monkeypatch.setattr(wsl, "unc_root", lambda name: tmp_path / "unc" / name)

    def refuse(*a, **kw):
        raise AssertionError("a unit test tried to run wsl.exe")

    monkeypatch.setattr(wsl, "_run_wsl", refuse)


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


def _completed(rc: int, stdout: bytes = b"", stderr: bytes = b"") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["wsl.exe"], rc, stdout, stderr)


def _running_source(tmp_path, strict=False):
    distro = wsl.WslDistro(wsl.DistroInfo("Ubuntu"), running_before=True)
    distro.root = tmp_path / "distro"
    env = Env("wsl:Ubuntu:alice", "wsl", "WSL", distro.root / "x", distro.root / "home" / "alice", "/home/alice",
              distro="Ubuntu", user="alice")
    return wsl.WslSource(env, distro, strict=strict)


def test_probe_failure_does_not_make_sessions_dead(monkeypatch, tmp_path):
    """An empty answer (wsl.exe error) used to read as "nothing alive": live sessions offered twice."""
    msg = "Catastrophic failure\r\nError code: Wsl/Service/E_UNEXPECTED\r\n".encode("utf-16-le")
    monkeypatch.setattr(wsl, "_run_wsl", lambda *a, **kw: _completed(4294967295, b"", msg))
    src = _running_source(tmp_path)
    entries = [RegistryEntry(pid=7, session_id="s", cwd="/", started_at=1)]
    epoch, alive = src.epoch_and_liveness(entries)
    assert alive == {7: True} and epoch == src.distro.discovered_at
    assert src.liveness(entries, epoch) == {7: True}
    with pytest.raises(OSError, match="Catastrophic failure"):
        src.distro.probe([7])
    # the agent (strict) skips its snapshot instead of recording a guess
    with pytest.raises(OSError):
        _running_source(tmp_path, strict=True).epoch_and_liveness(entries)



def test_failed_probe_is_never_a_trusted_snapshot_even_with_a_known_epoch(monkeypatch, tmp_path):
    """With the distro's epoch already known (another user's source probed it), a failed probe used to
    leave epoch_fallback False: the guessed "all alive" was recorded as a snapshot."""
    src = _running_source(tmp_path)
    src.distro._epoch = 1_796_100_000_000
    monkeypatch.setattr(wsl, "_run_wsl", lambda *a, **kw: _completed(1, b"", b"boom"))
    epoch, alive = src.epoch_and_liveness([RegistryEntry(pid=7, session_id="s", cwd="/", started_at=1)])
    assert epoch == 1_796_100_000_000 and alive == {7: True}
    assert src.epoch_fallback is True

def test_probe_success_still_matches_processes(monkeypatch, tmp_path):
    text = ("btime 1796100000\n"
            "init 1 (init) S 0 1 1 0 -1 4194560 0 0 0 0 0 0 0 0 20 0 1 0 250 0 0\n"
            "clk 100\n")
    monkeypatch.setattr(wsl, "_run_wsl", lambda *a, **kw: _completed(0, text.encode()))
    epoch, alive = _running_source(tmp_path).epoch_and_liveness(
        [RegistryEntry(pid=7, session_id="s", cwd="/", started_at=1)])
    assert alive == {7: False} and epoch == 1796100000 * 1000 + 2500  # pid 7 is gone: really dead


def test_lock_probe_failure_is_unknown_not_free(monkeypatch, tmp_path):
    src = _running_source(tmp_path)
    lock = src.env.home / ".codex" / "a.lock"
    outside = tmp_path / "elsewhere.lock"
    monkeypatch.setattr(wsl, "_run_wsl", lambda *a, **kw: _completed(1))
    assert src.locked([lock, outside]) == {lock: None, outside: None}

    def boom(*a, **kw):
        raise subprocess.TimeoutExpired("wsl.exe", 45)

    monkeypatch.setattr(wsl, "_run_wsl", boom)
    assert src.locked([lock]) == {lock: None}
    answer = b"held /home/alice/.codex/a.lock\n"
    monkeypatch.setattr(wsl, "_run_wsl", lambda *a, **kw: _completed(0, answer))
    gone = src.env.home / ".codex" / "gone.lock"
    assert src.locked([lock, gone]) == {lock: True, gone: None}
    src.distro.running_before = False
    assert src.locked([lock]) == {lock: False}  # a stopped distro holds no locks


def test_wsl_list_error_text_is_not_a_distro(monkeypatch):
    monkeypatch.setattr(wsl, "_registry_distros", lambda: [])
    msg = ("Windows Subsystem for Linux has no installed distributions.\r\n"
           "Use 'wsl.exe --list --online' to list available distributions\r\n").encode("utf-16-le")
    monkeypatch.setattr(wsl, "_run_wsl", lambda *a, **kw: _completed(4294967295, msg))
    assert wsl.list_distros() == []
    assert wsl.running_distros() == set()
    # same text with exit 0 (older wsl.exe): lines with spaces are messages, not names
    monkeypatch.setattr(wsl, "_run_wsl", lambda *a, **kw: _completed(0, msg + "Debian\r\n".encode("utf-16-le")))
    assert [d.name for d in wsl.list_distros()] == ["Debian"]


def test_unreachable_distro_is_not_remembered_as_empty(monkeypatch, tmp_path, store):
    distro = wsl.WslDistro(wsl.DistroInfo("Ubuntu"), running_before=False)
    distro.root = tmp_path / "not-there"
    with pytest.raises(OSError):
        wsl.distro_sources(distro)
    monkeypatch.setattr(wsl, "list_distros", lambda: [wsl.DistroInfo("Ubuntu")])
    monkeypatch.setattr(wsl, "running_distros", lambda: set())
    assert wsl.wsl_sources({}, store) == []
    assert "Ubuntu" not in store.load().get("wsl_known", {})  # tried again next time, not skipped for 7 days


def test_distro_reachable_without_cli_is_remembered(monkeypatch, tmp_path, store):
    root = tmp_path / "unc" / "Ubuntu"
    (root / "etc").mkdir(parents=True)
    (root / "etc" / "passwd").write_text("root:x:0:0:root:/root:/bin/bash\n")
    monkeypatch.setattr(wsl, "list_distros", lambda: [wsl.DistroInfo("Ubuntu")])
    monkeypatch.setattr(wsl, "running_distros", lambda: set())
    assert wsl.wsl_sources({}, store) == []
    assert store.load()["wsl_known"]["Ubuntu"]["users"] == []


@pytest.mark.parametrize("env_filter,distro,expected", [
    (None, "Ubuntu", True),
    ("win:pc", "Ubuntu", False),
    ("win:", "Debian", False),
    ("linux:", "Ubuntu", False),
    ("wsl:ubuntu", "Ubuntu", True),
    ("wsl:Ubuntu", "Ubuntu-22.04", True),
    ("wsl:ubuntu:alice", "Ubuntu", True),
    ("wsl:debian", "Ubuntu", False),
    ("alice", "Ubuntu", True),  # could be the user part
    ("ubuntu:al", "Ubuntu", True),
    ("win:pc", "mywin", True),  # "wsl:mywin:pc..." does contain it
])
def test_distro_may_match(env_filter, distro, expected):
    assert wsl.distro_may_match(env_filter, distro) is expected


def test_env_filter_skips_distros_without_touching_them(monkeypatch, store):
    monkeypatch.setattr(wsl, "list_distros", lambda: [wsl.DistroInfo("Ubuntu")])
    monkeypatch.setattr(wsl, "running_distros", lambda: set())

    def touched(*a, **kw):
        raise AssertionError("distro touched")

    monkeypatch.setattr(wsl, "WslDistro", touched)
    assert wsl.wsl_sources({}, store, env_filter="win:pc") == []


def test_cmd_echo_reads_unicode_user_profile(monkeypatch):
    from clai_reopen.sources import wslhost

    seen = {}

    def run(argv, **kw):
        seen["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, "C:\\Users\\Михаил\r\n".encode("utf-16-le"), b"")

    monkeypatch.setattr(wslhost.subprocess, "run", run)
    assert wslhost._cmd_echo("USERPROFILE") == "C:\\Users\\Михаил"
    assert seen["argv"][1] == "/u"


def test_windows_host_probe_failure_keeps_sessions_alive(monkeypatch):
    from clai_reopen.sources import wslhost

    src = wslhost.WindowsHostSource(Env("win:pc", "windows", "Windows", Path("/mnt/c/x"), Path("/mnt/c/h")))
    monkeypatch.setattr(wslhost, "_powershell", lambda: "powershell.exe")
    monkeypatch.setattr(wslhost.subprocess, "run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 1, b"", b"interop failed"))
    entries = [RegistryEntry(pid=9, session_id="s", cwd="/", started_at=1)]
    assert src.epoch_and_liveness(entries)[1] == {9: True}
    assert src.liveness(entries, 0) == {9: True}
    assert src.locked([Path("/mnt/c/x.lock")]) == {Path("/mnt/c/x.lock"): None}
    probe = wslhost.parse_host_probe("epoch 133000000000000000\ntick 5000 1700000005000\npid 9 133000000000000001\n")
    assert probe["boot"] == 1700000000000 and probe["pids"] == {9: 133000000000000001}


def test_hook_status_survives_odd_hooks_values(tmp_path):
    p = tmp_path / "settings.json"
    for odd in ([{"a": 1}], {"SessionStart": {"x": 1}}, {"SessionStart": [{"hooks": "nope"}]}, None):
        p.write_text(json.dumps({"hooks": odd}))
        assert hook.is_installed(p) is False


def test_hook_install_accepts_a_bom(tmp_path):
    p = tmp_path / "settings.json"
    p.write_bytes(b"\xef\xbb\xbf" + json.dumps({"model": "opus"}).encode())
    hook.install(p, windows=True)
    data = json.loads(p.read_text(encoding="utf-8"))  # written back without the BOM
    assert data["model"] == "opus" and hook.is_installed(p)


def test_hook_install_writes_through_a_symlink(tmp_path):
    real = tmp_path / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_text('{"theme": "dark"}')
    link = tmp_path / "claude" / "settings.json"
    link.parent.mkdir()
    try:
        link.symlink_to(real)
    except (OSError, NotImplementedError):
        pytest.skip("no symlink permission")
    if os.name != "nt":
        real.chmod(0o600)
    hook.install(link, windows=False)
    assert link.is_symlink()  # the dotfiles link survives
    assert hook.is_installed(real) and json.loads(real.read_text())["theme"] == "dark"
    if os.name != "nt":
        assert real.stat().st_mode & 0o777 == 0o600
