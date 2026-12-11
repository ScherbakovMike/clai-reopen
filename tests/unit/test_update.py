"""New versions (update.py): the check, the download and its checksum, installing, restarting."""

from __future__ import annotations

import io
import json
import os
import shlex
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from clai_reopen import __version__, instance, update

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e" / "update"))
from fake_github import FakeGitHub  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def github(tmp_path, monkeypatch):
    """A local GitHub with release 9.0.0 holding a small file per platform."""
    files = {}
    for plat, ext in (("windows-x64", "msi"), ("windows-x64", "zip"), ("linux-x64", "tar.gz"),
                      ("linux-x64", "deb"), ("linux-x64", "rpm"), ("macos-arm64", "zip"), ("macos-x64", "zip")):
        name = f"clai-reopen-9.0.0-{plat}.{ext}"
        (tmp_path / name).write_bytes(f"contents of {name}".encode() * 50)
        files[name] = tmp_path / name
    with FakeGitHub("9.0.0", files) as srv:
        monkeypatch.setenv(update.API_ENV, srv.api_url)
        yield srv


# -- versions --------------------------------------------------------------------------------------
@pytest.mark.parametrize("cand, cur, newer", [
    ("0.3.0", "0.2.0", True), ("v0.10.0", "0.9.9", True), ("0.2.1", "0.2.0", True), ("1.0", "0.9.9", True),
    ("0.2.0", "0.2.0", False), ("0.2.0", "0.2.0+dev.abc1234", False), ("0.1.9", "0.2.0", False),
    ("0.3.0", "0.3.0.0", False), ("latest", "0.2.0", False), ("0.3.0", "garbage", False),
])
def test_is_newer(cand, cur, newer):
    assert update.is_newer(cand, cur) is newer


def test_a_release_from_the_api_and_back():
    data = {"tag_name": "v0.3.0", "html_url": "https://x/rel", "body": "notes",
            "assets": [{"name": "a.zip", "browser_download_url": "https://x/a.zip", "size": 5,
                        "digest": "sha256:" + "AB" * 32}, {"name": "b.zip", "browser_download_url": "u"}]}
    rel = update.Release.from_api(data)
    assert (rel.version, rel.tag, rel.page, rel.notes) == ("0.3.0", "v0.3.0", "https://x/rel", "notes")
    assert rel.asset("a.zip").sha256 == "ab" * 32 and rel.asset("b.zip").sha256 is None
    assert update.Release.from_json(json.loads(json.dumps(rel.to_json()))) == rel
    with pytest.raises(update.UpdateError):
        update.Release.from_api({"tag_name": "nightly"})


# -- checking ----------------------------------------------------------------------------------------
def test_check_asks_github_every_few_hours(github):
    assert update.CHECK_INTERVAL_S <= 6 * 3600  # 0.3.0 waited a day: a new release showed up that late
    rel = update.check(now=1000.0, current="0.2.0")
    assert rel is not None and rel.version == "9.0.0"
    assert len(github.requests) == 1
    assert update.check(now=1000.0 + 3600, current="0.2.0").version == "9.0.0"  # from the last check
    assert len(github.requests) == 1
    update.check(now=1000.0 + update.CHECK_INTERVAL_S + 1, current="0.2.0")  # later: asks again,
    path, etag = github.requests[-1]
    assert len(github.requests) == 2 and etag  # with the ETag (an unchanged answer is a cheap 304)
    update.check(force=True, now=1000.0 + update.CHECK_INTERVAL_S + 2, current="0.2.0")
    assert len(github.requests) == 3
    assert update.check(now=1000.0 + 5, current="9.0.0") is None  # up to date: nothing to offer


def test_at_start_it_asks_unless_it_did_within_the_hour(github):
    update.check(now=1000.0, current="0.2.0")
    update.check(max_age=update.START_CHECK_AGE_S, now=1000.0 + 600, current="0.2.0")  # started again soon
    assert len(github.requests) == 1
    update.check(max_age=update.START_CHECK_AGE_S, now=1000.0 + update.START_CHECK_AGE_S + 1, current="0.2.0")
    assert len(github.requests) == 2  # an hour on: a sign-in or a launch asks, well before CHECK_INTERVAL_S


