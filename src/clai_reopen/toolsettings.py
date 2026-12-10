"""Each CLI's own session settings, per environment: what Settings → Claude Code, Codex and Antigravity
show and change.

- Claude Code, in the user's settings.json: how long sessions are kept (cleanupPeriodDays), automatic
  compaction (autoCompactEnabled, autoCompactWindow), compaction of an idle conversation (idleCompaction)
  and the prompt cache's lifetime (promptCacheTtl), which decides whether idle compaction can run. The
  idle time itself is Claude Code's own (about an hour) and can't be set.
- Codex, in config.toml: when it compacts (model_auto_compact_token_limit, and after a reply:
  model_post_turn_compact_threshold_percent). Codex never deletes sessions and never compacts when idle.
- Antigravity has neither: it keeps every conversation, and `agy conversations clean` deletes old ones
  when asked. Its compaction has no setting.

Values clai-reopen can't read (a broken settings.json, an organization's managed setting) are shown and
left alone.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from clai_reopen import hook, retention, tomledit
from clai_reopen.i18n import _
from clai_reopen.model import Env

log = logging.getLogger(__name__)

# --- Claude Code ------------------------------------------------------------------------------------

CLEANUP = "cleanupPeriodDays"
AUTO_COMPACT = "autoCompactEnabled"
COMPACT_WINDOW = "autoCompactWindow"
IDLE_COMPACT = "idleCompaction"
CACHE_TTL = "promptCacheTtl"
CLAUDE_KEYS = (CLEANUP, AUTO_COMPACT, COMPACT_WINDOW, IDLE_COMPACT, CACHE_TTL)
#: What Claude Code uses when the key isn't set (None: Claude Code decides, e.g. by model or sign-in).
CLAUDE_DEFAULTS: dict[str, object] = {CLEANUP: retention.DEFAULT_DAYS, AUTO_COMPACT: True, COMPACT_WINDOW: None,
                                      IDLE_COMPACT: True, CACHE_TTL: None}
MIN_COMPACT_WINDOW = 100_000  # Claude Code's lowest auto-compact window
CACHE_TTLS = ("5m", "1h")


def _whole(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return value if isinstance(value, int) else None


def valid_claude(key: str, value) -> bool:
    """Whether Claude Code accepts the value (None: the key is removed, so its default applies)."""
    if value is None:
        return key in CLAUDE_KEYS
    if key == CLEANUP:
        n = _whole(value)
        return n is not None and n >= 1
    if key in (AUTO_COMPACT, IDLE_COMPACT):
        return isinstance(value, bool)
    if key == COMPACT_WINDOW:
        n = _whole(value)
        return n is not None and n >= MIN_COMPACT_WINDOW
    if key == CACHE_TTL:
        return value in CACHE_TTLS
    return False


@dataclass
class ClaudeSettings:
    env: Env
    path: Path
    values: dict[str, object] = field(default_factory=dict)  # the user file's values (absent: not set)
    managed: dict[str, tuple[object, str]] = field(default_factory=dict)  # key -> (value, where), fixed
    model_windows: dict[str, object] = field(default_factory=dict)  # /autocompact's per-model windows
    error: str = ""  # settings.json can't be read: nothing can be changed

    def get(self, key: str):
        """The value in effect as far as clai-reopen can tell: the organization's, the user's, else the
        default. A value Claude Code would reject counts as not set."""
        if key in self.managed:
            return self.managed[key][0]
        v = self.values.get(key)
        if v is not None and valid_claude(key, v):
            return _whole(v) if key in (CLEANUP, COMPACT_WINDOW) else v
        return CLAUDE_DEFAULTS[key]


def claude_read(env: Env) -> ClaudeSettings:
    path = hook.settings_path_for(env)
    managed = {}
    for key in CLAUDE_KEYS:
        m = retention.managed(env, key)
        if m is not None:
            managed[key] = m
    try:
        data = hook.read_settings(path)
    except hook.HookError as exc:
        return ClaudeSettings(env, path, managed=managed, error=str(exc))
    windows = {}
    ms = data.get("modelSettings")
    if isinstance(ms, dict):
        for model, s in ms.items():
            if isinstance(s, dict) and s.get(COMPACT_WINDOW) is not None:
                windows[str(model)] = s[COMPACT_WINDOW]
    return ClaudeSettings(env, path, {k: data[k] for k in CLAUDE_KEYS if k in data}, managed, windows)


def claude_changes(current: ClaudeSettings, wanted: dict[str, object]) -> dict[str, object]:
    """What to write so Claude Code uses the wanted values: a default is written as "not set" (None)."""
    out = {}
    for key, value in wanted.items():
        if key in current.managed:
            continue  # the organization's: can't be changed in the user's file
        target = None if value == CLAUDE_DEFAULTS[key] else value
        if key not in current.values and target is None:
            continue
        if key in current.values and current.values[key] == target:
            continue
        out[key] = target
    return out


def claude_apply(env: Env, changes: dict[str, object]) -> Path | None:
    """Set (a value) or remove (None) keys in the environment's user settings.json. The file is read
    again first, so edits made meanwhile stay. Returns the backup, if a file was replaced."""
    for key, value in changes.items():
        if not valid_claude(key, value):
            raise ValueError(f"{key}: {value!r} is not a value Claude Code accepts")
    path = hook.settings_path_for(env)
    data = hook.read_settings(path)
    before = dict(data)
    for key, value in changes.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    if data == before:
        return None
    return hook.write_settings(path, data)


# --- Codex ------------------------------------------------------------------------------------------

CODEX_COMPACT_AT = "model_auto_compact_token_limit"
CODEX_AFTER_REPLY = "model_post_turn_compact_threshold_percent"
CODEX_KEYS = (CODEX_COMPACT_AT, CODEX_AFTER_REPLY)


def valid_codex(key: str, value) -> bool:
    if value is None:
        return key in CODEX_KEYS
    n = _whole(value)
    if n is None:
        return False
    if key == CODEX_COMPACT_AT:
        return n >= 1
    if key == CODEX_AFTER_REPLY:
        return 1 <= n <= 100
    return False


@dataclass
class CodexSettings:
    env: Env
    path: Path
    values: dict[str, int] = field(default_factory=dict)
    profile: str = ""  # the active profile, when it sets one of the keys itself (that value wins)
    error: str = ""


def codex_path(env: Env) -> Path:
    from clai_reopen import tools

    return tools.get("codex").data_dir(env) / "config.toml"


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return ""


def codex_read(env: Env) -> CodexSettings:
    path = codex_path(env)
    try:
        text = _read_text(path)
    except OSError as exc:
        return CodexSettings(env, path, error=_("cannot read {path}: {error}").format(path=path, error=exc))
    values = {}
    for key in CODEX_KEYS:
        v = tomledit.get(text, key)
        if valid_codex(key, v) and v is not None:
            values[key] = int(v)
    profile = ""
    data = tomledit.parse(text)
    if data:
        name = data.get("profile")
        profiles = data.get("profiles")
        if isinstance(name, str) and isinstance(profiles, dict):
            prof = profiles.get(name)
            if isinstance(prof, dict) and any(k in prof for k in CODEX_KEYS):
                profile = name
    return CodexSettings(env, path, values, profile)


def codex_changes(current: CodexSettings, wanted: dict[str, int | None]) -> dict[str, int | None]:
    return {k: v for k, v in wanted.items() if current.values.get(k) != v}


def codex_apply(env: Env, changes: dict[str, int | None]) -> Path | None:
    """Set or remove top-level keys of the environment's config.toml, leaving every other line as it was."""
    for key, value in changes.items():
        if not valid_codex(key, value):
            raise ValueError(f"{key}: {value!r} is not a value Codex accepts")
    path = codex_path(env)
    try:
        text = _read_text(path)
    except OSError as exc:
        raise hook.HookError(_("cannot read {path}: {error}").format(path=path, error=exc)) from exc
    new = text
    try:
        for key, value in changes.items():
            new = tomledit.set_value(new, key, value)
    except tomledit.TomlEditError as exc:
        raise hook.HookError(_("{path} was not changed: {error}").format(path=path, error=exc)) from exc
    if new == text:
        return None
    return hook.write_text(path, new)


