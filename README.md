# clai-reopen

Restore the AI coding CLI sessions that were open before your PC restarted.

## Supported CLIs

| CLI | Sessions read from | Live check | Reopened with |
|---|---|---|---|
| Claude Code | `~/.claude/sessions/*.json` (live registry), `~/.claude/projects/**/*.jsonl` | Process id + start time | `claude --resume <id>` |
| Codex | `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` (`$CODEX_HOME`) | `thread-writer-locks/<id>.lock` is held | `codex resume <id>` |
| Antigravity | `~/.gemini/antigravity-cli/conversation_summaries.db` | `presence/<id>.lock` is held | `agy --conversation <id>` |

All three show up in one list, each with a small agent tile (CC / CX / AG). Detection works the same
way for all of them, and the filter toolbar can switch any agent or environment off.

**Non-interactive runs are skipped:** `claude -p`, `codex exec`, and Antigravity print runs whose only
workspace is a temp folder.

**Codex runs a background service.** When a Codex terminal is closed without `/exit`, the Codex
app-server keeps the session alive, so clai-reopen shows it as *running*. Use `codex resume <id>`, or
`clai-reopen open --force <id>`, to attach a terminal again. A restart ends that service, and the
session is then offered like any other.

If you keep many `claude` sessions open (on Windows, inside WSL distros, on Linux or macOS), a reboot
wipes out the terminals, and with them your memory of which sessions were open. **clai-reopen**
finds them and reopens each one with `claude --resume <id>`, in its original folder and environment.

- **Finds every session on the machine.** On Windows it covers the host *and* every WSL distro and
  user, all in one list. Inside WSL it covers the distro and the Windows host. It also runs natively
  on Linux and macOS.
- **Knows which sessions were open at the restart**, not just which were recent (see *How detection works*).
- **Reopens in one click.** Windows Terminal gets one window with a tab per session; WSL sessions open
  in their distro with `wsl.exe`. On Linux it uses your terminal emulator (or tmux when there's no
  display); on macOS, Terminal.app or iTerm2.
- **Runs at login** and only shows its window when there is something to reopen.
- **Zero-touch by default.** It never changes Claude's configuration. A tracking hook for exact
  results is optional.
- Pure Python standard library (Tkinter GUI) with no dependencies.

## Install

```sh
pipx install clai-reopen        # or: uv tool install clai-reopen
clai-reopen autostart enable    # run at login (recommended)
```

From a checkout: `pipx install .` or `pip install -e .`

**Linux:** Tkinter must be installed (`sudo apt install python3-tk` / `dnf install python3-tkinter`).
**macOS:** use Python from python.org, or Homebrew Python with `brew install python-tk`. Apple's
`/usr/bin/python3` ships Tk 8.5, which doesn't work. The first reopen asks for permission to control
Terminal/iTerm; you can change that later under System Settings → Privacy & Security → Automation.
**WSL:** for the GUI inside WSL you need WSLg (included with Windows 11). Running the app on the
Windows host already covers every distro.

Standalone binaries built with PyInstaller can be produced with `packaging/build.py` (see *Development*).

## Use

```sh
clai-reopen                 # the window
clai-reopen list            # what was open before the restart (-v shows why)
clai-reopen list --all      # every recent session, including running ones
clai-reopen open            # reopen everything that was certainly/probably open (tiers A,B)
clai-reopen open 65d31cc9   # reopen specific sessions (id prefix, or ENV/ID)
clai-reopen open --dry-run  # print the terminal commands instead
clai-reopen dismiss 65d31   # stop offering a session
clai-reopen doctor          # what was found where, which terminal will be used
```

The window has two tabs:
- **Before restart** lists the interrupted sessions. Sessions that were certainly or probably open
  are pre-checked.
- **All sessions** is a browser over every environment. It shows which sessions are running right now,
  and any of the others can be reopened.

Double-click a row to reopen just that session. **Copy command** puts the resume command on the clipboard.

## How detection works

Claude Code keeps a small registry of running sessions (`~/.claude/sessions/<pid>.json`) and a
transcript per session (`~/.claude/projects/<folder>/<session-id>.jsonl`). clai-reopen combines:

| Tier | Shown as | Evidence |
|---|---|---|
| A | *was open* | Either the session is still listed in Claude's registry but its process is gone, or clai-reopen's own snapshot taken just before the restart had it open, or the tracking hook saw it start but never end |
| B | *probably open* | It was open in an older snapshot, or the hook saw it end exactly at shutdown time |
| C | *recently active* | Its transcript was written to within `lookback_hours` (default 12) before the restart |

Sessions that are running now, that you already reopened, that you dismissed, or that you closed
yourself (`/exit`, when the hook is installed) are not offered.