def test_a_failed_background_check_is_quiet_and_a_forced_one_says_why(github):
    update.check(now=1000.0, current="0.2.0")
    github.rate_limited = True
    rel = update.check(now=1000.0 + update.CHECK_INTERVAL_S + 1, current="0.2.0")
    assert rel is not None and rel.version == "9.0.0"  # the last answer still stands
    with pytest.raises(update.UpdateError, match="limit"):
        update.check(force=True, current="0.2.0")


def test_no_network_in_tests_by_default():
    # conftest points the updater at a closed local port: an accidental check fails at once
    with pytest.raises(update.UpdateError, match="reach GitHub"):
        update.fetch_latest(timeout=5)


def test_skip_and_notify_once():
    assert update.should_notify("9.0.0")
    update.mark_notified("9.0.0")
    assert not update.should_notify("9.0.0") and update.should_notify("9.1.0")
    update.skip("9.1.0")
    assert update.is_skipped("9.1.0") and not update.should_notify("9.1.0") and not update.is_skipped("9.2.0")


# -- downloading --------------------------------------------------------------------------------------
def test_download_checks_the_published_sha256(github):
    rel = update.check(force=True, current="0.2.0")
    asset = rel.asset("clai-reopen-9.0.0-linux-x64.tar.gz")
    seen = []
    f = update.download(rel, asset, lambda done, total: seen.append((done, total)))
    assert f.read_bytes() == github.files[asset.name].read_bytes()
    assert seen and seen[-1][0] == seen[-1][1] == asset.size


def test_a_download_that_does_not_match_its_checksum_is_thrown_away(github):
    github.wrong_digest = True
    rel = update.check(force=True, current="0.2.0")
    with pytest.raises(update.UpdateError, match="checksum"):
        update.download(rel, rel.asset("clai-reopen-9.0.0-windows-x64.msi"))
    assert not any(update.updates_dir().iterdir())


def test_without_digests_the_sha256sums_file_is_used(github):
    github.digests = False
    rel = update.check(force=True, current="0.2.0")
    asset = rel.asset("clai-reopen-9.0.0-windows-x64.msi")
    assert asset.sha256 is None
    assert update.download(rel, asset).exists()
    rel.assets = [a for a in rel.assets if not a.name.endswith("SHA256SUMS.txt")]
    with pytest.raises(update.UpdateError, match="no checksum"):
        update.download(rel, asset)


def test_only_this_projects_downloads(monkeypatch):
    monkeypatch.delenv(update.API_ENV)
    assert update.allowed_download(update.DOWNLOAD_PREFIX + "v1.0.0/clai-reopen-1.0.0-linux-x64.tar.gz")
    assert not update.allowed_download("https://github.com/someone/else/releases/download/v1/x.tar.gz")
    assert not update.allowed_download("http://127.0.0.1:1234/download/x")
    monkeypatch.setenv(update.API_ENV, "http://127.0.0.1:1234/repos/x/releases/latest")
    assert update.allowed_download("http://127.0.0.1:1234/download/x")
    assert not update.allowed_download("http://127.0.0.1:9999/download/x")


# -- what to install ----------------------------------------------------------------------------------
@pytest.mark.parametrize("plat, machine, kind, name", [
    ("win32", "AMD64", "msi", "clai-reopen-9.0.0-windows-x64.msi"),
    ("win32", "AMD64", "portable", "clai-reopen-9.0.0-windows-x64.zip"),
    ("linux", "x86_64", "portable", "clai-reopen-9.0.0-linux-x64.tar.gz"),
    ("linux", "x86_64", "deb", "clai-reopen-9.0.0-linux-x64.deb"),
    ("linux", "x86_64", "rpm", "clai-reopen-9.0.0-linux-x64.rpm"),
    ("linux", "aarch64", "portable", None),
    ("darwin", "arm64", "portable", "clai-reopen-9.0.0-macos-arm64.zip"),
    ("darwin", "x86_64", "portable", "clai-reopen-9.0.0-macos-x64.zip"),
])
def test_asset_names(monkeypatch, plat, machine, kind, name):
    monkeypatch.setattr(sys, "platform", plat)
    monkeypatch.setattr(update.platform, "machine", lambda: machine)
    assert update.asset_name("9.0.0", kind) == name