# --- Antigravity ------------------------------------------------------------------------------------

AGY_TIMEOUT = 300  # seconds: deleting hundreds of conversations takes a while
_MATCHED = re.compile(r"Matched\s+(\d+)\s+conversation\(s\)[^(\n]*\(([^)]*?)\s+on disk\)")
_NONE = re.compile(r"No conversations matched")


class AgyError(Exception):
    pass


def agy_dir(env: Env) -> Path:
    from clai_reopen import tools

    return tools.get("agy").data_dir(env) / "conversations"


def agy_count(env: Env) -> int | None:
    """How many conversations Antigravity keeps in this environment (None: can't tell)."""
    try:
        return sum(1 for _f in agy_dir(env).glob("*.db"))
    except OSError:
        return None


def agy_runnable(env: Env) -> bool:
    """Whether clai-reopen can run agy in this environment: this machine, or a WSL distro from Windows."""
    if env.kind == "wsl" and sys.platform == "win32":
        return bool(env.distro)
    return env.fs_root is None and not (env.kind == "windows" and sys.platform != "win32")


def agy_clean_argv(env: Env, agy_cmd: str, days: int, dry_run: bool) -> list[str]:
    if days < 1:
        raise ValueError("days must be at least 1")
    args = ["conversations", "clean", "--older-than", f"{days}d", "--dry-run" if dry_run else "--yes"]
    if env.kind == "wsl" and sys.platform == "win32":
        base = ["wsl.exe", "-d", env.distro or ""] + (["-u", env.user] if env.user else [])
        if agy_cmd.startswith("/"):
            return [*base, "-e", agy_cmd, *args]
        # a bare name: the login shell's PATH finds it
        return [*base, "-e", env.login_shell or "sh", "-lc", 'exec agy "$@"', "agy", *args]
    if not agy_runnable(env):
        raise AgyError(_("clai-reopen can't run Antigravity in {env} from here.").format(env=env.label))
    exe = agy_cmd if os.path.isabs(agy_cmd) else (shutil.which(agy_cmd or "agy") or agy_cmd or "agy")
    return [exe, *args]


