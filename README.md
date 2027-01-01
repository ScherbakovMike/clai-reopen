<div align="center">

<img src="packaging/icons/clai-reopen.svg" width="112" alt="clai-reopen icon">

# clai-reopen

**Your PC restarted and took your AI coding sessions with it. clai-reopen brings them back.**

It finds the Claude Code, OpenAI Codex and Google Antigravity CLI sessions that were open before a
restart (on Windows, in every WSL distro, on Linux and on macOS) and reopens each one in a terminal
tab, in its original folder, with one click.

[![CI](https://github.com/ScherbakovMike/clai-reopen/actions/workflows/ci.yml/badge.svg)](https://github.com/ScherbakovMike/clai-reopen/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/ScherbakovMike/clai-reopen?sort=semver&label=release)](https://github.com/ScherbakovMike/clai-reopen/releases/latest)
[![Platforms](https://img.shields.io/badge/platforms-Windows%20%C2%B7%20WSL%20%C2%B7%20Linux%20%C2%B7%20macOS-5b6470)](#download)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776ab)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-2ea44f)](LICENSE)

**Download:** [the latest release](https://github.com/ScherbakovMike/clai-reopen/releases/latest) for Windows, macOS (Apple silicon or Intel) and Linux

[Website](https://scherbakovmike.github.io/clai-reopen/) · [Quick start](#quick-start) ·
[Command line](#command-line) · [How it works](docs/how-it-works.md) · [Configuration](docs/configuration.md) ·
[FAQ](#faq)

</div>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/demo-dark.gif">
  <img alt="The clai-reopen window after a restart: six Claude Code, Codex and Antigravity sessions from Windows and WSL Ubuntu, five of them checked. One is unchecked, Reopen is clicked, and the four others are marked Reopened." src="docs/images/demo-light.gif" width="960">
</picture>

## Why

If you keep a lot of Claude Code or Codex sessions open at once, a restart (Windows Update, a crash, a
flat battery) closes every terminal, and with them your memory of which sessions were open and where.
`claude --resume` and `codex resume` bring a session back, but only one at a time, and only if you
remember which project to run them in. clai-reopen works out which sessions were open when the machine
went down and reopens all of them for you.

## Features

- **One list for the whole machine.** On Windows it covers the host *and* every WSL distro and user.
  Inside WSL it covers the distro and the Windows host. It also runs natively on Linux and macOS.
- **Knows what was open, not just what was recent.** Registry entries left behind, lock files nobody
  holds any more and its own snapshots separate interrupted sessions from the ones you closed. Every
  row says why it is offered.
- **Reopens in one click.** Each session opens in its own folder with its own resume command:
  - Windows Terminal: one window with a tab per session.
  - WSL: `wsl.exe` in the right distro, as the right user.
  - Linux: your terminal emulator, or tmux when there is no display.
  - macOS: Terminal.app or iTerm2.
- **Starts with you, if you want.** With startup at sign-in on, the window only appears after a restart
  that interrupted something. It needs no admin rights.
- **Out of the way in the tray.** While it runs, its icon sits in the system tray (the menu bar on
  macOS). On Windows and Linux, minimize the window to put it there; click the icon to bring it back.
  Starting the app again brings the open window forward instead of opening a second one.
- **Speaks your language.** The window comes in English, Chinese (simplified), Spanish, Portuguese
  (Brazil), Russian, Japanese, German, French, Korean and Indonesian. It follows the system's display
  language; **Settings → General → Language** changes it at once. The command line and the Windows
  installer stay in English.
- **Keeps your sessions reopenable.** Claude Code deletes sessions after 30 days unless told
  otherwise. clai-reopen offers to keep them for 100 years, once, in the window; Settings has the same.
- **Backs up your sessions, and restores them on another computer.** Pick a folder, for example in
  Google Drive, iCloud Drive or OneDrive, and clai-reopen copies every session there, by hand or
  automatically, optionally with a password. The **Backups** tab restores them, from this computer or
  any other that backs up to the same folder. Sign-in files are never copied.
  [How it works](docs/backup.md).
- **Each CLI's session settings in one place.** Settings has a page for Claude Code, Codex and
  Antigravity, for Windows and each WSL distro: how long sessions are kept, when a long conversation is
  compacted (Claude Code also when it sits idle), and a cleanup of old Antigravity conversations.
- **Updates itself.** It checks GitHub at start and every 6 hours, and offers a new version in the window
  and the tray.
  One click downloads it, checks its SHA-256 and installs it the way you installed clai-reopen.
- **Careful by default.**
  - It changes the CLIs' settings only when you ask: the tracking hook, how long Claude Code keeps
    sessions, and when Claude Code and Codex compact a conversation. Each file is backed up first.
  - It never opens a second copy of a session that is still running, and never restores over one.
  - Its only network request is the check for a new version, which you can turn off. No telemetry.
    Backups are files in a folder; whether they go anywhere is up to your sync app.
- **Lightweight.** It uses only the Python standard library (plus `cryptography`, for password-protected
  backups only), and the downloads are standalone
  executables. There is an installer for Windows (no admin rights) and packages for Debian, Ubuntu,
  Fedora and openSUSE.

## Download

| Platform | Download | What's inside |
|---|---|---|
| **Windows** 10 / 11, x64: installer | [clai-reopen-*version*-windows-x64.msi](https://github.com/ScherbakovMike/clai-reopen/releases/latest) | installs for your user (no admin rights) with a Start menu shortcut, and puts `clai-reopen` on your PATH; a newer `.msi` updates it |
| **Windows** 10 / 11, x64: zip | [clai-reopen-*version*-windows-x64.zip](https://github.com/ScherbakovMike/clai-reopen/releases/latest) | `clai-reopen-gui.exe` (the app), `clai-reopen.exe` (command line) |
| **macOS**, Apple silicon | [clai-reopen-*version*-macos-arm64.zip](https://github.com/ScherbakovMike/clai-reopen/releases/latest) | `clai-reopen.app`, `clai-reopen` (command line) |
| **macOS**, Intel | [clai-reopen-*version*-macos-x64.zip](https://github.com/ScherbakovMike/clai-reopen/releases/latest) | `clai-reopen.app`, `clai-reopen` (command line) |
| **Linux**, x64: Debian, Ubuntu | [clai-reopen-*version*-linux-x64.deb](https://github.com/ScherbakovMike/clai-reopen/releases/latest) | `sudo apt install ./clai-reopen-*-linux-x64.deb`: `clai-reopen` in `/usr/bin` and in the app menu |
| **Linux**, x64: Fedora, openSUSE | [clai-reopen-*version*-linux-x64.rpm](https://github.com/ScherbakovMike/clai-reopen/releases/latest) | `sudo dnf install ./clai-reopen-*-linux-x64.rpm` (or `zypper install`): the same |
| **Linux**, x64: any distribution | [clai-reopen-*version*-linux-x64.tar.gz](https://github.com/ScherbakovMike/clai-reopen/releases/latest) | `clai-reopen` (app and command line in one file) |

On Linux every download needs glibc 2.35 or newer: Ubuntu 22.04, Debian 12, Fedora 36, openSUSE Leap 15.6
or later.

The file names carry the version, for example `clai-reopen-0.7.0-windows-x64.zip`. The links open the
[latest release](https://github.com/ScherbakovMike/clai-reopen/releases/latest). Every version, its
release notes and its checksums are on the [Releases page](https://github.com/ScherbakovMike/clai-reopen/releases).

Or with a package manager:

```sh
# macOS, Homebrew
brew install --cask scherbakovmike/tap/clai-reopen

# Windows, Scoop
scoop bucket add clai-reopen https://github.com/ScherbakovMike/scoop-bucket
scoop install clai-reopen/clai-reopen
```

The cask and the Scoop manifest are updated by themselves within a few hours of each release.


> [!NOTE]
> The executables and the Windows installer are not code-signed yet.
> - **Windows:** if SmartScreen says *Windows protected your PC*, click **More info → Run anyway**.
> - **macOS:** the first time, Control-click `clai-reopen.app` and choose **Open**. On macOS 15 or
>   later, try to open it once, then go to System Settings → Privacy & Security and click **Open Anyway**.
>   Alternatively: `xattr -dr com.apple.quarantine clai-reopen.app clai-reopen`

<details>
<summary><b>Verify a download</b></summary>

Compare the archive's SHA-256 with the line for it in the release's `clai-reopen-<version>-SHA256SUMS.txt`
(here for 0.7.0):

```sh
sha256sum -c clai-reopen-0.7.0-SHA256SUMS.txt --ignore-missing              # Linux
shasum -a 256 -c clai-reopen-0.7.0-SHA256SUMS.txt --ignore-missing          # macOS
Get-FileHash .\clai-reopen-0.7.0-windows-x64.zip -Algorithm SHA256         # Windows (PowerShell)
```

The archives are built by GitHub Actions from the tagged source. Releases built since the repository
went public also carry a
[build provenance attestation](https://docs.github.com/en/actions/security-for-github-actions/using-artifact-attestations)
that proves which workflow run built them:
`gh attestation verify clai-reopen-0.7.0-windows-x64.zip -R ScherbakovMike/clai-reopen`

</details>

<details>
<summary><b>Install with pipx or uv instead</b> (Python 3.10 or newer)</summary>

clai-reopen is [on PyPI](https://pypi.org/project/clai-reopen/):

```sh
pipx install clai-reopen
# or
uv tool install clai-reopen
```

The latest code from GitHub: `pipx install git+https://github.com/ScherbakovMike/clai-reopen`.

This installs `clai-reopen` and `clai-reopen-gui` (the window without a console window on Windows).
Tkinter must be available:
- **Linux:** `sudo apt install python3-tk` or `sudo dnf install python3-tkinter`.
- **macOS:** use Python from python.org, or Homebrew Python with `brew install python-tk`.
  Apple's `/usr/bin/python3` ships Tk 8.5, which does not work.

</details>

## Quick start

1. **Install:** on Windows, run the `.msi`; on Linux, install the `.deb` or `.rpm`. Otherwise unzip to a
   folder where it will stay, for example `~/Applications`; startup at sign-in remembers this location.
2. **Start it:** from the installer's last page or the Start menu (Windows; from the zip,
   `clai-reopen-gui.exe`), `clai-reopen.app` on macOS, the app menu or `clai-reopen gui` on Linux.
3. **Click Turn on** when it offers to start when you sign in (it is also under Settings → General).

That's it. After the next restart the window appears by itself if any session was interrupted:
check the ones you want back and click **Reopen**.

> [!TIP]
> Keep startup on. Its background watcher (one snapshot a minute) is what lets clai-reopen tell a
> session that was *open* from one that was merely *recent*.

In the window:
- Double-click a row to reopen just that session.
- **Fork in ▾**, next to Reopen, starts a new session from a session's conversation in the CLI you pick,
  and leaves the original as it is. In its own CLI that's the CLI's fork (Claude Code's `--fork-session`,
  `codex fork`). Into Claude Code or Codex, clai-reopen writes the conversation as a new session of that
  CLI, which resumes it like any other. Antigravity starts with the conversation in a file it reads first.
  Tool calls come across as short notes; the model's hidden reasoning stays behind. Right-click a row to
  fork just that one, even a session that is running now.
- **Back up** copies the checked sessions to your [backup folder](docs/backup.md) right away. Once a
  folder is set, a cloud next to each session's status shows its backup: green with a check if it is up
  to date, amber with an arrow if the session changed since, grey and struck through if there is none.
- Right-click a row to copy its resume command, folder or id, or to stop offering it.
- **All sessions** browses everything from the last 30 days, in every environment.
- Keyboard: `Ctrl+Enter` reopens the checked sessions, `Ctrl+F` searches, `Ctrl+1` / `Ctrl+2` switch
  tabs, `F5` scans again.
- Closing the window hides it in the system tray (the menu bar on a Mac), and so does minimizing it on
  Windows and Linux (on a Mac, minimizing goes to the Dock as usual). Click the icon to bring the window
  back; its menu has **Quit**. While clai-reopen runs, it also watches which sessions are open, however
  it was started. On a Linux desktop without a tray, closing the window quits.

## Supported CLIs

| CLI | Sessions read from | "Still running" check | Reopened with |
|---|---|---|---|
| [Claude Code](https://docs.anthropic.com/en/docs/claude-code) | `~/.claude/sessions/*.json`, `~/.claude/projects/**/*.jsonl` | process id + start time | `claude --resume <id>` |
| [OpenAI Codex](https://github.com/openai/codex) | `~/.codex/sessions/**/rollout-*.jsonl` | `thread-writer-locks/<id>.lock` is held | `codex resume <id>` |
| [Google Antigravity](https://antigravity.google/) (`agy`) | `~/.gemini/antigravity-cli/conversation_summaries.db` | `presence/<id>.lock` is held | `agy --conversation <id>` |

Non-interactive runs (`claude -p`, `codex exec`, Antigravity print runs in a temporary folder) are
skipped. `CLAUDE_CONFIG_DIR` and `CODEX_HOME` are honoured.

## Command line

The same app works from a terminal: `clai-reopen` (`clai-reopen.exe` on Windows). On its own, it lists
the commands.

```sh
clai-reopen gui                 # the window
clai-reopen list                # what was open before the restart
clai-reopen list -v             # ... and the evidence for each session
clai-reopen list --all          # every recent session, including running ones
clai-reopen open                # reopen everything that was certainly or probably open
clai-reopen open 65d31cc9       # reopen specific sessions (an id prefix, or ENV/ID)
clai-reopen open --dry-run      # print the terminal commands instead of running them
clai-reopen dismiss 65d31       # stop offering a session
clai-reopen autostart enable    # start at sign-in (what the Turn on button does)
clai-reopen update --install    # install a new version, if there is one
clai-reopen retention keep      # have Claude Code keep sessions for 100 years
clai-reopen backup setup --folder "G:\My Drive"   # where backups go
clai-reopen backup              # back up what changed since the last backup
clai-reopen backups             # what's in the backup folder, from every computer
clai-reopen restore 65d31cc9    # put a backed-up session back
clai-reopen doctor              # what was found where, and which terminal will be used
```

**Why Windows has two programs.** A Windows program either has a console or doesn't, and that's fixed
when it's built. `clai-reopen.exe` has one, so it prints in your terminal and the terminal waits for it.
`clai-reopen-gui.exe` has none, so the window opens without a black console window next to it; the Start
menu, startup at sign-in and the installer use it. `clai-reopen gui` typed in a terminal starts
`clai-reopen-gui.exe` and gives you the prompt back, and double-clicking `clai-reopen.exe` opens the
window too. Linux and macOS don't need the split: one `clai-reopen` does both.

<details>
<summary><b>All commands and options</b></summary>

`-v` / `--verbose` works with every command; `clai-reopen --version` prints the version.

| Command | What it does | Options |
|---|---|---|
| `gui` | the window | `--theme auto\|light\|dark`, `--view before\|all\|backups`, `--demo` (made-up sessions), `--autostart` (only show the window if there is something to reopen) |
| `list` | interrupted sessions | `--all` (every session from the last 30 days), `--json`, `--env TEXT`, `--no-wsl` |
| `open [ID ...]` | reopen sessions | `--tier A,B,C` (when no ids are given; default `A,B`), `--force` (also sessions that are running: a second copy), `--dry-run`, `--env TEXT`, `--no-wsl` |
| `dismiss ID ...` | stop offering sessions | `--env TEXT`, `--no-wsl` |
| `snapshot` | record which sessions are live right now (the agent does this every 60 s) | |
| `agent` | the sign-in agent: offer to reopen, then keep snapshotting in the background | `--autostart`, `--no-window`, `--background` (start in the tray, offer nothing) |
| `hook install\|uninstall\|status` | the optional Claude Code tracking hook | `--env TEXT` |
| `autostart enable\|disable\|status` | start the agent at sign-in (per user, no admin rights) | |
| `update` | check GitHub for a new version | `--install` (download it, check its SHA-256 and install it the way this copy was installed), `--yes` (without asking), `--quiet` (Windows: the installer without its windows) |
| `retention [status\|keep]` | how long Claude Code keeps sessions (its `cleanupPeriodDays`), or keep them longer | `--days N` (default 36500, 100 years), `--env TEXT` |
| `backup [run\|status\|setup]` | back up sessions that changed, show the settings and last run, or change them | run: `--dry-run`, `--tool claude,codex,agy`, `--env TEXT`, `--folder PATH`, `--no-boot`; setup: `--folder PATH`, `--auto`/`--no-auto`, `--every 1\|6\|24\|168`, `--keep N`, `--encrypt`, `--remember`, `--wsl`, `--scripted` (each with a `--no-` form) |
| `backups` | list the backed-up sessions, from every computer | `--folder PATH`, `--machine TEXT`, `--json` |
| `restore ID ...` | restore backed-up sessions (an id prefix) | `--to-env TEXT`, `--map OLD=NEW`, `--as-copy`, `--force` (replace a session that has more in it here), `--dry-run`, `--machine TEXT`, `--folder PATH`, `--no-wsl` |
| `doctor` | diagnose discovery, terminals and hooks | `--no-wsl`, `--env` |

`--env TEXT` keeps only environments whose id contains the text. Ids look like `win:<host>`,
`wsl:<distro>:<user>`, `linux:<machine-id>` and `mac:<host>`. `--no-wsl` skips the WSL distros (on
Windows) or the Windows host (inside WSL).

</details>

## How it works

Each CLI leaves traces while a session runs: Claude Code a registry entry per running session, Codex a
lock file it deletes on a clean exit, and Antigravity a presence lock. After a restart, clai-reopen
compares those traces with what is actually running and with its own snapshots, and sorts the
sessions into three tiers:

| Tier | Shown as | Evidence |
|---|---|---|
| A | *was open*, or *was working* when it was in the middle of a reply | Left behind by a process that is gone, seen open in a snapshot just before the restart, or started and never ended (tracking hook) |
| B | *probably open* | Open in an older snapshot, or ended exactly at shutdown time (tracking hook) |
| C | *recently active* | Used within 12 hours before the restart (configurable) |

Tiers A and B are pre-selected. Sessions shown as *running now* are still open somewhere and can't be
selected, so you never get a second copy. Sessions that are running now, that you just reopened or dismissed,
or that you closed yourself are not offered. The full story, including WSL and the optional tracking
hook, is in **[How it works](docs/how-it-works.md)**. Every setting is described in
**[Configuration](docs/configuration.md)**.

## Privacy

Everything stays on your machine. The one network request is the check for a new version (at start
and every 6 hours): it asks GitHub's API for clai-reopen's latest release and sends nothing about you
or your sessions (only the app's version, in the User-Agent). Turn it off with **Check for new versions**
in Settings → About.
Updates are downloaded only from this repository's releases and installed only if they match the SHA-256
GitHub publishes for them.

clai-reopen reads metadata from the CLIs' session files (folder, git branch, title, first and last
prompt) to show them in the window, and never writes prompt text to its log. Backups are different:
they copy whole sessions, prompts and tool output included, into the folder you choose. Use a password
for them if that folder is in the cloud ([details](docs/backup.md#password-protection)). Its own state is a small JSON file of session ids, folders,
titles and timestamps. See [what it stores and where](docs/configuration.md#files-and-environment-variables).

## FAQ

<details>
<summary><b>How do I get all my Claude Code sessions back after a restart?</b></summary>

By hand: in each project folder, run `claude --resume` and pick the session from the list
(`codex resume` for Codex, `agy --conversation <id>` for Antigravity). With clai-reopen: open it, or let
it start at sign-in, keep the sessions you want checked and click **Reopen**. Each one opens in its own
terminal tab, in its own folder, in the right WSL distro if it ran there.

</details>

<details>
<summary><b>A session I expected is missing</b></summary>

Run `clai-reopen list --all -v` to see every session found and why each one was or wasn't offered,
and `clai-reopen doctor` to see which folders were read in which environment. Without the startup
agent, Antigravity conversations can only be offered as *recently active*: Antigravity never deletes
its lock files, so only a snapshot taken while it ran can prove it was open.

</details>

<details>
<summary><b>Where is the tray icon?</b></summary>

- **Windows 11** puts new icons in the overflow behind the **^** next to the clock. Drag the icon onto
  the taskbar to keep it in sight.
- **macOS** shows it in the menu bar, near the clock. While the window is hidden there, the app has
  no Dock icon. Minimizing still sends the window to the Dock, as on any Mac.
- **Linux** desktops show it if they have a tray: KDE Plasma, XFCE, Cinnamon, MATE, LXQt and Budgie
  do. GNOME needs the AppIndicator extension, which Ubuntu includes. Without a tray, minimizing works
  as usual.

To have no icon at all, turn off **Show an icon in the system tray** in Settings → General.

</details>

<details>
<summary><b>It offers a session I closed on purpose</b></summary>

Select it and click **Don't offer again** (or `clai-reopen dismiss <id>`). To have closed sessions
never offered at all, install the optional Claude Code tracking hook in Settings → Claude Code
(or with `clai-reopen hook install`).

</details>

<details>
<summary><b>A Codex session shows as running although its terminal is closed</b></summary>

Codex runs a background app-server that keeps a session alive after its terminal closes without
`/exit`. Attach to it with `codex resume <id>` or `clai-reopen open --force <id>`. A restart ends that
service, and the session is then offered like any other.

</details>

<details>
<summary><b>Does it need admin rights or sudo?</b></summary>

No. Startup at sign-in is per user: a value under `HKCU\…\Run` on Windows,
`~/.config/autostart/clai-reopen.desktop` on Linux, and `~/Library/LaunchAgents/io.github.clai-reopen.agent.plist`
on macOS. Inside WSL there is no sign-in, so turn startup on in the Windows app: it covers every distro.

</details>

<details>
<summary><b>How do I update?</b></summary>

clai-reopen checks GitHub when it starts (unless it did in the last hour) and every 6 hours; **Check now**
in Settings → About checks at once. When there is a new version, the window says so, the tray
icon's menu gets **Update to …**, and while the window is hidden a notification appears once (on macOS
only the menu item and the window). **Install** downloads it, checks its SHA-256, and installs it the
way this copy was installed:

- **Windows installer:** runs the new `.msi`, which closes clai-reopen, replaces it and starts the
  background watcher again.
- **Zip, `.tar.gz`, macOS:** replaces the programs in the folder and restarts clai-reopen.
- **`.deb`, `.rpm`:** installs the new package with apt, dnf or zypper, after asking for your password.
  Where the desktop has no password dialog (openSUSE doesn't install `pkexec`), a terminal opens and
  `sudo` asks there.
- **pipx or uv:** tells you the command: `pipx upgrade clai-reopen` (or `uv tool upgrade clai-reopen`).
- **Scoop or Homebrew:** tells you the command, so the package manager keeps track of the version:
  `brew upgrade --cask clai-reopen`, or `scoop update clai-reopen` after quitting clai-reopen from its
  tray icon (Scoop won't replace a program that is running).

From a terminal: `clai-reopen update`, then `clai-reopen update --install`. **Skip this version** stops
offering that version. Your settings and history are kept in every case.

By hand works too: run the newer `.msi` (an older one is refused), install the newer package, or unzip
the new archive over the old folder (the folder inside is always `clai-reopen`, so startup at sign-in
keeps pointing at the right place). Moving from the zip to the installer: run the `.msi`; startup at
sign-in then starts the installed copy, and the unzipped folder can be deleted.

</details>

<details>
<summary><b>Why does it ask to keep Claude Code's sessions longer?</b></summary>

Claude Code deletes sessions older than its `cleanupPeriodDays` setting, 30 days unless set, and a
deleted session can't be reopened. **Keep 100 years** sets `cleanupPeriodDays` to 36500 in that
environment's `~/.claude/settings.json`, after a backup next to it, and changes nothing else. (`0` does
not mean "never": Claude Code rejects it.)

Settings → Claude Code shows the value for Windows and each WSL distro (pick one under
**Environment**), lets you choose another, and has the question's switch.
A value your organization sets in Claude Code's managed settings comes first; clai-reopen shows it and
leaves it alone. `clai-reopen retention` shows the same from a terminal.

</details>

<details>
<summary><b>Which of the CLIs' own settings can it change?</b></summary>

Only session settings, each on its own page of Settings, for one environment at a time. Nothing is
written until you click **Save**, and each file is backed up next to itself first.

| Tab | Setting | Where it's stored |
|---|---|---|
| Claude Code | **Keep for**: how long sessions are kept | `cleanupPeriodDays` in `~/.claude/settings.json` |
| | **Compact automatically**, and **Compact at** a size | `autoCompactEnabled`, `autoCompactWindow` |
| | **Compact when idle**: after about an hour without a message, a conversation of 200K tokens or more is compacted, so the next message doesn't resend it all | `idleCompaction` |
| | **Prompt cache**: automatic, 5 minutes or 1 hour. Idle compaction needs the 1-hour cache | `promptCacheTtl` |
| Codex | **Compact at** a size (automatic is 90% of the context) | `model_auto_compact_token_limit` in `~/.codex/config.toml` |
| | **Compact after a reply** once the context is this full | `model_post_turn_compact_threshold_percent` |
| Antigravity | **Delete conversations not used in** 30 days to a year, after a question | runs `agy conversations clean` |

Claude Code's idle time itself can't be set: Claude Code waits about an hour. Codex never deletes
sessions and never compacts because a session is idle. Antigravity keeps every conversation until
you delete it, and has no setting for its compaction.

If your account isn't allowed to change one of these files, clai-reopen asks before going further. On
Windows it can make the change with administrator rights, after Windows asks you to allow it. In WSL,
when the file belongs to another user, it can write it as root; WSL doesn't ask for a password for that,
and the file keeps its owner and permissions. A file marked read-only is changed and stays read-only.

</details>

<details>
<summary><b>I moved the app and startup stopped working</b></summary>

Startup remembers where the app was. Open it from its new place and turn **Start clai-reopen when I sign
in** off and on again in Settings (or run `clai-reopen autostart enable`).

</details>

<details>
<summary><b>How do I uninstall it?</b></summary>

**Windows installer:** Settings → Apps → Installed apps → clai-reopen → Uninstall. That also turns
startup at sign-in off and takes clai-reopen off your PATH.

**Otherwise:**

```sh
clai-reopen autostart disable
clai-reopen hook uninstall      # only if you installed the tracking hook
sudo apt remove clai-reopen     # the .deb (or: sudo dnf remove clai-reopen for the .rpm)
```

Then delete the app (or `pipx uninstall clai-reopen`), and optionally its
[config and state folders](docs/configuration.md#files-and-environment-variables) and `~/.clai-reopen/`.

</details>

## Limitations

- A resumed session starts with the CLI's default flags. Claude's `--model`, permission mode and
  `--add-dir`, and Codex's and Antigravity's model and sandbox options, are not restored yet.
- The CLIs' session formats are internal and change between versions. Parsing is defensive, and
  `clai-reopen doctor` and `list -v` show what was read.
- Background sessions (`claude --bg`) are out of scope; Claude Code has `claude respawn` for those.
- Reopening in Terminal.app is tested end to end on GitHub's macOS runners. The iTerm2 launcher is
  covered by unit tests only.

## Contributing

Bug reports, ideas and pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md). To report a
security problem, follow [SECURITY.md](SECURITY.md). Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## Author

Made by **Mikhail Shcherbakov**:
[mikescherbakov.com](https://mikescherbakov.com) ·
[LinkedIn](https://www.linkedin.com/in/mikescherbakov/) ·
[scherbakov.mike@gmail.com](mailto:scherbakov.mike@gmail.com)

If clai-reopen saved your sessions, a ⭐ on GitHub helps others find it.

## License

[MIT](LICENSE). Claude Code, Codex and Antigravity are trademarks of their owners. clai-reopen is an
independent project and is not affiliated with Anthropic, OpenAI or Google.