def test_plans(github, monkeypatch, tmp_path):
    rel = update.check(force=True, current="0.2.0")
    assert update.install_kind() == "manual"  # tests run from Python, not a built program
    plan = update.plan_for(rel)
    assert not plan.automatic and "pipx upgrade" in plan.reason
    monkeypatch.setattr(update, "platform_id", lambda: "linux-x64")
    monkeypatch.setattr(update, "program_path", lambda: tmp_path / "clai-reopen")
    plan = update.plan_for(rel, "portable")
    assert plan.automatic and plan.asset.name == "clai-reopen-9.0.0-linux-x64.tar.gz"
    assert str(tmp_path) in plan.describe()
    assert update.plan_for(rel, "deb").asset.name.endswith(".deb")
    monkeypatch.setattr(update, "platform_id", lambda: "windows-x64")
    assert "installer" in update.plan_for(rel, "msi").describe()
    monkeypatch.setattr(update, "platform_id", lambda: "linux-arm64")
    assert "no download for this system" in update.plan_for(rel, "portable").reason


def test_the_msi_marker_is_what_the_installer_writes():
    wxs = (ROOT / "packaging" / "msi" / "clai-reopen.wxs").read_text("utf-8")
    assert f'Key="{update.MSI_MARKER_KEY}" Name="gui"' in wxs


def test_package_commands(monkeypatch, tmp_path):
    f = tmp_path / "x.deb"
    tools = {"apt-get": "/usr/bin/apt-get", "pkexec": "/usr/bin/pkexec", "sudo": "/usr/bin/sudo",
             "dnf": "/usr/bin/dnf"}
    monkeypatch.setattr(update.shutil, "which", lambda n: tools.get(n))
    monkeypatch.setattr(update.os, "geteuid", lambda: 1000, raising=False)
    assert update.package_command(f, "deb", gui=True) == ["/usr/bin/pkexec", "/usr/bin/apt-get", "install", "-y",
                                                          str(f)]
    monkeypatch.setattr(sys, "stdin", None)
    assert update.package_command(f, "rpm")[:3] == ["sudo", "-n", "/usr/bin/dnf"]
    monkeypatch.setattr(update.os, "geteuid", lambda: 0, raising=False)
    assert update.package_command(f, "rpm") == ["/usr/bin/dnf", "install", "-y", str(f)]
    del tools["dnf"]
    tools["zypper"] = "/usr/bin/zypper"
    assert "--allow-unsigned-rpm" in update.package_command(f, "rpm")


@pytest.fixture
def no_password_prompt(monkeypatch, tmp_path):
    """A desktop without pkexec (openSUSE doesn't install it) where sudo needs the user's password."""
    monkeypatch.setenv("CLAI_REOPEN_STATE_DIR", str(tmp_path / "state"))
    tools = {"zypper": "/usr/bin/zypper", "sudo": "/usr/bin/sudo"}
    monkeypatch.setattr(update.shutil, "which", lambda n: tools.get(n))
    monkeypatch.setattr(update.os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(sys, "stdin", None)
    runs = []

    def run(cmd, **kw):
        runs.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 1, "", "sudo: a password is required\n")

    monkeypatch.setattr(update.subprocess, "run", run)
    from clai_reopen.launch import envclean
    from clai_reopen.launch import linux as terminals

    monkeypatch.setattr(terminals, "detect_terminal", lambda preferred="auto": "konsole")
    monkeypatch.setattr(terminals, "has_display", lambda: True)
    opened = []
    result = {"code": "0"}

    def spawn(argv, **kw):  # the terminal's shell: sudo ran and wrote its exit code
        opened.append(argv)
        if result["code"] is not None:
            (update.updates_dir() / "install-status").write_text(result["code"] + "\n")

    monkeypatch.setattr(envclean, "spawn", spawn)
    return {"file": tmp_path / "clai-reopen-0.3.0-linux-x64.rpm", "runs": runs, "opened": opened,
            "result": result, "tools": tools}


