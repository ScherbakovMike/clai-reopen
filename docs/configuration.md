# Configuration

[← Back to the README](../README.md)

Most people never need to edit anything: the window's **Settings** covers startup, the terminal, the
lookback, the language, the theme and the tracking hook. Everything else is in a JSON file.

<img src="images/settings-light.png" width="420" alt="The Settings dialog: startup at sign-in, background watching, reopening options, terminal, theme, the tracking hook per environment, and About">

## The config file

`clai-reopen doctor` prints where it lives:

| Windows | Linux and WSL | macOS |
|---|---|---|
| `%APPDATA%\clai-reopen\config.json` | `~/.config/clai-reopen/config.json` | `~/Library/Application Support/clai-reopen/config.json` |

The keys, with their defaults:

```json
{
  "lookback_hours": 12,
  "all_days": 30,
  "all_max_per_env": 300,
  "agent_interval_sec": 60,
  "agent_resident": true,
  "tray": true,
  "update_check": true,
  "retention_ask": true,
  "keep_shell_open": true,
  "theme": "auto",
  "language": "auto",
  "terminal": {
    "windows": "auto",          "windows_shell": "auto",
    "linux": "auto",            "macos": "auto",
    "template": null,           "wt_window": "clai-reopen"
  },
  "wsl": {
    "enabled": true,
    "exclude": ["docker-desktop*", "rancher-desktop*", "podman-machine*"],
    "recheck_empty_days": 7
  },
  "backup": {
    "folder": "",               "auto": false,        "every_hours": 24,
    "tools": ["claude", "codex", "agy"],              "wsl": true,
    "keep_older": 3,            "encrypt": false,     "remember": true,
    "scripted": false
  },
  "extra_claude_dirs": [],
  "include_windows_host_from_wsl": true
}
```

Missing keys keep their defaults and objects are merged key by key, but **a list replaces the default
list**: to exclude one more distro, repeat the three default patterns and add yours.

| Key | Meaning |
|---|---|
| `lookback_hours` | How long before the restart a session counts as *recently active* (tier C) |
| `all_days`, `all_max_per_env` | How far back, and how many per environment, the **All sessions** tab lists |
| `agent_interval_sec`, `agent_resident` | How often the background watcher snapshots live sessions, and whether it runs at all: after the startup agent's window closes, and while a window you started yourself is open or in the tray |
| `tray` | Show an icon in the system tray (menu bar on macOS) while the window or the agent runs. Closing the window hides it there, and so does minimizing it (on macOS minimizing goes to the Dock as usual); **Quit** in the icon's menu ends the app. Without the icon, closing the window quits |
| `update_check` | Ask GitHub for a newer release when clai-reopen starts (if the last check is over an hour old) and every 6 hours, and offer it in the window, the tray menu and (once) a notification |
| `retention_ask` | When the window opens, ask to keep Claude Code's sessions for 100 years if it deletes them sooner (its `cleanupPeriodDays`) |
| `keep_shell_open` | Keep the terminal tab open (in a login shell) after the CLI exits |
| `theme` | `auto` (match the system), `light` or `dark` |
| `language` | The window's language: `auto` (the system's display language; English if clai-reopen doesn't have it), or `en`, `de`, `es`, `fr`, `id` (Indonesian), `pt_BR`, `ru`, `ja`, `ko` or `zh_CN`. Chinese is in simplified characters, Portuguese in its Brazilian form. The environment variable `CLAI_REOPEN_LANGUAGE` overrides it for one run. The command line is always in English |
| `terminal.windows` | `auto` (Windows Terminal if present), `wt` or `console` |
| `terminal.windows_shell` | Shell for Windows-native tabs: `auto` (pwsh, then powershell), `pwsh`, `powershell` or `cmd` |
| `terminal.linux` | `auto`, `gnome-terminal`, `ptyxis`, `konsole`, `xfce4-terminal`, `kitty`, `wezterm`, `alacritty`, `foot`, `tilix`, `ghostty`, `x-terminal-emulator` or `tmux` |
| `terminal.macos` | `auto` (iTerm2 if installed, else Terminal), `terminal` or `iterm` |
| `terminal.template` | An argv list for any other terminal. Placeholders: `{cwd}`, `{cmd}`, `{title}`, `{shell}`, `{session_id}`. Example: `["kitty", "--directory", "{cwd}", "sh", "-c", "{cmd}"]` |
| `terminal.wt_window` | The Windows Terminal window that new tabs go to |
| `wsl.enabled`, `wsl.exclude`, `wsl.recheck_empty_days` | Scan WSL distros; which ones to skip (glob patterns); how long to leave alone a distro where no CLI was found |
| `backup.folder` | Where session backups go (Settings → Backup). Empty: no backups. See [Backing up sessions](backup.md) |
| `backup.auto`, `backup.every_hours` | Back up by itself, every 1, 6, 24 or 168 hours, while the background watcher runs (`agent_resident`). The first backup is always started by hand |
| `backup.tools`, `backup.wsl`, `backup.scripted` | Which CLIs to back up; on Windows also the running WSL distros; also sessions started by scripts (`claude -p`, `codex exec`) |
| `backup.keep_older` | Older copies kept of each session, besides the newest |
| `backup.encrypt`, `backup.remember` | Protect backups with a password (needs the `cryptography` package, which the downloads include); keep its key on this computer, which automatic backups need |
| `extra_claude_dirs` | More Claude Code config folders on this machine (for example a second `CLAUDE_CONFIG_DIR`) |
| `include_windows_host_from_wsl` | When run inside WSL, also show the Windows host's sessions |

