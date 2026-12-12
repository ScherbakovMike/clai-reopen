"""Each CLI's session settings (toolsettings.py, tomledit.py) and the Settings tabs that change them."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from clai_reopen import hook, retention, tomledit
from clai_reopen import toolsettings as ts
from clai_reopen.model import Env, EnvScan

KEY = ts.CODEX_COMPACT_AT


# --- tomledit ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("before, after", [
    ("", f"{KEY} = 200000\n"),
    ('model = "x"\n', f'model = "x"\n{KEY} = 200000\n'),
    ('model = "x"\n\n[tui]\nfoo = 1\n', f'model = "x"\n{KEY} = 200000\n\n[tui]\nfoo = 1\n'),
    ("# my config\n\n# terminal\n[tui]\n", f"# my config\n{KEY} = 200000\n\n# terminal\n[tui]\n"),
    ("[tui]\nfoo = 1\n", f"{KEY} = 200000\n\n[tui]\nfoo = 1\n"),
    ('k = 1\r\n[t]\r\n', f'k = 1\r\n{KEY} = 200000\r\n\r\n[t]\r\n'),  # the file's line endings
    (f"{KEY} = 1_000  # mine\n[p]\n", f"{KEY} = 200000  # mine\n[p]\n"),  # the comment stays
    ('x = """\n[not a table]\n"""\n[t]\n', f'x = """\n[not a table]\n"""\n{KEY} = 200000\n\n[t]\n'),
    ('a = [\n  [1, 2],\n  "]",\n]\n[t]\n', f'a = [\n  [1, 2],\n  "]",\n]\n{KEY} = 200000\n\n[t]\n'),
])
def test_toml_set_changes_one_line(before, after):
    assert tomledit.set_value(before, KEY, 200000) == after
    assert tomledit.get(after, KEY) == 200000


def test_toml_a_key_in_a_table_is_not_the_top_level_one():
    text = f'[profiles.fast]\n{KEY} = 5\n'
    assert tomledit.get(text, KEY) is None
    out = tomledit.set_value(text, KEY, 7)
    assert out.startswith(f"{KEY} = 7\n") and f"{KEY} = 5" in out
    assert tomledit.parse(out) in (None, {KEY: 7, "profiles": {"fast": {KEY: 5}}})


def test_toml_remove():
    assert tomledit.set_value(f'a = 1\n{KEY} = 9\n[t]\n', KEY, None) == "a = 1\n[t]\n"
    assert tomledit.set_value(f"{KEY} = 9\n\n[t]\n", KEY, None) == "[t]\n"
    assert tomledit.set_value("a = 1\n", KEY, None) == "a = 1\n"


def test_toml_values_it_wont_touch():
    with pytest.raises(tomledit.TomlEditError):
        tomledit.set_value(f"{KEY} = [\n 1,\n]\n", KEY, 5)  # not a one-line scalar
    with pytest.raises(tomledit.TomlEditError):
        tomledit.set_value("", "a.b", 1)


def test_toml_scalars():
    assert [tomledit.parse_scalar(v) for v in ("12", "+3", "1_000", "true", "false", "'lit'", '"a\\"b"', "x",
                                                "1.5")] == [12, 3, 1000, True, False, "lit", 'a"b', None, None]


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib checks the result on 3.11+")
def test_toml_a_change_that_would_break_the_file_is_refused(monkeypatch):
    real = tomledit._format
    monkeypatch.setattr(tomledit, "_format", lambda v: real(v) + " = oops")
    with pytest.raises(tomledit.TomlEditError, match="break"):
        tomledit.set_value("a = 1\n", KEY, 5)


# --- Claude Code ------------------------------------------------------------------------------------

@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(retention, "_policy_values", lambda *a: [])  # never this PC's registry policy
    root = tmp_path / "root"
    home = root / "home" / "u"
    (home / ".claude").mkdir(parents=True)
    return Env(env_id="wsl:Test:u", kind="wsl", label="WSL · Test", claude_dir=home / ".claude", home=home,
               native_home="/home/u", distro="Test", user="u", fs_root=root, login_shell="/bin/bash")


def _claude(env, data):
    (env.claude_dir / "settings.json").write_text(json.dumps(data), "utf-8")


def _claude_file(env) -> dict:
    return json.loads((env.claude_dir / "settings.json").read_text("utf-8"))


def test_claude_defaults_when_nothing_is_set(env):
    s = ts.claude_read(env)
    assert s.error == "" and s.values == {}
    assert [s.get(k) for k in ts.CLAUDE_KEYS] == [30, True, None, True, None]


def test_claude_reads_the_users_values_and_autocompacts_per_model(env):
    _claude(env, {"cleanupPeriodDays": 90, "autoCompactEnabled": False, "autoCompactWindow": 300000,
                  "idleCompaction": False, "promptCacheTtl": "1h", "model": "opus",
                  "modelSettings": {"claude-opus-4-8": {"autoCompactWindow": 400000, "effortLevel": "high"},
                                    "claude-sonnet-5": {"effortLevel": "low"}}})
    s = ts.claude_read(env)
    assert [s.get(k) for k in ts.CLAUDE_KEYS] == [90, False, 300000, False, "1h"]
    assert s.model_windows == {"claude-opus-4-8": 400000}


def test_claude_values_it_would_reject_count_as_not_set(env):
    _claude(env, {"cleanupPeriodDays": 0, "autoCompactWindow": 5000, "promptCacheTtl": "2h", "idleCompaction": "no"})
    s = ts.claude_read(env)
    assert [s.get(k) for k in ts.CLAUDE_KEYS] == [30, True, None, True, None]


def test_claude_changes_write_defaults_as_not_set(env):
    _claude(env, {"cleanupPeriodDays": 90, "idleCompaction": False})
    s = ts.claude_read(env)
    same = {k: s.get(k) for k in ts.CLAUDE_KEYS}
    assert ts.claude_changes(s, same) == {}
    wanted = dict(same, cleanupPeriodDays=30, idleCompaction=True, promptCacheTtl="1h")
    assert ts.claude_changes(s, wanted) == {"cleanupPeriodDays": None, "idleCompaction": None, "promptCacheTtl": "1h"}


def test_claude_apply_keeps_everything_else_and_backs_up(env):
    _claude(env, {"model": "opus", "cleanupPeriodDays": 90, "hooks": {"Stop": []}})
    backup = ts.claude_apply(env, {"cleanupPeriodDays": None, "autoCompactWindow": 500000})
    assert _claude_file(env) == {"model": "opus", "hooks": {"Stop": []}, "autoCompactWindow": 500000}
    assert backup is not None and json.loads(backup.read_text("utf-8"))["cleanupPeriodDays"] == 90
    assert ts.claude_apply(env, {"cleanupPeriodDays": None}) is None  # nothing to change: not written


@pytest.mark.parametrize("key, value", [("cleanupPeriodDays", 0), ("autoCompactWindow", 99999),
                                        ("promptCacheTtl", "10m"), ("idleCompaction", 1), ("model", "x")])
def test_claude_apply_refuses_values_claude_rejects(env, key, value):
    with pytest.raises(ValueError):
        ts.claude_apply(env, {key: value})
    assert not (env.claude_dir / "settings.json").exists()


def test_claude_a_broken_file_is_left_alone(env):
    (env.claude_dir / "settings.json").write_text("{ nope", "utf-8")
    assert "not valid JSON" in ts.claude_read(env).error
    with pytest.raises(hook.HookError):
        ts.claude_apply(env, {"idleCompaction": False})
    assert (env.claude_dir / "settings.json").read_text("utf-8") == "{ nope"


def test_claude_an_organizations_value_wins_and_is_not_written(env, tmp_path):
    managed = tmp_path / "root" / "etc" / "claude-code"
    managed.mkdir(parents=True)
    (managed / "managed-settings.json").write_text(json.dumps({"idleCompaction": False}), "utf-8")
    s = ts.claude_read(env)
    assert s.get("idleCompaction") is False and "idleCompaction" in s.managed
    assert ts.claude_changes(s, {"idleCompaction": True}) == {}


# --- Codex ------------------------------------------------------------------------------------------

def _codex(env, text):
    (env.home / ".codex").mkdir(exist_ok=True)
    (env.home / ".codex" / "config.toml").write_text(text, "utf-8", newline="")


def test_codex_read_and_apply(env):
    _codex(env, 'model = "gpt-5.5"\n\n[tui]\ntheme = "dark"\n')
    s = ts.codex_read(env)
    assert s.values == {} and s.error == "" and s.profile == ""
    changes = ts.codex_changes(s, {ts.CODEX_COMPACT_AT: 200000, ts.CODEX_AFTER_REPLY: None})
    assert changes == {ts.CODEX_COMPACT_AT: 200000}
    backup = ts.codex_apply(env, changes)
    text = (env.home / ".codex" / "config.toml").read_text("utf-8")
    assert text == f'model = "gpt-5.5"\n{ts.CODEX_COMPACT_AT} = 200000\n\n[tui]\ntheme = "dark"\n'
    assert backup is not None and backup.read_text("utf-8").startswith('model = "gpt-5.5"')
    assert ts.codex_read(env).values == {ts.CODEX_COMPACT_AT: 200000}
    ts.codex_apply(env, {ts.CODEX_COMPACT_AT: None, ts.CODEX_AFTER_REPLY: 70})
    assert ts.codex_read(env).values == {ts.CODEX_AFTER_REPLY: 70}


def test_codex_creates_the_file(env):
    (env.home / ".codex").mkdir()
    assert ts.codex_apply(env, {ts.CODEX_AFTER_REPLY: 80}) is None  # no file before: no backup
    assert (env.home / ".codex" / "config.toml").read_text("utf-8") == f"{ts.CODEX_AFTER_REPLY} = 80\n"


@pytest.mark.parametrize("key, value", [(ts.CODEX_COMPACT_AT, 0), (ts.CODEX_AFTER_REPLY, 101),
                                        (ts.CODEX_AFTER_REPLY, True), ("model", 5)])
def test_codex_refuses_values_codex_rejects(env, key, value):
    with pytest.raises(ValueError):
        ts.codex_apply(env, {key: value})


@pytest.mark.skipif(sys.version_info < (3, 11), reason="profiles are read with tomllib")
def test_codex_an_active_profile_with_its_own_value_is_noted(env):
    _codex(env, f'profile = "fast"\n\n[profiles.fast]\n{ts.CODEX_COMPACT_AT} = 50000\n')
    assert ts.codex_read(env).profile == "fast"
    _codex(env, f'profile = "slow"\n\n[profiles.fast]\n{ts.CODEX_COMPACT_AT} = 50000\n')
    assert ts.codex_read(env).profile == ""


# --- Antigravity ------------------------------------------------------------------------------------

DRY = """Matched 177 conversation(s) to delete (193.9 MB on disk):
  ID                                    SIZE       MODIFIED    ROLE  TITLE
  2c940ea5-b13d-401a-9f50-d0c7de911de9  2.9 MB     2026-10-04  main  Some title