def test_without_a_password_prompt_sudo_asks_in_a_terminal(no_password_prompt):
    t = no_password_prompt
    update.install_package(t["file"], "rpm", gui=True)
    (cmd, kw), = t["runs"]
    assert cmd[:3] == ["sudo", "-n", "/usr/bin/zypper"] and kw["env"]["LC_ALL"] == "C"  # its message, readable
    (argv,) = t["opened"]
    assert argv[:2] == ["konsole", "--new-tab"] and argv[-3:-1] == ["sh", "-c"]
    tool = ["/usr/bin/zypper", "--non-interactive", "install", "--allow-unsigned-rpm", str(t["file"])]
    assert f"sudo {shlex.join(tool)};" in argv[-1]
    assert not (update.updates_dir() / "install-status").exists()


def test_a_failed_or_abandoned_install_in_the_terminal_says_what_to_run(no_password_prompt):
    t = no_password_prompt
    t["result"]["code"] = "1"
    with pytest.raises(update.UpdateError, match="sudo exit code 1.*sudo /usr/bin/zypper"):
        update.install_package(t["file"], "rpm", gui=True)
    t["result"]["code"] = None  # the window was closed without an answer
    with pytest.raises(update.UpdateError, match="nothing happened"):
        update.install_in_terminal(["/usr/bin/zypper", "install", str(t["file"])], wait=0.2)


def test_without_a_terminal_or_from_the_command_line_it_says_what_to_run(no_password_prompt, monkeypatch):
    t = no_password_prompt
    with pytest.raises(update.UpdateError, match="needs your password.*sudo /usr/bin/zypper"):
        update.install_package(t["file"], "rpm", gui=False)  # `clai-reopen update` without a terminal
    from clai_reopen.launch import linux as terminals

    monkeypatch.setattr(terminals, "detect_terminal", lambda preferred="auto": None)
    with pytest.raises(update.UpdateError, match="needs your password"):
        update.install_package(t["file"], "rpm", gui=True)
    assert t["opened"] == []


def test_pkexec_without_a_password_agent_falls_back_to_the_terminal(no_password_prompt, monkeypatch):
    t = no_password_prompt
    t["tools"]["pkexec"] = "/usr/bin/pkexec"
    monkeypatch.setattr(update.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 127))
    update.install_package(t["file"], "rpm", gui=True)
    assert len(t["opened"]) == 1
    monkeypatch.setattr(update.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 126))
    with pytest.raises(update.UpdateError, match="cancelled"):  # 126: the dialog was there and was cancelled
        update.install_package(t["file"], "rpm", gui=True)
    assert len(t["opened"]) == 1


# -- portable copies -----------------------------------------------------------------------------------
def _archive(path: Path, files: dict[str, bytes]) -> Path:
    if path.name.endswith(".zip"):
        with zipfile.ZipFile(path, "w") as z:
            for n, data in files.items():
                z.writestr(n, data)
    else:
        with tarfile.open(path, "w:gz") as t:
            for n, data in files.items():
                info = tarfile.TarInfo(n)
                info.size, info.mode = len(data), 0o755
                t.addfile(info, io.BytesIO(data))
    return path


@pytest.mark.parametrize("ext", ["zip", "tar.gz"])
def test_extract_refuses_paths_outside_the_folder(tmp_path, ext):
    if ext == "zip" and sys.platform == "darwin":
        pytest.skip("macOS unpacks with ditto")
    good = _archive(tmp_path / f"good.{ext}", {"clai-reopen/clai-reopen": b"new", "clai-reopen/README.md": b"r"})
    root = update.extract(good, tmp_path / "out")
    assert (root / "clai-reopen").read_bytes() == b"new"
    bad = _archive(tmp_path / f"bad.{ext}", {"clai-reopen/x": b"", "../evil": b"x"})
    with pytest.raises(update.UpdateError, match="unexpected"):
        update.extract(bad, tmp_path / "out2")


@pytest.fixture
def portable(tmp_path, monkeypatch):
    """A portable Windows-style copy in tmp_path/app, and an archive of the next version."""
    if sys.platform == "darwin":
        pytest.skip("macOS unpacks with ditto")
    app = tmp_path / "app"
    app.mkdir()
    for n in ("clai-reopen.exe", "clai-reopen-gui.exe", "README.md"):
        (app / n).write_bytes(b"old " + n.encode())
    archive = _archive(tmp_path / "clai-reopen-9.0.0-windows-x64.zip",
                       {f"clai-reopen/{n}": b"new " + n.encode()
                        for n in ("clai-reopen.exe", "clai-reopen-gui.exe", "README.md", "LICENSE")})
    monkeypatch.setattr(update, "program_path", lambda: app / "clai-reopen-gui.exe")
    checked = []
    monkeypatch.setattr(update, "_check_installed", lambda prog, v: checked.append((prog.name, v)))
    return app, archive, checked