## Files and environment variables

| What | Windows | Linux and WSL | macOS |
|---|---|---|---|
| Config | `%APPDATA%\clai-reopen\` | `$XDG_CONFIG_HOME/clai-reopen/` (`~/.config/clai-reopen/`) | `~/Library/Application Support/clai-reopen/` |
| State (`state.json`) and log (`clai-reopen.log`) | `%LOCALAPPDATA%\clai-reopen\` | `$XDG_STATE_HOME/clai-reopen/` (`~/.local/state/clai-reopen/`) | `~/Library/Application Support/clai-reopen/` |
| Hook events (Claude Code) | `%USERPROFILE%\.clai-reopen\events\` | `~/.clai-reopen/events/` | `~/.clai-reopen/events/` |
| Startup at sign-in | `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\clai-reopen` | `~/.config/autostart/clai-reopen.desktop` | `~/Library/LaunchAgents/io.github.clai-reopen.agent.plist` |

What the files hold:
- `state.json`: session ids, folders, session names and titles, and timestamps (snapshots, reopened
  and dismissed sessions);
- `window.json` (next to `state.json`, while a window is open): the local port and a random token
  that let a second launch bring that window forward (and the Windows installer close it), and
  whether the window belongs to the startup agent;
- `installer-restart.json` (Windows installer, for a moment during an update): a note that the
  update stopped the startup agent, so the new version starts it again;
- `update.json`: when GitHub was last asked, its answer (the latest release and its files), and the
  versions you skipped or were already notified about;
- `updates/` (next to `state.json`): a downloaded new version, until the next start after it is
  installed, and the installer's log of an update through the `.msi`. The `.msi` of the installed version
  stays, because Windows Installer repairs clai-reopen from the file it installed from; uninstalling
  deletes the folder;
- `clai-reopen.log`: what was scanned and launched (never prompt text);
- `backup-keys.json` (Windows, with a remembered backup password): the backup key, encrypted with
  Windows DPAPI so only your account can read it. macOS keeps it in the Keychain, Linux in the Secret
  Service (or in this file, readable only by you, when there is none). `backup.lock`: present while a
  backup runs;
- the hook's event files (Claude Code only): the hook input of each session start and end (session
  id, folder, transcript path). Old ones are deleted.

When SQLite can't open Antigravity's database over `\\wsl.localhost`, clai-reopen reads a temporary
copy and deletes it right away.

Environment variables:
- `CLAI_REOPEN_CONFIG_DIR` and `CLAI_REOPEN_STATE_DIR` override the config and state folders.
- `CLAUDE_CONFIG_DIR` (Claude Code's folder, default `~/.claude`) and `CODEX_HOME` (Codex's folder,
  default `~/.codex`) are honoured for the local environment.
- `CLAI_REOPEN_BACKUP_PASSWORD`: the backup password for `clai-reopen backup`, `backups` and `restore`
  when no terminal can ask for it (scripts, scheduled jobs).
- `CLAI_REOPEN_FAKE_EPOCH_MS` is for tests only: it pretends the machine restarted at that time.
- `CLAI_REOPEN_UPDATE_API` is for tests only: the address asked instead of GitHub's latest-release API.

The CLIs' own files are changed only when you ask, and each change first saves a copy next to the
file (`settings.json.clai-reopen-<date>.bak`, `config.toml.clai-reopen-<date>.bak`):

- Claude Code's `settings.json` (in each environment's `~/.claude`): installing the tracking hook,
  **Keep 100 years**, and Settings → Claude Code, which sets `cleanupPeriodDays`, `autoCompactEnabled`,
  `autoCompactWindow`, `idleCompaction` and `promptCacheTtl`. A value set back to Claude Code's
  default is removed from the file. Values from an organization's managed settings are shown and left
  alone.
- Codex's `config.toml` (`~/.codex`, or `CODEX_HOME`): Settings → Codex sets the top-level
  `model_auto_compact_token_limit` and `model_post_turn_compact_threshold_percent`, changing only those
  lines; comments and tables stay as they were. A Codex profile that sets its own value wins, and
  Settings says so.
- Antigravity: Settings → Antigravity → **Delete…** runs `agy conversations clean --older-than <N>d`,
  first with `--dry-run` to say how many it would delete, then, if you agree, with `--yes`.

When one of these files can't be changed by your account, clai-reopen asks first and then:

- on Windows, starts a second copy of itself with administrator rights (Windows asks you to allow it).
  That copy changes only files named `settings.json` or `config.toml`, in folders that already exist,
  and only the ones listed in a job file whose SHA-256 it was given when it started.
- in WSL, runs `wsl.exe -d <distro> -u root` to write the file, then gives it back the owner and
  permissions it had. This is for files that belong to another user of the distro.
- on Linux and macOS, says which file it couldn't change; change its owner or permissions yourself.

## Uninstalling completely

```sh
clai-reopen autostart disable
clai-reopen hook uninstall      # only if you installed the tracking hook (all environments)
pipx uninstall clai-reopen      # or: uv tool uninstall clai-reopen, or delete the downloaded files
```

Then delete the config and state folders above and `~/.clai-reopen/` in each environment. Session
backups are in the folder you chose (`clai-reopen-backups/`), and restores leave the copies they
replaced in `.clai-reopen-restore/` inside `~/.claude`, `~/.codex` and `~/.gemini/antigravity-cli`.
`hook install` leaves timestamped backups (`settings.json.clai-reopen-<time>.bak`) next to Claude
Code's `settings.json`; delete them when you no longer need them.
