"""Optional Claude Code tracking hook (SessionStart / SessionEnd), installed per environment.

The hook is a self-contained one-liner that drops the hook's stdin JSON into
<home>/.clai-reopen/events/<time>-<pid>.json, so clai-reopen does not need to be installed
inside WSL distros, and the hook never depends on Python being on PATH.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
from pathlib import Path

from clai_reopen.i18n import _

MARKER = "clai-reopen-hook v1"
MARKER_PREFIX = "clai-reopen-hook"

POSIX_CMD = (
    'd="$HOME/.clai-reopen/events"; mkdir -p "$d" && '
    't=$(date +%s%3N 2>/dev/null); case "$t" in *N*|"") t=$(date +%s);; esac; '
    'cat > "$d/$t-$$.json"  # ' + MARKER
)

POWERSHELL_CMD = (
    "[Console]::InputEncoding=[Text.Encoding]::UTF8; "
    "$d=Join-Path $env:USERPROFILE '.clai-reopen\\events'; "
    "New-Item -ItemType Directory -Force -Path $d | Out-Null; "
    "$t=[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds(); "
    "[IO.File]::WriteAllText((Join-Path $d \"$t-$PID.json\"), [Console]::In.ReadToEnd()) # " + MARKER
)


class HookError(Exception):
    pass


def hook_entries(windows: bool) -> dict[str, dict]:
    base = {"type": "command", "command": POWERSHELL_CMD if windows else POSIX_CMD}
    if windows:
        base["shell"] = "powershell"
    return {
        "SessionStart": {**base, "async": True},
        "SessionEnd": {**base, "timeout": 10},
    }


def _is_ours(h) -> bool:
    return isinstance(h, dict) and MARKER_PREFIX in str(h.get("command", ""))


def read_settings(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8-sig")  # editors such as Notepad may add a BOM
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise HookError(_("cannot read {path}: {error}").format(path=path, error=exc)) from exc
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise HookError(_("{path} is not valid JSON; not touching it ({error})").format(path=path, error=exc)) from exc
    if not isinstance(data, dict):
        raise HookError(_("{path} does not contain a JSON object; not touching it").format(path=path))
    return data


def _strip_ours(data: dict) -> bool:
    """Remove our hook entries in place. Returns True if anything was removed."""
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False
    changed = False
    for event in list(hooks):
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        new_groups = []
        for g in groups:
            if isinstance(g, dict) and isinstance(g.get("hooks"), list):
                kept = [h for h in g["hooks"] if not _is_ours(h)]
                if len(kept) != len(g["hooks"]):
                    changed = True
                if kept:
                    new_groups.append({**g, "hooks": kept})
                elif not kept and len(g["hooks"]) == 0:
                    new_groups.append(g)
            else:
                new_groups.append(g)
        if new_groups:
            hooks[event] = new_groups
        else:
            del hooks[event]
            changed = True
    if not hooks:
        del data["hooks"]
    return changed


def write_settings(path: Path, data: dict) -> Path | None:
    """Back up, then atomically replace. A symlinked settings.json (dotfiles) is written through: the
    link stays and its target changes. The file keeps its permission bits."""
    return write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def write_text(path: Path, text: str) -> Path | None:
    """write_settings for any text file (Codex's config.toml too). Returns the backup, if there was a file."""
    backup = None
    if path.exists():
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        backup = path.with_name(f"{path.name}.clai-reopen-{stamp}.bak")
        backup.write_bytes(path.read_bytes())
    target = path.resolve() if path.is_symlink() else path
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.clai-reopen.tmp")
    tmp.write_bytes(text.encode("utf-8"))  # bytes: the text keeps its own line endings
    try:
        if target.exists():
            shutil.copymode(target, tmp)
    except OSError:
        pass
    os.replace(tmp, target)
    return backup


def is_installed(settings_path: Path) -> bool:
    try:
        data = read_settings(settings_path)
    except HookError:
        return False
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return False
    found = set()
    for event in ("SessionStart", "SessionEnd"):
        groups = hooks.get(event)
        for g in groups if isinstance(groups, list) else []:
            if isinstance(g, dict) and isinstance(g.get("hooks"), list) and any(_is_ours(h) for h in g["hooks"]):
                found.add(event)
    return found == {"SessionStart", "SessionEnd"}


def install(settings_path: Path, windows: bool) -> str:
    data = read_settings(settings_path)
    _strip_ours(data)
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise HookError(_("{path}: 'hooks' is not an object; not touching it").format(path=settings_path))
    for event, entry in hook_entries(windows).items():
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            raise HookError(_("{path}: hooks.{event} is not a list; not touching it").format(path=settings_path,
                                                                                               event=event))
        groups.append({"hooks": [entry]})
    backup = write_settings(settings_path, data)
    msg = (_("installed in {path} (backup: {file})").format(path=settings_path, file=backup.name) if backup
           else _("installed in {path}").format(path=settings_path))
    if data.get("disableAllHooks"):
        msg += "; " + _("note: disableAllHooks is true in this file, so hooks will not run")
    return msg


def uninstall(settings_path: Path) -> str:
    data = read_settings(settings_path)
    if not _strip_ours(data):
        return _("not installed in {path}").format(path=settings_path)
    backup = write_settings(settings_path, data)
    return (_("removed from {path} (backup: {file})").format(path=settings_path, file=backup.name) if backup
            else _("removed from {path}").format(path=settings_path))


def settings_path_for(env) -> Path:
    return env.claude_dir / "settings.json"


def hook_cli(args) -> int:
    from clai_reopen import config
    from clai_reopen.sources import discover

    sources = discover(config.load(), boot_stopped=args.action != "status", env_filter=args.env)
    if not sources:
        print("no matching environment")
        return 1
    rc = 0
    for s in sources:
        p = settings_path_for(s.env)
        try:
            if args.action == "install":
                msg = install(p, windows=s.env.kind == "windows")
            elif args.action == "uninstall":
                msg = uninstall(p)
            else:
                msg = "installed" if is_installed(p) else "not installed"
        except (HookError, OSError) as exc:
            msg, rc = f"ERROR {exc}", 1
        print(f"{s.env.label} [{s.env.env_id}]: {msg}")
    return rc
