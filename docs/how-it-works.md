# How clai-reopen works

[← Back to the README](../README.md)

![The All sessions tab: every session from the last 30 days in every environment, with the ones running now marked](images/all-sessions-dark.png)

- [What each CLI leaves behind](#what-each-cli-leaves-behind)
- [Tiers: was open, probably open, recently active](#tiers)
- [Snapshots and the startup agent](#snapshots-and-the-startup-agent)
- [The restart point (epoch)](#the-restart-point-epoch)
- [The optional tracking hook](#the-optional-tracking-hook-claude-code)
- [WSL](#wsl)
- [Reopening](#reopening)
- [Running it from inside a Claude session](#running-it-from-inside-a-claude-session)

## What each CLI leaves behind

| CLI | While a session runs | After a crash or restart |
|---|---|---|
| **Claude Code** | A registry entry per running session (`~/.claude/sessions/<pid>.json`) and a transcript (`~/.claude/projects/<folder>/<session-id>.jsonl`) | The registry entry stays behind until the next `claude` start prunes it; its process is gone |
| **Codex** | Holds `thread-writer-locks/<id>.lock` and deletes it on a clean exit | The lock file is still there, but nobody holds it |
| **Antigravity** | Holds `presence/<id>.lock` while a conversation is open | The lock file stays forever, so it proves nothing after a restart |

Non-interactive runs are skipped: `claude -p`, `codex exec`, and Antigravity print runs whose only
workspace is a temporary folder.

**Codex's background service.** When a Codex terminal is closed without `/exit`, the Codex app-server
keeps the session alive, so clai-reopen shows it as *running*. Use `codex resume <id>`, or
`clai-reopen open --force <id>`, to attach a terminal again. A restart ends that service, and the
session is then offered like any other.

## Tiers

| Tier | Shown as | Evidence |
|---|---|---|
| A | *was open* (*was working* if it was in the middle of a reply) | Claude's registry still lists the session but its process is gone; or Codex's lock file was left behind but is no longer held; or clai-reopen's own snapshot taken just before the restart had it open; or the tracking hook (Claude Code) saw it start but never end |
| B | *probably open* | It was open in an older snapshot, or the hook saw it end exactly at shutdown time |
| C | *recently active* | Its session file was written to within `lookback_hours` (default 12) before the restart |

Tiers A and B are pre-selected in the window and are what `clai-reopen open` reopens by default.
Not offered:
- sessions that are running right now (checked again just before launching);
- sessions just reopened, by this or another clai-reopen window, while their CLI is starting (a minute at
  most). Once a reopened session is closed again, terminal and all, it is offered again. Its right-click
  menu keeps Reopen in the meantime, and asks first while the terminal may still be opening;
- sessions you dismissed;
- sessions you closed yourself (`/exit`, `/clear`), when the tracking hook is installed.

Evidence older than the previous restart, or more than a week old, is ignored, so leftovers from an
older crash are not offered again.

## Snapshots and the startup agent

The next time any `claude` starts, Claude Code prunes the registry entries of dead sessions, and
Antigravity's lock files never tell anything after a restart. So the startup agent keeps watching in
the background: every 60 seconds it records which sessions of every CLI are live. That is cheap, and
it never wakes a stopped WSL distro. After a reboot those snapshots still say what was open, even if
you started a CLI before opening clai-reopen.

This is why Antigravity conversations can only be offered as *was open* when the agent was running
before the restart. Without it they are at best *recently active*.

While the agent runs, its icon is in the system tray (the menu bar on macOS), so the watcher is never
invisible. When there is nothing to offer after a sign-in, it stays there without opening the window.
Closing the window hides it there, and **Quit** in the icon's menu stops the agent until the next
sign-in. When you start clai-reopen yourself and no agent is running, that window is the watcher
until you choose **Quit**. The icon is drawn by the operating system's own interface: `Shell_NotifyIcon` on Windows,
`NSStatusItem` on macOS, and on Linux a StatusNotifierItem over D-Bus (the protocol KDE, GNOME's
AppIndicator extension, XFCE and others use). The app talks to D-Bus itself, so there is still no
dependency to install.

A second launch doesn't open a second window. The process that owns the window listens on a localhost
port, and writes the port and a random token to `window.json` in the state folder, which only you can
read. A new launch sends the token and asks the window to show itself, then exits.

## The Windows installer

The `.msi` installs per user, into `%LOCALAPPDATA%\Programs\clai-reopen`, so it needs no admin rights.
Every version shares one upgrade code: a newer `.msi` removes the installed version and installs
itself, and an older one is refused. The program does the rest, run by the installer as
`clai-reopen-gui.exe installer close|finish|remove`:

- **Before an update or a repair**, `close` asks the running window to quit, the same way **Quit** in
  the tray menu does, through the token in `window.json`. Whatever still runs from the installed
  folder after that (an agent without a window) is ended. Copies run from anywhere else are left alone.
- **After the files are in place**, `finish` starts the agent again if `close` stopped it, as
  `agent --background`: in the tray, without opening the window. If startup at sign-in points at
  another copy, such as an unzipped download, it then points at the installed one.
- **Before an uninstall**, `remove` closes clai-reopen the same way and turns startup at sign-in off if
  it points at the installed copy. Settings and history stay, as with the zip.

## Updates

At start (unless it asked in the last hour) and every 6 hours, when **Check for new versions** is on
(Settings → About), clai-reopen asks GitHub's API for the latest release,
with the answer's ETag, so an unchanged answer costs nothing. A newer version is offered in the window,
in the tray icon's menu and, while the window is hidden, once in a notification. Settings → About →
**Check now** asks at once.

Installing it:

1. The release file for this system and this kind of install is downloaded from the release, into
   `updates/` in the state folder. It must match the SHA-256 GitHub publishes for it (the asset's
   digest, or the release's `SHA256SUMS` file); otherwise it is deleted and nothing changes.
2. It is installed the way the running copy was:
   - **Installed with the `.msi`** (Windows): the installer runs. It closes clai-reopen and starts the
     background watcher again, as when you run a newer `.msi` yourself.
   - **Unzipped** (Windows, macOS, the Linux `.tar.gz`): the new archive is unpacked next to the old
     programs, and the new program must report the new version. Then the running programs are renamed
     to `*.old` and the new ones take their place (if anything fails, the old ones are put back). Only
     the programs are replaced; other files in the folder are left alone.
   - **The `.deb` or `.rpm`**: `apt-get`, `dnf`, `zypper` or `rpm` installs the new package, through
     `pkexec` (the window) or `sudo` (a terminal).
   - **pipx, uv or source**: nothing is downloaded; the window says which command updates it.
   - **Scoop or a Homebrew cask**: nothing is downloaded either; the window says to run
     `scoop update clai-reopen` or `brew upgrade --cask clai-reopen`. clai-reopen recognizes Scoop by the
     `scoop-manifest.json` and `scoop-install.json` Scoop keeps next to the programs, and a cask by Homebrew's
     Caskroom record.
3. clai-reopen restarts: the background watcher (hidden, or with its window open, as before) or the
   window. The next start deletes the `*.old` programs and the installed download, except an `.msi`:
   Windows Installer repairs clai-reopen from the file it installed from, so that one stays until the
   next version replaces it, or until clai-reopen is uninstalled.

## Claude Code's retention

Claude Code deletes session transcripts older than its `cleanupPeriodDays` setting (30 days by default)
when it starts. clai-reopen reads the value Claude Code would use in each environment:

1. an organization's managed settings: `managed-settings.json` and `managed-settings.d/*.json` in
   `C:\Program Files\ClaudeCode` (Windows, and the `HKLM`/`HKCU` `SOFTWARE\Policies\ClaudeCode`
   registry key), `/Library/Application Support/ClaudeCode` (macOS) or `/etc/claude-code` (Linux, WSL).
   clai-reopen shows such a value and never changes it;
2. otherwise the user's `~/.claude/settings.json` (or `CLAUDE_CONFIG_DIR`), or Claude Code's default.

If sessions would be deleted after fewer than 100 years, the window asks once per start (Settings →
Claude Code → **Ask when clai-reopen starts**). **Keep 100 years** sets `cleanupPeriodDays: 36500` in the
user's file. Project settings (`.claude/settings.json` inside a project) can set their own value for
that project; clai-reopen doesn't look at those.

## Each CLI's session settings

Settings has a page per CLI, for one environment at a time (Windows, each WSL distro). Changes are
written when Settings is saved; values that are the CLI's default are removed instead of written.

- **Claude Code** (`settings.json`): `cleanupPeriodDays`, `autoCompactEnabled`, `autoCompactWindow`
  (100K tokens or more), `idleCompaction` and `promptCacheTtl` (`5m` or `1h`). Idle compaction runs
  about an hour after the last message, for a conversation of 200K tokens or more, and only with the
  1-hour prompt cache (the default with a Claude subscription; with an API key it is 5 minutes unless
  set). The hour can't be changed. `/autocompact` stores a window per model under `modelSettings`,
  which wins for that model; the tab says when there is one.
- **Codex** (`config.toml`): `model_auto_compact_token_limit` (unset: 90% of the context) and
  `model_post_turn_compact_threshold_percent`. Codex keeps sessions until `codex delete` or
  `codex archive`, and has no idle compaction.
- **Antigravity**: no settings for either. It keeps every conversation (since agy 1.5.15) and compacts
  near the model's context limit. The tab counts the conversations and can run
  `agy conversations clean --older-than <N>d`, which goes by each conversation's last change and skips
  ones open in Antigravity.

## The restart point (epoch)

"Before the restart" means before the start of the current epoch:

| Environment | Epoch start |
|---|---|
| Windows | The sign-in time of your Windows session, so Fast Startup (which skips a real boot) doesn't confuse it |
| macOS | Boot time (`kern.boottime`) |
| Linux and WSL | Boot time plus the start of PID 1, so `wsl --shutdown` or `wsl -t <distro>` counts as a restart of that distro |

## The optional tracking hook (Claude Code)

`clai-reopen hook install` (or **Settings → Tracking hook → Install** for each environment) adds a
`SessionStart` and `SessionEnd` hook to Claude Code's settings (`~/.claude/settings.json`, or the one
in `$CLAUDE_CONFIG_DIR`) in every reachable environment; `--env TEXT` limits it to some.

- The hook is a one-line command that writes its JSON input to `~/.clai-reopen/events/`. It does not
  call clai-reopen, so the app doesn't have to be installed inside WSL distros.
- Windows runs it with PowerShell; Linux, macOS and WSL with `sh`.
- A timestamped backup of `settings.json` is made first, and `hook uninstall` removes exactly what was
  added. A `settings.json` that isn't valid JSON is never touched.
- Installing or uninstalling starts stopped WSL distros.
- Claude Code only runs hooks in folders you have trusted.
- Codex and Antigravity have no such hook; their lock files and the snapshots provide the evidence.

## WSL

Run on Windows, one clai-reopen covers the host and every WSL distro. It:
- lists the distros from the registry, excluding `docker-desktop*`, `rancher-desktop*` and
  `podman-machine*` (see `wsl.exclude` in the [configuration](configuration.md));
- finds each distro's users in its `/etc/passwd` (root and uids 1000 to 59999) and reads their
  `~/.claude`, `~/.codex` and `~/.gemini/antigravity-cli` over `\\wsl.localhost\<distro>`;
- reading a stopped distro starts it, so distros where none of the three CLIs was found are not
  started again for 7 days (`wsl.recheck_empty_days`), and the background agent never starts a
  stopped distro;
- checks Claude's liveness with one `wsl.exe -d <distro> -u root -e sh -s` probe per running distro,
  and tests Codex's and Antigravity's lock files inside the distro;
- reopens a WSL session in a Windows Terminal tab as
  `wsl.exe -d <distro> -u <user> --cd <cwd> -e <login shell> -l -i -c "<cli> <resume args> || true && exec <shell> -l"`;
- calls each CLI by its Linux path (for example `~/.local/bin/codex`). WSL appends the Windows `PATH`,
  so a bare `codex` in a distro without its own copy would start the Windows one.

Run inside WSL (the window needs WSLg, included with Windows 11), it covers its own distro and the
Windows host. Startup at sign-in is a Windows feature: turn it on in the Windows app.

## Reopening

| Where the session ran | How it reopens |
|---|---|
| Windows | One Windows Terminal window (`wt -w clai-reopen`) with a PowerShell tab per session; without Windows Terminal, a console window each |
| WSL | A Windows Terminal tab running `wsl.exe` in that distro, as that user, in that folder |
| Linux | `$TERMINAL`, then the desktop's own terminal (for example Ptyxis or GNOME Terminal, Konsole, Xfce Terminal), then kitty, WezTerm, Alacritty, foot, Tilix, Ghostty and `x-terminal-emulator`; without a display, a tmux session `clai-reopen` with a window per session |
| macOS | iTerm2 when it is installed, otherwise Terminal.app (choose with `terminal.macos`) |

Each session runs in an interactive login shell, so `PATH` and aliases from your shell's startup
files apply, and the tab stays open after the CLI exits (`keep_shell_open`).

**macOS.** Terminal.app opens each session through a temporary, self-deleting `.command` file
(`open -a Terminal`), so macOS asks for no permission. iTerm2 is driven with AppleScript, so macOS asks
once for permission to control iTerm. If you refuse, clai-reopen falls back to Terminal. You can
change that choice under System Settings → Privacy & Security → Automation.

## Running it from inside a Claude session

You can run clai-reopen from a terminal that a Claude session started, for example with
`! clai-reopen open`. Claude Code marks its child processes with environment variables such as
`CLAUDECODE` and `CLAUDE_CODE_CHILD_SESSION`, and a `claude` that inherits them stops saving its
transcript. clai-reopen removes exactly those per-session markers before opening terminals, so
reopened sessions behave normally. Your own settings, such as `CLAUDE_CODE_USE_BEDROCK`, are kept.
