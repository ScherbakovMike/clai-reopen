# Changelog

All notable changes to clai-reopen are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.7.0] - 2027-01-01

### Added

- Session backups. Settings → **Backup** copies your Claude Code, Codex and Antigravity sessions into a
  folder you choose. In a Google Drive, iCloud Drive, OneDrive or Dropbox folder, the sync app takes
  them to your other computers; clai-reopen finds those folders and offers them with one click.
  - Each session is one zip of its files exactly as the CLI wrote them. Sign-in files are never copied.
  - Only sessions that changed are copied again. The newest copy and 3 older ones are kept.
  - Automatic backups every hour, 6 hours, day or week, while clai-reopen watches in the background.
    The first backup says how much it will copy and asks first.
  - A big session shows how far its copy has got, in gigabytes: some Claude Code sessions are
    larger than 1 GB.
  - Optional password: AES-256-GCM, the list of sessions included. Windows, macOS and Linux keep the key
    in DPAPI, the Keychain or the Secret Service when you let them.
  - On Windows, WSL distros that are running are backed up too; a stopped one is never started for it.
- A **Backups** tab (Ctrl+3) lists the backed-up sessions from every computer, marks the ones that are
  only in the backup or newer there, and restores them. A session that is running is never restored
  over, one with more in it here is replaced only if you agree, and whatever is replaced is kept in a
  `.clai-reopen-restore` folder. Folders that don't exist on this computer are mapped to its home folder.
  **Restore as a copy** gives a Claude Code or Codex session a new id.
- **Back up now** in the tray menu, once a backup folder is set.
- Commands: `clai-reopen backup` (with `setup`, `status`, `--dry-run`), `clai-reopen backups` and
  `clai-reopen restore ID… [--map OLD=NEW] [--to-env …] [--as-copy]`. `clai-reopen gui --view backups`.
- An `encryption` extra for pip installs (`pipx install "clai-reopen[encryption]"`). The installers and
  standalone downloads include it.
- **Back up** next to Reopen, and **Back up this session** in the right-click menu: the checked sessions
  go to the backup folder now, whatever the backup settings include.
- A cloud next to each session's status shows its backup: up to date, changed since the last backup, or
  none. Point at it for when the last backup was made, or why a session isn't backed up.

### Changed

- **Fork** is now **Fork in ▾**, with a menu of the CLIs, and the right-click menu has **Fork in ▸**.
  Any session can continue in any CLI that's installed where it is:
  - in its own CLI, the CLI forks it, as before;
  - into Claude Code or Codex, the conversation is written as a new session of that CLI, titled
    "From Codex: …" and so on, which it resumes like any other;
  - into Antigravity, which can't take another CLI's session, it starts with the conversation in a
    file it reads first.

  Tool calls come across as short notes, and the model's hidden reasoning stays behind. Antigravity
  sessions can now be forked too, into any of the three.
- In a narrow window, or in a language with long words, Back up and Fork in show just their icons.
- Settings lists its pages down the left side, each with an icon, instead of in a row of tabs along
  the top. Up and Down move between them.
- A theme picked in Settings applies when you click Save. It used to wait until the window was opened
  again.

### Fixed

- A session you reopened and then closed, terminal and all, can be reopened again. It used to stay
  "Reopened" until the next restart, and Reopen skipped it. Now Rescan offers it again once it's closed.
  A "Reopened" session also keeps Reopen in its right-click menu; in the first minute, while its terminal
  may still be opening, it asks before opening a second copy.

## [0.6.4] - 2026-12-13

### Changed

- `clai-reopen` with no command now lists the commands instead of opening the window. The window is
  `clai-reopen gui`, the Start menu or app menu entry, `clai-reopen.app`, or `clai-reopen-gui.exe`.
- On Windows, `clai-reopen gui` typed in a terminal starts `clai-reopen-gui.exe` and gives the prompt
  back right away. Before, the window ran inside the console program and kept the terminal busy until
  it closed. Double-clicking `clai-reopen.exe` still opens the window, now without a console window
  staying open behind it.

## [0.6.3] - 2026-12-12

### Added