def test_a_portable_update_swaps_the_programs_and_keeps_the_old_ones(portable):
    app, archive, checked = portable
    names = update.swap_portable(archive, app, "9.0.0")
    assert sorted(names) == ["clai-reopen-gui.exe", "clai-reopen.exe"]
    assert checked == [("clai-reopen.exe", "9.0.0")]  # the new console program was asked its version first
    assert (app / "clai-reopen.exe").read_bytes() == b"new clai-reopen.exe"
    assert (app / "clai-reopen-gui.exe.old").read_bytes() == b"old clai-reopen-gui.exe"
    assert (app / "README.md").read_bytes() == b"old README.md"  # only the programs: never someone else's files
    assert not (app / "LICENSE").exists()
    assert not [p for p in app.iterdir() if p.name.startswith(".clai-reopen-update")]


def test_a_failed_swap_puts_the_old_version_back(portable, monkeypatch):
    app, archive, _ = portable
    real = Path.rename

    def rename(self, target):
        if self.name == "clai-reopen.exe" and ".clai-reopen-update" in str(self):
            raise OSError("in use")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    with pytest.raises(update.UpdateError, match="Couldn't replace"):
        update.swap_portable(archive, app, "9.0.0")
    assert sorted(p.name for p in app.iterdir()) == ["README.md", "clai-reopen-gui.exe", "clai-reopen.exe"]
    assert (app / "clai-reopen-gui.exe").read_bytes() == b"old clai-reopen-gui.exe"


def test_a_download_that_reports_another_version_is_not_installed(portable, monkeypatch):
    app, archive, _ = portable

    def refuse(prog, v):
        raise update.UpdateError("reports 8.0.0")

    monkeypatch.setattr(update, "_check_installed", refuse)
    with pytest.raises(update.UpdateError, match="8.0.0"):
        update.swap_portable(archive, app, "9.0.0")
    assert (app / "clai-reopen.exe").read_bytes() == b"old clai-reopen.exe"


def test_the_next_start_removes_the_old_programs(portable, monkeypatch):
    app, archive, _ = portable
    update.swap_portable(archive, app, "9.0.0")
    update.updates_dir().mkdir(parents=True)
    (update.updates_dir() / f"clai-reopen-{__version__}-windows-x64.zip").write_bytes(b"installed")
    (update.updates_dir() / "clai-reopen-0.0.1-windows-x64.msi").write_bytes(b"an older installer")
    (update.updates_dir() / "clai-reopen-99.0.0-windows-x64.msi").write_bytes(b"not yet installed")
    monkeypatch.setattr(update, "frozen", lambda: True)
    update.cleanup_after_update()
    assert not list(app.glob("*.old*"))
    assert [p.name for p in update.updates_dir().iterdir()] == ["clai-reopen-99.0.0-windows-x64.msi"]


def test_the_installer_of_this_version_stays_for_repairs(github, monkeypatch):
    # Windows Installer reads the .msi it installed from again to repair; deleted, a repair fails (1706)
    folder = update.updates_dir()
    folder.mkdir(parents=True)
    mine = folder / f"clai-reopen-{__version__}-windows-x64.msi"
    mine.write_bytes(b"installed from here")
    (folder / "msi-update.log").write_text("log")
    monkeypatch.setattr(update, "frozen", lambda: True)
    update.cleanup_after_update()
    assert mine.exists()
    rel = update.check(force=True, current="0.2.0")
    asset = rel.asset("clai-reopen-9.0.0-windows-x64.msi")
    update.download(rel, asset)  # a new download clears the folder, but not this
    assert sorted(p.name for p in folder.iterdir()) == sorted([mine.name, asset.name])
    update.remove_downloads()  # the uninstall
    assert not folder.exists()