@dataclass
class CleanResult:
    count: int  # conversations matched (dry run) or deleted
    size: str = ""  # their size as agy prints it, e.g. "193.9 MB" (dry run)
    output: str = ""


def parse_clean(output: str) -> CleanResult | None:
    m = _MATCHED.search(output)
    if m:
        return CleanResult(int(m.group(1)), m.group(2).strip(), output)
    if _NONE.search(output):
        return CleanResult(0, "", output)
    return None


def agy_clean(env: Env, agy_cmd: str, days: int, dry_run: bool, run=subprocess.run) -> CleanResult:
    """Run `agy conversations clean --older-than <days>d` (with --dry-run, or --yes to delete)."""
    argv = agy_clean_argv(env, agy_cmd, days, dry_run)
    from clai_reopen.launch.envclean import clean_env

    kwargs: dict = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    before = None if dry_run else agy_count(env)
    try:
        res = run(argv, capture_output=True, timeout=AGY_TIMEOUT, stdin=subprocess.DEVNULL,
                  env=dict(clean_env(), WSL_UTF8="1"), **kwargs)
    except (OSError, subprocess.SubprocessError) as exc:
        raise AgyError(_("Couldn't run Antigravity: {error}").format(error=exc)) from exc
    out = (res.stdout or b"").decode("utf-8", "replace") + (res.stderr or b"").decode("utf-8", "replace")
    log.info("agy clean in %s (days=%s, dry_run=%s): exit %s", env.label, days, dry_run, res.returncode)
    if res.returncode != 0:
        tail = " ".join(out.strip().splitlines()[-2:])[:300]
        raise AgyError(_("Antigravity stopped with an error: {error}").format(error=tail or res.returncode))
    parsed = parse_clean(out)
    if dry_run:
        if parsed is None:
            raise AgyError(_("Antigravity's answer wasn't understood: {output}").format(output=out.strip()[:300]))
        return parsed
    after = agy_count(env)
    if before is not None and after is not None:
        return CleanResult(max(0, before - after), "", out)
    return parsed or CleanResult(0, "", out)