- When your account can't change `~/.claude/settings.json` or `~/.codex/config.toml`, Save offers a way
  through instead of stopping at "access denied". On Windows it changes the file with administrator
  rights, after Windows asks you to allow that. In WSL, for a file that belongs to another user, it
  writes as root, keeping the file's owner and permissions. A backup is made first either way. The
  same goes for Keep 100 years and for installing the tracking hook.

### Fixed

- Install in the update bar now asks GitHub again before downloading. It used to install the version
  found at the last check, which could be a day old: a copy of 0.3.0 offered 0.6.0 when 0.6.2 was out,
  and then had to update a second time.
- A settings file marked read-only on Windows can be saved again, and stays read-only.

## [0.6.2] - 2026-12-11

### Added

- Install with Homebrew on macOS (`brew install --cask scherbakovmike/tap/clai-reopen`) or with Scoop
  on Windows (`scoop bucket add clai-reopen https://github.com/ScherbakovMike/scoop-bucket`, then
  `scoop install clai-reopen/clai-reopen`). Both follow each release by themselves.

### Changed

- A copy installed with Scoop or as a Homebrew cask leaves updates to that package manager: the window
  says to run `scoop update clai-reopen` (after quitting clai-reopen, since Scoop won't replace a
  running program) or `brew upgrade --cask clai-reopen` instead of replacing the files itself.

### Fixed

- Uninstalling a Scoop copy now turns off its start at sign-in. The startup entry names the program
  through Scoop's `current` link, and clai-reopen didn't recognize that as itself.
- On macOS, start at login turned on from the `clai-reopen` command of a Homebrew install now runs the
  app in Applications. Before, it ran the command from a folder named after the version, which the
  next upgrade deletes.

## [0.6.1] - 2026-12-10

### Added

- clai-reopen is on PyPI: `pipx install clai-reopen`, or `uv tool install clai-reopen`. Each release
  is published there too.
- A website with downloads for each system: https://scherbakovmike.github.io/clai-reopen/
- The README opens with a short demo of a restart and Reopen.

## [0.6.0] - 2026-12-10

### Added

- Settings has a tab for each CLI's session settings, for Windows and each WSL distro (pick one under
  **Environment**):
  - **Claude Code**: how long sessions are kept (a choice from 30 days to 100 years instead of one
    button), automatic compaction and the size it starts at, compaction when a conversation sits idle,
    and the prompt cache (automatic, 5 minutes or 1 hour), which idle compaction depends on.
  - **Codex**: the size it compacts at, and compaction after a reply once the context is this full.
    Codex keeps sessions until you delete them, so there's no keep time.
  - **Antigravity**: how many conversations it keeps, and **Delete…** for ones not used in 30 days to a
    year. It runs Antigravity's own cleanup and asks first, with the number and size.

  Nothing is written until **Save**; each file is backed up first, and values an organization sets
  are left alone.

## [0.5.1] - 2026-12-10

### Changed

- **Check for new versions** and **Check now** are now in Settings → About, next to the version number,
  instead of in Settings → General.

## [0.5.0] - 2026-12-09

### Added

- **Fork**, a plain button next to Reopen and an item in a session's right-click menu: it starts a new
  session that continues from the session's conversation and leaves the original as it is
  (`claude --resume <id> --fork-session`, `codex fork <id>`). A running session can be forked from its
  menu too. Antigravity has no way to fork, so its sessions are skipped and its menu item says so.

### Changed

- Tooltips of buttons low in a window (the bottom bar's) open above the button, inside the window, instead
  of below the window's edge, where a maximized window's tooltips were cut off.
- A result line longer than the room beside the selection count ("Opened 3 sessions · 1 failed · ...", in
  some languages) ends in … with the whole line in its tooltip; it used to run over the count.

## [0.4.0] - 2026-12-09

### Added

- The window speaks ten languages: English, Chinese (simplified), Spanish, Portuguese (Brazil), Russian,
  Japanese, German, French, Korean and Indonesian. It takes the system's display language (on Windows the
  language Windows shows, on macOS the preferred languages, on Linux `LANGUAGE`, `LC_ALL`, `LC_MESSAGES`
  or `LANG`), and English for any other. **Settings → General → Language** chooses another; the window
  changes as soon as you save. The tray menu, notifications, dialogs and the update and retention messages
  follow it. The command line and the Windows installer stay in English.

### Fixed