def test_install_portable_end_to_end(github, portable, monkeypatch):
    """The whole path through the stand-in GitHub: check, download, verify, swap."""
    app, archive, _ = portable
    github.files = {archive.name: archive}
    monkeypatch.setattr(update, "install_kind", lambda: "portable")
    monkeypatch.setattr(update, "platform_id", lambda: "windows-x64")
    rel = update.check(force=True, current="0.2.0")
    plan = update.plan_for(rel)
    assert plan.kind == "portable" and plan.automatic
    assert update.install(plan, update.download(rel, plan.asset), rel.version) == "installed"
    assert (app / "clai-reopen-gui.exe").read_bytes() == b"new clai-reopen-gui.exe"


# -- restarting ----------------------------------------------------------------------------------------
def test_restart_commands(monkeypatch, tmp_path):
    assert update.restart_command(agent=True)[-3:] == ["clai_reopen", "agent", "--background"]
    assert update.restart_command(agent=True, show=True)[-2:] == ["clai_reopen", "agent"]
    assert update.restart_command(agent=False)[-1] == "gui"
    monkeypatch.setattr(update, "frozen", lambda: True)
    exe = tmp_path / "clai-reopen.exe"
    (tmp_path / "clai-reopen-gui.exe").write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(exe))
    if sys.platform == "win32":  # the windowed program: no console window for the restarted one
        assert update.restart_command(agent=True) == [str(tmp_path / "clai-reopen-gui.exe"), "agent", "--background"]
    else:
        assert update.restart_command(agent=False) == [str(exe), "gui"]


def test_a_restarted_copy_waits_for_the_old_one(monkeypatch):
    import subprocess
    import threading
    import time

    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1)"])
    threading.Thread(target=p.wait, daemon=True).start()  # reaped the moment it ends, as its real parent does
    monkeypatch.setenv(update.WAIT_PID_ENV, str(p.pid))
    t0 = time.monotonic()
    update.wait_for_previous(timeout=20)
    assert 0.3 < time.monotonic() - t0 < 15
    assert p.poll() is not None
    assert update.WAIT_PID_ENV not in os.environ


def test_the_running_window_can_be_asked_to_restart():
    import queue

    got: queue.Queue[str] = queue.Queue()
    srv = instance.Server(lambda: got.put("show"), on_quit=lambda: got.put("quit"),
                          on_restart=lambda: got.put("restart"))
    try:
        assert not instance.ask_running_window_to_restart()  # never this process itself
        info = instance.running_window()
        assert info is not None and instance._send(info, instance.RESTART, 2.0)
        # The window says "ok" before it acts (a restart ends it), so the request lands a moment later.
        assert got.get(timeout=5) == "restart" and got.empty()
    finally:
        srv.close()
    srv = instance.Server(lambda: None)  # a window that can't restart says no
    try:
        info = instance.running_window()
        assert info is not None and not instance._send(info, instance.RESTART, 2.0)
    finally:
        srv.close()


def test_programs_started_from_a_built_clai_reopen_start_on_their_own(monkeypatch):
    # the one-file launcher's _PYI_* variables would make a restarted clai-reopen run the old unpacked copy
    from clai_reopen import cli

    monkeypatch.setenv("_PYI_ARCHIVE_FILE", r"C:\x\clai-reopen-gui.exe")
    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", r"C:\Temp\_MEI123")
    monkeypatch.setenv("_PYI_PARENT_PROCESS_LEVEL", "1")
    monkeypatch.setenv("PYI_LIKE_BUT_NOT", "kept")
    cli.forget_launcher_env()
    assert not [k for k in os.environ if k.startswith("_PYI_")]
    assert os.environ["PYI_LIKE_BUT_NOT"] == "kept"


def test_the_window_info_says_which_version_runs():
    srv = instance.Server(lambda: None)
    try:
        assert json.loads(instance.info_file().read_text("utf-8"))["version"] == __version__
    finally:
        srv.close()


@pytest.mark.parametrize("original", ["/opt/lib", None])
def test_programs_started_from_a_built_clai_reopen_get_the_systems_libraries(monkeypatch, original):
    # on Linux the launcher puts its unpacked libraries first; Fedora's dnf broke on the bundled OpenSSL
    from clai_reopen import cli

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI123:/opt/lib" if original else "/tmp/_MEI123")
    if original is None:
        monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    else:
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", original)
    cli.forget_launcher_env()
    assert os.environ.get("LD_LIBRARY_PATH") == original
    assert "LD_LIBRARY_PATH_ORIG" not in os.environ


