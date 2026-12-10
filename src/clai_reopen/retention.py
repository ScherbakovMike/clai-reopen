"""How long Claude Code keeps its sessions: its `cleanupPeriodDays` setting, per environment.

Claude Code deletes session transcripts older than `cleanupPeriodDays` days (30 unless set), and a deleted
session can't be reopened. clai-reopen offers to set it to KEEP_DAYS (100 years) in the user's
settings.json of each environment. 0 is not "never": Claude Code rejects it.

An organization's managed settings come before the user's file. When they set the value, clai-reopen
shows it and offers no change. Project settings (.claude/settings.json in a project) can also set it, for
that project only; those aren't checked.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

from clai_reopen import hook
from clai_reopen.i18n import _, ngettext
from clai_reopen.model import Env

KEY = "cleanupPeriodDays"
DEFAULT_DAYS = 30
KEEP_DAYS = 36500  # 100 years: "almost forever", and still a valid date for Claude Code's cutoff
MANAGED_DIRS = {"windows": r"C:\Program Files\ClaudeCode", "macos": "/Library/Application Support/ClaudeCode"}
MANAGED_DIR_POSIX = "/etc/claude-code"  # Linux and WSL
POLICY_KEY = r"SOFTWARE\Policies\ClaudeCode"


def describe(days: int) -> str:
    """ "30 days", "100 years" (in the window's language)."""
    if days >= 365 and days % 365 == 0:
        years = days // 365
        return ngettext("{n} year", "{n} years", years).format(n=years)
    return ngettext("{n} day", "{n} days", days).format(n=days)


@dataclass
class Retention:
    env: Env
    days: int  # what Claude Code uses; 0 when it can't be told (see source)
    source: str  # "default" | "user" | "managed" | "invalid" (a value Claude rejects) | "unreadable"
    detail: str = ""  # the managed file or policy, the rejected value, or why settings.json can't be read

    @property
    def can_change(self) -> bool:
        return self.source in ("default", "user", "invalid")

    @property
    def too_short(self) -> bool:
        """Sessions are deleted sooner than KEEP_DAYS, and clai-reopen may change that."""
        return self.can_change and self.days < KEEP_DAYS

    def text(self) -> str:
        # i18n: how long Claude Code keeps sessions; {duration} is like "30 days"
        if self.source == "default":
            return _("{duration} (Claude Code's default)").format(duration=describe(self.days))
        if self.source == "user":
            return describe(self.days)
        if self.source == "managed":
            return _("{duration}, set by your organization").format(duration=describe(self.days))
        if self.source == "invalid":
            return _("not a valid number of days ({value})").format(value=self.detail)
        return _("settings.json can't be read")


def settings_path(env: Env) -> Path:
    return hook.settings_path_for(env)


def _days(value) -> int | None:
    """The value as Claude Code accepts it: a whole number of days, at least 1."""
    if isinstance(value, bool):
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return value if isinstance(value, int) and value >= 1 else None


def _from_json(text: str, key: str = KEY):
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data.get(key) if isinstance(data, dict) else None


def managed_files(env: Env) -> list[Path]:
    """The managed-settings files Claude Code reads in this environment: managed-settings.json, then the
    drop-ins in managed-settings.d."""
    folder = env.reachable_path(MANAGED_DIRS.get(env.kind, MANAGED_DIR_POSIX))  # a WSL distro: over \\wsl
    if folder is None:
        return []
    out = [folder / "managed-settings.json"]
    try:
        out += sorted((folder / "managed-settings.d").glob("*.json"))
    except OSError:
        pass
    return out


def _policy_values(setting: str = KEY) -> list[tuple[str, object]]:
    """A setting from Windows policy (HKLM, then HKCU SOFTWARE\\Policies\\ClaudeCode): any string value of
    that key holding settings JSON."""
    if sys.platform != "win32":
        return []
    import winreg

    out = []
    for hive, name in ((winreg.HKEY_LOCAL_MACHINE, "HKLM"), (winreg.HKEY_CURRENT_USER, "HKCU")):
        try:
            key = winreg.OpenKey(hive, POLICY_KEY)
        except OSError:
            continue
        with key:
            i = 0
            while True:
                try:
                    vname, data, _kind = winreg.EnumValue(key, i)
                except OSError:
                    break
                i += 1
                if isinstance(data, str):
                    v = _from_json(data, setting)
                    if v is not None:
                        out.append((f"{name}\\{POLICY_KEY}\\{vname}", v))
    return out


def managed(env: Env, key: str = KEY) -> tuple[object, str] | None:
    """(value, where) when an organization's managed settings set the key (cleanupPeriodDays unless
    another is given)."""
    if env.kind == "windows" and sys.platform == "win32":
        found = _policy_values(key)
        if found:
            where, v = found[0]
            return v, where
    value, where = None, ""
    for f in managed_files(env):
        try:
            text = f.read_text(encoding="utf-8-sig")
        except OSError:
            continue
        v = _from_json(text, key)
        if v is not None:  # drop-ins come later and win
            value, where = v, str(f)
    return (value, where) if value is not None else None


def status(env: Env) -> Retention:
    m = managed(env)
    if m is not None:
        days = _days(m[0])
        return Retention(env, days or 0, "managed", m[1])
    try:
        data = hook.read_settings(settings_path(env))
    except hook.HookError as exc:
        return Retention(env, 0, "unreadable", str(exc))
    if KEY not in data:
        return Retention(env, DEFAULT_DAYS, "default")
    days = _days(data[KEY])
    if days is None:
        return Retention(env, 0, "invalid", json.dumps(data[KEY]))
    return Retention(env, days, "user", str(settings_path(env)))


def keep(env: Env, days: int = KEEP_DAYS) -> str:
    """Set cleanupPeriodDays in the environment's user settings.json (after a backup)."""
    if days < 1:
        raise ValueError("Claude Code needs at least 1 day")
    path = settings_path(env)
    data = hook.read_settings(path)
    data[KEY] = days
    backup = hook.write_settings(path, data)
    if backup:
        return _("Claude Code now keeps sessions for {duration} ({path}); backup: {file}").format(
            duration=describe(days), path=path, file=backup.name)
    return _("Claude Code now keeps sessions for {duration} ({path})").format(duration=describe(days), path=path)


def envs_with_claude(envs) -> list[Env]:
    """The environments where Claude Code has been used (its folder exists)."""
    out = []
    for env in envs:
        try:
            if env.claude_dir.is_dir():
                out.append(env)
        except OSError:
            continue
    return out


def retention_cli(args) -> int:
    from clai_reopen import config
    from clai_reopen.sources import discover

    action = args.action or "status"
    days = args.days if args.days is not None else KEEP_DAYS
    if days < 1:
        print("Claude Code needs at least 1 day (0 is rejected, it doesn't mean \"never\")")
        return 2
    sources = discover(config.load(), boot_stopped=action != "status", env_filter=args.env)
    envs = envs_with_claude([s.env for s in sources])
    if not envs:
        print("no environment with Claude Code")
        return 1
    rc = 0
    for env in envs:
        st = status(env)
        if action == "keep":
            if not st.can_change:
                msg, rc = f"not changed: {st.text()}" + (f" ({st.detail})" if st.detail else ""), 1
            elif st.source == "user" and st.days >= days:
                msg = f"already {describe(st.days)}"
            else:
                try:
                    msg = keep(env, days)
                except (hook.HookError, OSError) as exc:
                    msg, rc = f"ERROR {exc}", 1
        else:
            msg = st.text() + (f" ({st.detail})" if st.source in ("managed", "unreadable") else "")
        print(f"{env.label} [{env.env_id}]: {msg}")
    return rc