- The bar offering a new version cut off a long hint (how to update a copy installed with pipx or uv, or
  the installer's progress) under its buttons; it wraps now.

## [0.3.2] - 2026-12-08

### Changed

- New versions are noticed sooner. clai-reopen asks GitHub when it starts (unless it did in the last
  hour) and every 6 hours while it runs, instead of once a day; a release could take a day to be offered.

## [0.3.1] - 2026-12-07

### Fixed

- Closing the window quit clai-reopen when you had started it yourself (from the Start menu, the app
  menu, Finder or a terminal): only the window of the startup at sign-in went into the tray. On every
  system, closing the window (or pressing Escape) now hides it in the tray or the macOS menu bar, and
  **Quit** in the icon's menu ends clai-reopen. Where there is no tray icon (GNOME without the
  AppIndicator extension), closing still quits.
- clai-reopen started by yourself now also watches which sessions are open while it runs, if **Keep
  watching in the background** is on (the default), as the startup at sign-in does. Before, nothing
  watched after **Quit** in the tray until the next sign-in, even with clai-reopen open again.

## [0.3.0] - 2026-12-06

### Added

- A Windows installer, `clai-reopen-<version>-windows-x64.msi`. It installs for the current user without
  admin rights (into `%LOCALAPPDATA%\Programs\clai-reopen`), adds a Start menu shortcut and puts
  `clai-reopen` on the user's PATH. Running a newer `.msi` updates the installed version: it closes
  clai-reopen first and starts the background watcher again afterwards. An older `.msi` is refused.
  Uninstalling (Settings → Apps) also turns startup at sign-in off. If startup pointed at an unzipped
  copy, installing points it at the installed one.
- `clai-reopen agent --background`: start the background watcher in the tray without offering anything.
- Updates from inside the app. Once a day clai-reopen asks GitHub for the latest release (it sends
  nothing about you; **Check for new versions** in Settings turns it off). A new version shows in the
  window and in the tray icon's menu, and once as a notification while the window is hidden (not on
  macOS). **Install** downloads it, checks its SHA-256 against the release, and installs it the way
  clai-reopen was installed: the `.msi`, the new programs in an unzipped folder, or the new `.deb` or
  `.rpm` package. Then clai-reopen restarts. **Skip this version** stops offering it.
- `clai-reopen update` shows whether there is a new version; `clai-reopen update --install` installs it.
- Linux packages: `clai-reopen-<version>-linux-x64.deb` (Debian, Ubuntu) and `.rpm` (Fedora, openSUSE).
  They install `clai-reopen` into `/usr/bin` with an app-menu entry, and a newer package updates it.
- Keeping Claude Code's sessions: Claude Code deletes sessions after 30 days unless its
  `cleanupPeriodDays` setting says otherwise, and then they can't be reopened. When clai-reopen starts
  and finds a shorter period, it asks once whether to keep sessions for 100 years. **Keep 100 years**
  sets `cleanupPeriodDays` to 36500 in that environment's Claude settings (after a backup). A value from
  an organization's managed settings is shown and left alone. `clai-reopen retention` shows it, and
  `clai-reopen retention keep` changes it.

### Changed

- Settings has tabs: General, Reopening, Claude Code (how long sessions are kept, and the tracking hook)
  and About.

### Fixed

- Windows: turning on startup at sign-in failed with "The system cannot find the file specified" on a
  user profile where nothing had registered a startup program yet (no `Run` key in the registry).
- A clai-reopen started from a built clai-reopen inherited its launcher's settings: started again from
  the same path, for example `clai-reopen` typed in a terminal that clai-reopen opened, it ran from the
  first one's temporary files, and failed once that had closed ("Tk data directory not found").
- Programs started by a built clai-reopen no longer see its unpacked files. On Linux they found its bundled
  libraries first: the terminals it opens, and the package manager of an update (Fedora's `dnf` failed on
  the older OpenSSL). On every system, a Python program using Tk in a reopened terminal looked for Tk in a
  folder that was deleted when clai-reopen exited.
- GNOME: minimizing the window didn't hide it in the tray, and starting clai-reopen again didn't bring
  back a minimized window. GNOME keeps a minimized window on screen as far as the app can tell; it now
  asks the window manager.