def test_from_source_the_library_path_is_left_alone(monkeypatch):
    from clai_reopen import cli

    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/mine")
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/other")
    cli.forget_launcher_env()
    assert os.environ["LD_LIBRARY_PATH"] == "/mine"


@pytest.mark.parametrize(("code", "headers", "says"), [
    (403, {"X-RateLimit-Remaining": "0"}, update.RATE_LIMITED), (429, {}, update.RATE_LIMITED),
    (403, {"X-RateLimit-Remaining": "12"}, "GitHub answered with an error (403"),
    (404, {}, "no published release")])
def test_github_errors_say_what_happened(code, headers, says):
    """The update e2e test recognises RATE_LIMITED: CI runners share an address, and with it GitHub's hourly limit."""
    import email.message
    import urllib.error

    msg = email.message.Message()
    for k, v in headers.items():
        msg[k] = v
    err = update._http_error(urllib.error.HTTPError("https://api.github.com", code, "Forbidden", msg, None))
    assert says in str(err)


def test_package_manager_installs_are_left_to_it(github, monkeypatch, tmp_path):
    """A copy installed by Scoop or as a Homebrew cask names the update command instead of replacing files."""
    for prefix in ("scoop-", ""):  # Scoop's current names, and the older ones
        scoop = tmp_path / prefix / "scoop" / "apps" / "clai-reopen" / "0.6.1"
        scoop.mkdir(parents=True)
        (scoop / f"{prefix}manifest.json").write_text("{}")
        (scoop / f"{prefix}install.json").write_text("{}")
        assert update._package_manager(scoop / "clai-reopen.exe") == "scoop"
    # an unpacked zip next to an unrelated manifest.json isn't Scoop's
    loose = tmp_path / "Downloads" / "clai-reopen"
    loose.mkdir(parents=True)
    (loose / "manifest.json").write_text("{}")
    assert update._package_manager(loose / "clai-reopen.exe") is None

    cask_cli = tmp_path / "opt" / "homebrew" / "Caskroom" / "clai-reopen" / "0.6.1" / "clai-reopen" / "clai-reopen"
    assert update._package_manager(cask_cli) == "homebrew"
    real_platform = sys.platform
    monkeypatch.setattr(update.sys, "platform", "darwin")
    monkeypatch.setenv("HOMEBREW_PREFIX", str(tmp_path / "brew"))
    apps = tmp_path / "Applications"
    monkeypatch.setattr(update.Path, "home", lambda: tmp_path)
    assert update._package_manager(apps / "clai-reopen.app") is None  # no cask record: a copy dragged in by hand
    (tmp_path / "brew" / "Caskroom" / "clai-reopen").mkdir(parents=True)
    assert update._package_manager(apps / "clai-reopen.app") == "homebrew"
    assert update._package_manager(tmp_path / "elsewhere" / "clai-reopen.app") is None
    monkeypatch.setattr(update.sys, "platform", real_platform)  # restored by hand: other patches stay

    rel = update.check(force=True, current="0.2.0")
    for kind, command in (("scoop", "scoop update clai-reopen"), ("homebrew", "brew upgrade --cask clai-reopen")):
        plan = update.plan_for(rel, kind)
        assert not plan.automatic and command in plan.reason and plan.describe() == plan.reason
        with pytest.raises(update.UpdateError, match=command.split()[0]):
            update.install(plan, tmp_path / "unused", "9.0.0")


def test_a_frozen_scoop_copy_reports_scoop(monkeypatch, tmp_path):
    app = tmp_path / "scoop" / "apps" / "clai-reopen" / "0.6.1"
    app.mkdir(parents=True)
    for name in ("scoop-manifest.json", "scoop-install.json"):
        (app / name).write_text("{}")
    monkeypatch.setattr(update, "frozen", lambda: True)
    monkeypatch.setattr(update, "program_path", lambda: app / "clai-reopen-gui.exe")
    assert update.install_kind() == "scoop"
