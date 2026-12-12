"""How long Claude Code keeps sessions (retention.py), the question in the window, and Settings > Claude Code."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from clai_reopen import config, hook, retention
from clai_reopen.model import Env


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A WSL-like environment whose "/" is tmp_path/root, so its managed settings are test files too."""
    monkeypatch.setattr(retention, "_policy_values", lambda *a: [])  # never this PC's registry policy
    root = tmp_path / "root"
    claude = root / "home" / "u" / ".claude"
    claude.mkdir(parents=True)
    return Env(env_id="wsl:Test:u", kind="wsl", label="WSL · Test", claude_dir=claude, home=claude.parent,
               native_home="/home/u", distro="Test", user="u", fs_root=root)


def _settings(env, data) -> None:
    (env.claude_dir / "settings.json").write_text(data if isinstance(data, str) else json.dumps(data), "utf-8")


def test_describe():
    assert [retention.describe(d) for d in (1, 30, 365, 730, 36500, 400)] == [
        "1 day", "30 days", "1 year", "2 years", "100 years", "400 days"]


def test_no_setting_means_claude_codes_default(env):
    st = retention.status(env)
    assert (st.days, st.source, st.too_short) == (30, "default", True)
    assert st.text() == "30 days (Claude Code's default)"
    _settings(env, {"model": "opus"})
    assert retention.status(env).source == "default"


@pytest.mark.parametrize("value, days, source", [
    (730, 730, "user"), (36500, 36500, "user"), (99999, 99999, "user"), (30.0, 30, "user"),
    (0, 0, "invalid"), (-5, 0, "invalid"), ("365", 0, "invalid"), (True, 0, "invalid"), (None, 0, "invalid"),
])
def test_the_users_value(env, value, days, source):
    _settings(env, {"cleanupPeriodDays": value})
    st = retention.status(env)
    assert (st.days, st.source) == (days, source)
    assert st.too_short is (days < retention.KEEP_DAYS)  # an invalid value can be fixed too


def test_a_settings_file_that_isnt_json_is_left_alone(env):
    _settings(env, "{ not json")
    st = retention.status(env)
    assert st.source == "unreadable" and not st.can_change and not st.too_short
    with pytest.raises(hook.HookError, match="not valid JSON"):
        retention.keep(env)
    assert (env.claude_dir / "settings.json").read_text("utf-8") == "{ not json"


def test_an_organizations_value_comes_first_and_is_not_changed(env):
    _settings(env, {"cleanupPeriodDays": 36500})
    managed = env.fs_root / "etc" / "claude-code"
    managed.mkdir(parents=True)
    (managed / "managed-settings.json").write_text(json.dumps({"cleanupPeriodDays": 14}), "utf-8")
    st = retention.status(env)
    assert (st.days, st.source, st.can_change) == (14, "managed", False)
    assert st.detail.endswith("managed-settings.json") and "organization" in st.text()
    (managed / "managed-settings.d").mkdir()  # a drop-in comes later and wins
    (managed / "managed-settings.d" / "50-retention.json").write_text('{"cleanupPeriodDays": 90}', "utf-8")
    (managed / "managed-settings.d" / "60-other.json").write_text('{"model": "opus"}', "utf-8")
    assert retention.status(env).days == 90
    assert retention.status(env).detail.endswith("50-retention.json")


def test_managed_settings_without_the_value_change_nothing(env):
    managed = env.fs_root / "etc" / "claude-code"
    managed.mkdir(parents=True)
    (managed / "managed-settings.json").write_text('{"permissions": {}}', "utf-8")
    assert retention.status(env).source == "default"


def test_windows_policy_counts_as_managed(env, monkeypatch, tmp_path):
    win = Env(env_id="win:H", kind="windows", label="Windows", claude_dir=env.claude_dir, home=env.home,
              fs_root=None)
    monkeypatch.setattr(retention.sys, "platform", "win32")
    monkeypatch.setitem(retention.MANAGED_DIRS, "windows", str(tmp_path / "Program Files" / "ClaudeCode"))
    assert retention.status(win).source == "default"
    monkeypatch.setattr(retention, "_policy_values",
                        lambda key="cleanupPeriodDays": [(r"HKLM\SOFTWARE\Policies\ClaudeCode\Settings", 7)]
                        if key == "cleanupPeriodDays" else [])
    st = retention.status(win)
    assert (st.days, st.source) == (7, "managed") and "HKLM" in st.detail


def test_keep_sets_the_value_and_keeps_everything_else(env):
    _settings(env, {"model": "opus", "hooks": {"SessionStart": []}, "cleanupPeriodDays": 30})
    msg = retention.keep(env)
    data = json.loads((env.claude_dir / "settings.json").read_text("utf-8"))
    assert data == {"model": "opus", "hooks": {"SessionStart": []}, "cleanupPeriodDays": 36500}
    assert "100 years" in msg and "backup" in msg
    assert list(env.claude_dir.glob("settings.json.clai-reopen-*.bak"))
    assert retention.status(env).too_short is False
    with pytest.raises(ValueError):
        retention.keep(env, 0)  # Claude Code rejects 0: it isn't "never"


def test_keep_creates_the_settings_file(env):
    retention.keep(env)
    assert json.loads((env.claude_dir / "settings.json").read_text("utf-8")) == {"cleanupPeriodDays": 36500}


def test_only_environments_with_claude_code(env, tmp_path):
    other = Env(env_id="wsl:X:u", kind="wsl", label="WSL · X", claude_dir=tmp_path / "nope" / ".claude",
                home=tmp_path / "nope")
    assert retention.envs_with_claude([env, other]) == [env]


