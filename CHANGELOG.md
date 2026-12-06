# Changelog

All notable changes to clai-reopen are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- A Windows installer, `clai-reopen-<version>-windows-x64.msi`. It installs for the current user without
  admin rights (into `%LOCALAPPDATA%\Programs\clai-reopen`), adds a Start menu shortcut and puts
  `clai-reopen` on the user's PATH. Running a newer `.msi` updates the installed version: it closes
  clai-reopen first and starts the background watcher again afterwards. An older `.msi` is refused.
  Uninstalling (Settings → Apps) also turns startup at sign-in off. If startup pointed at an unzipped
  copy, installing points it at the installed one.
- `clai-reopen agent --background`: start the background watcher in the tray without offering anything.

### Fixed

- Windows: turning on startup at sign-in failed with "The system cannot find the file specified" on a
  user profile where nothing had registered a startup program yet (no `Run` key in the registry).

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

[Unreleased]: https://github.com/ScherbakovMike/clai-reopen/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/ScherbakovMike/clai-reopen/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/ScherbakovMike/clai-reopen/releases/tag/v0.1.0