- Linux updates on a desktop without a graphical password prompt (openSUSE doesn't install `pkexec`)
  failed with "sudo exit code 1". A terminal now opens where `sudo` asks for the password, and
  clai-reopen restarts once the package is installed. If there is no terminal, it says what to run.
- XFCE: reopening sessions opened a window for each, every one with an extra empty shell tab. They now
  open as the tabs of one new window, next to any terminal that is already open.
- Linux: after the package is removed, the desktop no longer tries to start clai-reopen at every
  sign-in: the startup entry names the program in `TryExec`. Entries written by older versions are
  updated when startup at sign-in is next turned on.
- Why an update failed is now written to the log.

## [0.2.0] - 2026-12-05

### Added

- A tray icon: the notification area on Windows, the menu bar on macOS, and the StatusNotifierItem tray
  on Linux (KDE, GNOME with the AppIndicator extension, XFCE and others). It shows the app's own icon.
  Click it to open the window; its menu has **Open** and **Quit**. It is on by default and can be
  turned off in Settings → Startup.
- On Windows and Linux, minimizing the window hides it in the tray (on macOS it still goes to the
  Dock). On every platform the startup agent's window goes there when closed, and
  after a sign-in with nothing to offer the agent waits there instead of running invisibly. **Quit**
  stops it until the next sign-in.
- Starting the app again brings the open (or hidden) window forward instead of opening a second one.
- macOS: clicking the Dock icon brings back a hidden window. While the window is hidden in the menu
  bar, the app has no Dock icon.

### Changed

- The download files carry the version in their names, for example `clai-reopen-0.2.0-windows-x64.zip`
  and `clai-reopen-0.2.0-SHA256SUMS.txt`. The folder inside the archive is still `clai-reopen`.

## [0.1.0] - 2026-12-03

The first release.

### Find

- Finds the Claude Code, OpenAI Codex and Google Antigravity CLI sessions that were open before a
  restart, on Windows, in every WSL distro and user, on Linux and on macOS, in one list.
- Separates sessions that were certainly open (*was open*), probably open and recently active, and
  says why each one is offered.
- Never offers a session that is still running, was already reopened, was dismissed, or that you
  closed yourself (with the optional Claude Code tracking hook).

### Reopen

- Reopens each session in its original folder with its own resume command:
  - Windows Terminal: one window with a tab per session.
  - WSL: `wsl.exe` tabs in the right distro, as the right user.
  - Linux: your terminal emulator, or tmux when there is no display.
  - macOS: Terminal.app (no permission prompt) or iTerm2.
- Checks again just before launching, so a session resumed by hand meanwhile is not opened twice.

### App

- A window with *Before restart* and *All sessions* tabs, search, filters by CLI, environment and
  status, light and dark themes.
- Optional startup at sign-in (no admin rights): the window appears only when something was
  interrupted, and a background watcher snapshots the live sessions once a minute.
- A command line with `list`, `open`, `dismiss`, `doctor`, `hook` and `autostart`.

### Downloads

- Standalone executables for Windows x64, Linux x64, macOS Apple silicon and macOS Intel.

[Unreleased]: https://github.com/ScherbakovMike/clai-reopen/compare/v0.7.0...HEAD
[0.7.0]: https://github.com/ScherbakovMike/clai-reopen/compare/v0.6.4...v0.7.0
[0.6.4]: https://github.com/ScherbakovMike/clai-reopen/compare/v0.6.3...v0.6.4
[0.6.3]: https://github.com/ScherbakovMike/clai-reopen/compare/v0.6.2...v0.6.3
[0.6.2]: https://github.com/ScherbakovMike/clai-reopen/compare/v0.6.1...v0.6.2
[0.6.1]: https://github.com/ScherbakovMike/clai-reopen/compare/v0.6.0...v0.6.1
[0.6.0]: https://github.com/ScherbakovMike/clai-reopen/compare/v0.5.1...v0.6.0
[0.5.1]: https://github.com/ScherbakovMike/clai-reopen/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/ScherbakovMike/clai-reopen/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/ScherbakovMike/clai-reopen/compare/v0.3.2...v0.4.0
[0.3.2]: https://github.com/ScherbakovMike/clai-reopen/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/ScherbakovMike/clai-reopen/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/ScherbakovMike/clai-reopen/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/ScherbakovMike/clai-reopen/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/ScherbakovMike/clai-reopen/releases/tag/v0.1.0