Dry run only; no changes made.
"""


def test_agy_parse_clean():
    r = ts.parse_clean(DRY)
    assert r is not None and (r.count, r.size) == (177, "193.9 MB")
    r = ts.parse_clean("No conversations matched.\n")
    assert r is not None and r.count == 0
    assert ts.parse_clean("something else") is None


def test_agy_clean_argv(env, monkeypatch):
    real_platform = sys.platform
    monkeypatch.setattr(ts.sys, "platform", "win32")
    assert ts.agy_clean_argv(env, "/home/u/.local/bin/agy", 90, True) == [
        "wsl.exe", "-d", "Test", "-u", "u", "-e", "/home/u/.local/bin/agy", "conversations", "clean",
        "--older-than", "90d", "--dry-run"]
    assert ts.agy_clean_argv(env, "agy", 30, False)[5:9] == ["-e", "/bin/bash", "-lc", 'exec agy "$@"']
    assert ts.agy_clean_argv(env, "agy", 30, False)[-1] == "--yes"
    monkeypatch.setattr(ts.sys, "platform", real_platform)  # shutil.which and paths need the real one
    from clai_reopen.sources.local import local_env

    exe = sys.executable  # any absolute path is run as given
    assert ts.agy_clean_argv(local_env(), exe, 7, True) == [exe, "conversations", "clean", "--older-than", "7d",
                                                            "--dry-run"]
    local = local_env()
    with pytest.raises(ValueError):
        ts.agy_clean_argv(local, "agy", 0, True)


def test_agy_clean_runs_and_counts_what_went(env, monkeypatch):
    monkeypatch.setattr(ts.sys, "platform", "win32")
    conv = env.home / ".gemini" / "antigravity-cli" / "conversations"
    conv.mkdir(parents=True)
    for i in range(5):
        (conv / f"c{i}.db").write_bytes(b"x")
    assert ts.agy_count(env) == 5
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        if "--dry-run" in argv:
            return SimpleNamespace(returncode=0, stdout=DRY.encode(), stderr=b"")
        for i in range(3):
            (conv / f"c{i}.db").unlink()
        return SimpleNamespace(returncode=0, stdout=b"Deleted.\n", stderr=b"")

    assert ts.agy_clean(env, "agy", 90, True, run=run).count == 177
    assert ts.agy_clean(env, "agy", 90, False, run=run).count == 3
    assert calls[1][-1] == "--yes"

    def fails(argv, **kw):
        return SimpleNamespace(returncode=2, stdout=b"", stderr=b"error: flag needs an argument\n")

    with pytest.raises(ts.AgyError, match="flag needs an argument"):
        ts.agy_clean(env, "agy", 90, True, run=fails)

    def missing(argv, **kw):
        raise FileNotFoundError("agy")

    with pytest.raises(ts.AgyError):
        ts.agy_clean(env, "agy", 90, True, run=missing)


def test_agy_where_it_can_run(env, monkeypatch):
    monkeypatch.setattr(ts.sys, "platform", "win32")
    assert ts.agy_runnable(env)
    host_from_wsl = Env(env_id="win:H", kind="windows", label="Windows", claude_dir=env.claude_dir,
                        home=env.home)
    monkeypatch.setattr(ts.sys, "platform", "linux")
    assert not ts.agy_runnable(host_from_wsl) and not ts.agy_runnable(env)


# --- the Settings tabs ------------------------------------------------------------------------------

def _wait(root, cond):
    for _ in range(500):
        root.update()
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError("timed out")


@pytest.fixture
def two_envs(env, tmp_path):
    home2 = tmp_path / "root2" / "home" / "v"
    (home2 / ".claude").mkdir(parents=True)
    env2 = Env(env_id="wsl:Other:v", kind="wsl", label="WSL · Other", claude_dir=home2 / ".claude", home=home2,
               native_home="/home/v", distro="Other", user="v", fs_root=tmp_path / "root2")
    for e in (env, env2):
        (e.home / ".codex").mkdir()
        conv = e.home / ".gemini" / "antigravity-cli"
        (conv / "conversations").mkdir(parents=True)
        (conv / "conversation_summaries.db").write_bytes(b"")
        (conv / "conversations" / "a.db").write_bytes(b"x")
    return env, env2


def _dialog(root, envs):
    from clai_reopen.gui import app as app_mod
    from clai_reopen.gui.settings import SettingsDialog

    a = app_mod.App(root, theme="light", scanner=lambda p: [])
    scans = [EnvScan(env=e, epoch_ms=0, prev_epoch_end_ms=0, tool_cmds={"agy": "/usr/bin/agy"}) for e in envs]
    d = SettingsDialog(root, a.t, scans)
    return a, d, {p.tool: p for p in d.panels}


def test_settings_tabs_change_each_environment_on_save(root, two_envs, monkeypatch):
    from tkinter import messagebox

    monkeypatch.setattr(messagebox, "showinfo", lambda *a, **kw: None)
    env, env2 = two_envs
    _claude(env2, {"cleanupPeriodDays": 90})
    a, d, panels = _dialog(root, [env, env2])
    claude, codex = panels["claude"], panels["codex"]
    assert [e.env_id for e in claude.envs] == [env.env_id, env2.env_id] and claude.env == env
    assert claude.keep.value == 30 and claude.auto.value and claude.idle.value and claude.ttl.value is None
    claude.idle.toggle()
    claude.ttl._chosen("1h")
    claude._switch(env2.env_id)
    assert claude.keep.value == 90 and claude.idle.value  # the other environment's own values
    claude.keep._chosen(retention.KEEP_DAYS)
    claude.auto.toggle()  # off: the size and idle compaction can't be chosen
    assert not claude.window.enabled and not claude.idle.enabled
    claude._switch(env.env_id)
    assert not claude.idle.value and claude.ttl.value == "1h"  # the edits made before switching stay
    codex.limit._chosen(150000)
    d.save()
    assert _claude_file(env) == {"idleCompaction": False, "promptCacheTtl": "1h"}
    assert _claude_file(env2) == {"cleanupPeriodDays": retention.KEEP_DAYS, "autoCompactEnabled": False}
    assert (env.home / ".codex" / "config.toml").read_text("utf-8") == f"{ts.CODEX_COMPACT_AT} = 150000\n"
    assert not (env2.home / ".codex" / "config.toml").exists()  # unchanged: not written
    a.quit()


def test_settings_offers_more_rights_for_files_this_user_may_not_change(root, two_envs, monkeypatch):
    """Saving into a settings.json that only administrators may change (or root's, in WSL): one question for
    all of them, then the rest of the save goes on."""
    from tkinter import messagebox

    from clai_reopen.gui import rightsui

    env, env2 = two_envs
    errors, offered = [], []
    monkeypatch.setattr(messagebox, "showerror", lambda title, msg, parent=None: errors.append(msg))

    real_replace = os.replace

    def denied(src, dst):  # only the CLIs' files: clai-reopen's own settings still save
        if Path(dst).name in ("settings.json", "config.toml"):
            raise PermissionError(13, "Access is denied", str(dst))
        return real_replace(src, dst)

    monkeypatch.setattr(hook.os, "replace", denied)

    def offer(parent, items):
        offered.append([(e.env_id, d.path.name, d.text) for e, d in items])
        return [str(items[0][1].path)], ["Codex: still locked"]

    monkeypatch.setattr(rightsui, "offer_more_rights", offer)
    a, d, panels = _dialog(root, [env, env2])
    panels["claude"].idle.toggle()
    panels["codex"].limit._chosen(150000)
    d.save()
    assert len(offered) == 1
    (claude_item, codex_item), = offered
    assert claude_item[:2] == (env.env_id, "settings.json") and '"idleCompaction": false' in claude_item[2]
    assert codex_item == (env.env_id, "config.toml", f"{ts.CODEX_COMPACT_AT} = 150000\n")
    assert errors and "Codex: still locked" in errors[0]
    a.quit()


def test_settings_a_broken_file_locks_that_environment(root, env, monkeypatch):
    (env.claude_dir / "settings.json").write_text("{ nope", "utf-8")
    a, d, panels = _dialog(root, [env])
    claude = panels["claude"]
    assert "not valid JSON" in claude.error.cget("text") and claude.error.winfo_manager() == "pack"
    assert not claude.keep.enabled and not claude.auto.enabled
    d.save()
    assert (env.claude_dir / "settings.json").read_text("utf-8") == "{ nope"
    a.quit()


def test_settings_antigravity_asks_before_deleting(root, two_envs, monkeypatch):
    from tkinter import messagebox

    env, _env2 = two_envs
    # run from Windows, a WSL distro is runnable; stubbed so the rest of the app keeps the real platform
    monkeypatch.setattr(ts, "agy_runnable", lambda e: True)
    runs = []

    def clean(e, cmd, days, dry_run, run=subprocess.run):
        runs.append((e.env_id, cmd, days, dry_run))
        return ts.CleanResult(4, "1.2 MB") if dry_run else ts.CleanResult(4)

    monkeypatch.setattr(ts, "agy_clean", clean)
    asked = []
    answer = [False]
    monkeypatch.setattr(messagebox, "askyesno", lambda title, msg, parent=None: asked.append(msg) or answer[0])
    a, d, panels = _dialog(root, [env])
    agy = panels["agy"]
    assert "1 conversation is kept here." in agy.kept.cget("text")
    agy.days._chosen(30)
    agy._delete()
    _wait(root, lambda: asked)
    assert "Delete 4 conversations not used in 30 days (1.2 MB) in WSL · Test?" in asked[0]
    assert runs == [(env.env_id, "/usr/bin/agy", 30, True)]  # "No": nothing deleted
    answer[0] = True
    agy._delete()
    _wait(root, lambda: "Deleted 4 conversations." in agy.status.cget("text"))
    assert runs[-1] == (env.env_id, "/usr/bin/agy", 30, False)
    a.quit()


def test_settings_without_the_tools(root, env):
    import shutil

    shutil.rmtree(env.claude_dir)
    a, d, panels = _dialog(root, [env])
    assert all(not p.envs for p in panels.values())
    for i in range(len(d.pages)):
        d.show_page(i)
    d.save()
    a.quit()