def test_the_command(env, monkeypatch, capsys):
    from clai_reopen import sources

    monkeypatch.setattr(sources, "discover", lambda cfg, **kw: [SimpleNamespace(env=env)])
    args = SimpleNamespace(action="status", days=None, env=None)
    assert retention.retention_cli(args) == 0
    assert "WSL · Test [wsl:Test:u]: 30 days (Claude Code's default)" in capsys.readouterr().out
    assert retention.retention_cli(SimpleNamespace(action="keep", days=None, env=None)) == 0
    assert "now keeps sessions for 100 years" in capsys.readouterr().out
    assert retention.retention_cli(SimpleNamespace(action="keep", days=3650, env=None)) == 0
    assert "already 100 years" in capsys.readouterr().out  # never shortened
    assert retention.retention_cli(SimpleNamespace(action="keep", days=0, env=None)) == 2


# -- the question in the window, and Settings ---------------------------------------------------------------
def _wait(root, cond):
    for _ in range(500):
        root.update()
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


def _app(root, env, **kw):
    from clai_reopen.gui import app as app_mod
    from clai_reopen.model import EnvScan

    a = app_mod.App(root, theme="light", scanner=lambda p: [EnvScan(env=env, epoch_ms=0, prev_epoch_end_ms=0)],
                    **kw)
    return a


def test_the_window_asks_once_and_keep_changes_it(root, env):
    a = _app(root, env)
    _wait(root, lambda: a.retention_bar is not None)
    assert [st.env for st in a.retention_short] == [env]
    a.keep_sessions()
    _wait(root, lambda: a.retention_bar is None)
    assert retention.status(env).days == retention.KEEP_DAYS
    assert "100 years" in a.status.cget("text")
    a.refresh()  # a rescan doesn't ask again
    _wait(root, lambda: not a.scanning)
    root.update()
    assert a.retention_bar is None
    a.quit()


def test_keep_offers_more_rights_when_settings_json_is_locked(root, env, monkeypatch):
    from clai_reopen import hook
    from clai_reopen.gui import rightsui

    offered = []

    def locked(e, days=retention.KEEP_DAYS):
        raise hook.WriteDenied(retention.settings_path(e), '{"cleanupPeriodDays": 36500}\n', PermissionError(13, "x"))

    def offer(parent, items):
        offered.append([(e.env_id, d.path) for e, d in items])
        return [str(items[0][1].path)], []

    monkeypatch.setattr(rightsui, "offer_more_rights", offer)
    a = _app(root, env)
    a._retention_keep = locked
    _wait(root, lambda: a.retention_bar is not None)
    a.keep_sessions()
    _wait(root, lambda: a.retention_bar is None)
    assert offered == [[(env.env_id, retention.settings_path(env))]]
    assert "100 years" in a.status.cget("text")  # written with more rights: said like any other change
    a.quit()


def test_not_now_and_dont_ask_again(root, env):
    a = _app(root, env)
    _wait(root, lambda: a.retention_bar is not None)
    a._close_retention_bar()  # "Not now": asked again at the next start
    assert a.retention_bar is None and config.load().get("retention_ask", True)
    a.on_retention(a.retention_short)
    a._retention_never()
    assert a.retention_bar is None and config.load()["retention_ask"] is False
    assert retention.status(env).source == "default"  # nothing was changed
    a.quit()


def test_no_question_when_switched_off_or_long_enough(root, env):
    config.save({**config.load(), "retention_ask": False})
    a = _app(root, env)
    _wait(root, lambda: not a.scanning)
    root.update()
    assert a.retention_bar is None and not a._retention_asked
    a.quit()


def test_no_question_when_sessions_are_kept_long_enough(root, env):
    _settings(env, {"cleanupPeriodDays": 36500})
    a = _app(root, env)
    _wait(root, lambda: a._retention_asked and a.retention_short == [] and not a.scanning)
    for _ in range(30):
        root.update()
        time.sleep(0.01)
    assert a.retention_bar is None
    a.quit()


def test_a_failed_change_says_why(root, env, monkeypatch):
    from tkinter import messagebox

    errors = []
    monkeypatch.setattr(messagebox, "showerror", lambda title, msg, parent=None: errors.append(msg))
    a = _app(root, env)
    _wait(root, lambda: a.retention_bar is not None)
    _settings(env, "{ broken")  # changed by hand in the meantime
    a.keep_sessions()
    _wait(root, lambda: errors)
    assert "WSL · Test" in errors[0] and "not valid JSON" in errors[0]
    a.quit()


def test_settings_shows_each_environment_and_saves_the_switch(root, env, monkeypatch):
    from tkinter import messagebox

    from clai_reopen.gui.settings import SettingsDialog
    from clai_reopen.model import EnvScan

    monkeypatch.setattr(messagebox, "showinfo", lambda *a, **kw: None)
    a = _app(root, env)
    d = SettingsDialog(root, a.t, [EnvScan(env=env, epoch_ms=0, prev_epoch_end_ms=0)])
    claude = d.panels[0]
    assert claude.tool == "claude" and claude.keep.text == "30 days (default)"
    claude.keep._chosen(retention.KEEP_DAYS)
    assert d.c_retention_ask.value
    d.c_retention_ask.toggle()
    d.save()
    assert config.load()["retention_ask"] is False
    assert retention.status(env).days == retention.KEEP_DAYS  # written to the environment's settings.json
    a.quit()
