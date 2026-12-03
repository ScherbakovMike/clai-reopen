# Changelog

All notable changes to clai-reopen are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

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

[Unreleased]: https://github.com/ScherbakovMike/clai-reopen/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/ScherbakovMike/clai-reopen/releases/tag/v0.1.0