**Why snapshots?** The next time any `claude` starts, Claude Code prunes the registry entries of
dead sessions. The login agent therefore keeps watching in the background and snapshots the live
sessions every 60 s (cheap, and it never wakes a stopped WSL distro). After a reboot those snapshots
still say what was open, even if you started `claude` before opening clai-reopen.

**The epoch.** The restart point is the logon time on Windows (so Fast Startup doesn't confuse it),
boot time on macOS, and boot time plus the start of PID 1 on Linux/WSL (so `wsl --shutdown` or
`wsl -t` counts as a restart of that distro).

### Optional tracking hook

`clai-reopen hook install` (or **Settings… → Install** per environment) adds a `SessionStart` +
`SessionEnd` hook to each environment's `~/.claude/settings.json`. The hook is a one-liner that writes
the hook's JSON input to `~/.clai-reopen/events/`. It does not call clai-reopen, so the app
doesn't need to be installed inside WSL distros.
- Windows: PowerShell. Linux/macOS/WSL: `sh`.
- A timestamped backup of settings.json is made first, and `hook uninstall` removes exactly what was added.
- Claude Code only runs hooks in folders you have trusted.

## WSL details

When run on Windows, clai-reopen:
- lists distros from the registry. `docker-desktop*`, `rancher-desktop*` and `podman-machine*` are
  excluded; see `wsl.exclude` in the config;
- reads each distro's `/root/.claude` and `/home/*/.claude` over `\\wsl.localhost\<distro>`. Reading a
  stopped distro starts it. Distros found without Claude are not started again for 7 days;
- checks liveness with one `wsl.exe -d <distro> -u root -e sh -s` probe per running distro;
- checks whether Codex and Antigravity sessions are live by testing their lock files inside the distro;
- reopens a WSL session as
  `wsl.exe -d <distro> -u <user> --cd <cwd> -e <login shell> -l -i -c "claude --resume <id> || true && exec <shell> -l"`
  in a Windows Terminal tab. Codex and Antigravity work the same way, with `codex resume <id>` and
  `agy --conversation <id>`.
- calls each CLI by its Linux path (for example `~/.local/bin/codex`). WSL appends the Windows PATH, so a
  bare `codex` in a distro without its own copy would start the Windows one.

### Running it from inside a Claude session

You can run clai-reopen from a terminal that a Claude session started, for example with
`! clai-reopen open`. Claude Code marks its child processes with environment variables such as
`CLAUDECODE` and `CLAUDE_CODE_CHILD_SESSION`, and a `claude` that inherits them stops saving its
transcript. clai-reopen removes exactly those per-session markers before opening terminals, so
reopened sessions behave normally. Your own settings such as `CLAUDE_CODE_USE_BEDROCK` are kept.

## Configuration

`clai-reopen doctor` prints where the config lives: `%APPDATA%\clai-reopen\config.json`,
`~/.config/clai-reopen/config.json`, or `~/Library/Application Support/clai-reopen/config.json`.
Useful keys:

```json
{
  "lookback_hours": 12,
  "keep_shell_open": true,
  "agent_resident": true,
  "terminal": {
    "windows": "auto",          "windows_shell": "auto",
    "linux": "auto",            "macos": "auto",
    "template": null
  },
  "wsl": { "enabled": true, "exclude": ["docker-desktop*"] },
  "extra_claude_dirs": []
}
```

`terminal.template` is an argv list for any other terminal. Placeholders: `{cwd}`, `{cmd}`, `{title}`,
`{shell}`, `{session_id}`. For example: `["kitty", "--directory", "{cwd}", "sh", "-c", "{cmd}"]`.

## Privacy

Everything stays on your machine. clai-reopen reads only metadata from transcripts: cwd, branch,
title and last prompt. It never logs prompt text. Its own state is a JSON file of session ids, folders
and timestamps.

## Limitations

- The resumed session starts with default flags. `--model`, permission mode and `--add-dir` from the
  original command line are not restored yet.
- Claude Code's registry and transcript formats are internal and change between versions, so parsing
  is defensive. If something looks off, `clai-reopen doctor` and `list -v` show what was read.
- Background sessions (`claude --bg`) are out of scope; Claude Code has `claude respawn` for those.
- macOS launchers are covered by unit tests only.

## Development

```sh
uv venv && uv pip install -e ".[dev]"
.venv/bin/pytest                       # unit tests
uvx ruff check src tests
python packaging/build.py              # PyInstaller one-file builds into dist/
```

The end-to-end test scripts live in `tests/e2e/`:
- `wsl/` creates a throwaway WSL distro, starts real sessions, kills them, then checks detection and reopening.
- `hyperv/` creates an Ubuntu desktop VM in Hyper-V for native Linux testing.

## License

MIT
