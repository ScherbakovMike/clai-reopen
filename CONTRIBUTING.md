# Contributing to clai-reopen

Thanks for helping! Bug reports, ideas and pull requests are all welcome.

- **Found a bug?** [Open an issue](https://github.com/ScherbakovMike/clai-reopen/issues/new/choose) with
  your OS, how you installed clai-reopen, and the output of `clai-reopen doctor` and `clai-reopen list -v`
  (look it over first: it contains folder names and session titles).
- **Have an idea?** Open an issue before a large pull request, so we can agree on the approach.
- **Security problem?** Please don't open a public issue; see [SECURITY.md](SECURITY.md).

## Development setup

You need Python 3.10 or newer and [uv](https://docs.astral.sh/uv/) (or plain `pip`).

```sh
git clone https://github.com/ScherbakovMike/clai-reopen
cd clai-reopen
uv sync --extra dev               # .venv with pytest, ruff and pyright
uv run clai-reopen gui --demo     # the window with made-up sessions: safe to click around
uv run clai-reopen list -v        # the real thing, read-only
```

Without uv: `python -m venv .venv`, activate it, then `pip install -e ".[dev]"`.

## Checks

CI runs these on Windows, Linux and macOS with Python 3.10 and 3.13. Please run them before pushing:

```sh
uv run ruff check src tests tools
uv run pyright src                # strict about platforms: CI type-checks as each OS
uv run pytest                     # unit tests (a Tk smoke test needs a display; CI uses xvfb on Linux)
```

## Guidelines

- **Standard library only** at runtime. Dev tools may add dependencies.
- **Never lose or duplicate a session.** When the app can't tell whether a session is running, it must
  not offer a second copy. When evidence is a guess, it must not be recorded as a snapshot.
- **Privacy.** No network calls. Never write prompt text to the log; ids and outcomes are fine.
- **Cross-platform.** Code paths for Windows, WSL, Linux and macOS are all exercised in CI. Use
  `sys.platform` checks the type checker understands (`assert sys.platform == "win32"` before
  Windows-only imports).
- **Tests.** Every fix comes with a test that fails without it. The scoring tests in
  `tests/unit/test_scoring.py` and `test_detection_edge_cases.py` show how to build a fake restart.
- Keep lines at most 110 characters; `ruff` enforces the rest.

## Translations

The window, the tray menu, notifications and dialogs are translated; the command line stays in English.
English text is the message key, so the code reads as before:

```python
from clai_reopen.i18n import _, ngettext, pgettext

_("Rescan")
ngettext("Reopen {n} session", "Reopen {n} sessions", n).format(n=n)  # counts: always ngettext
pgettext("session state", "Open")  # the same English word meaning something else
```

- Put values in with `.format()` after the lookup, never in an f-string inside `_()`. Never assign to `_`
  in a function that calls `_()` (name a throwaway `_unused`).
- A `# i18n:` comment up to three lines above a call is shown to translators.
- Each language is `src/clai_reopen/i18n/<code>.json`. After adding or changing a message, run
  `python tools/i18n.py check`: it lists what each language is missing, placeholders that don't match,
  plural lists of the wrong length, and keys nothing uses any more. `python tools/i18n.py source OUT.json`
  writes every message with its notes, for a translator. `pytest tests/unit/test_i18n.py` fails until
  every language is complete.
- `CLAI_REOPEN_LANGUAGE=ja python tools/ui_shots.py OUT_DIR bars-light-medium settings-light` shows the
  window in one language (Windows), to check that the text fits.

## Project layout

| Path | What |
|---|---|
| `src/clai_reopen/cli.py` | Command line (`list`, `open`, `dismiss`, `agent`, `hook`, `autostart`, `doctor`) |
| `src/clai_reopen/tools/` | One module per CLI (Claude Code, Codex, Antigravity): where its sessions live, how to resume |
| `src/clai_reopen/sources/` | Environments: this machine, WSL distros, the Windows host seen from WSL |
| `src/clai_reopen/detect/` | Scanning, scoring into tiers, and the state store (snapshots, reopened, dismissed) |
| `src/clai_reopen/launch/` | Terminal launchers per OS (Windows Terminal, WSL, Linux terminals, tmux, macOS) |
| `src/clai_reopen/sysinfo/` | Boot time, process liveness, lock-file probes |
| `src/clai_reopen/gui/` | The Tkinter window (`--demo` shows made-up data) |
| `packaging/` | PyInstaller build, icons (`make_icons.py`), release notes footer |
| `tests/unit/` | Unit tests (pytest) |
| `tests/e2e/` | End-to-end tests with real CLIs (see below) |
| `src/clai_reopen/i18n/` | Translations of the window (one JSON file per language) and choosing the language |
| `tools/` | Developer tools: window screenshots for the docs, the translation check (`i18n.py`) |

## End-to-end tests

The tests in `tests/e2e/` start and kill real CLI sessions, so **run them only on test machines and
throwaway WSL distros**, never next to sessions you care about:

- `wsl/e2e_wsl.py` (on the Windows host): real Claude sessions on Windows and in a throwaway WSL
  distro (`setup-distro.sh`). It kills them, then checks detection and reopening. `--agents` adds Codex
  and Antigravity sessions in the distro (`install-agents.sh`; sign in once); `--with-hook` adds the
  tracking hook.
- `agents/e2e_agents.py`: Codex and Antigravity on the Windows host. Needs `pywinpty`.
- `hyperv/`: `New-TestVM.ps1` creates an Ubuntu desktop VM in Hyper-V; `e2e_vm.py` restarts it (hard
  or graceful) and checks the startup window and the reopen. `distro_vm.py` creates Fedora (GNOME on
  Wayland), Debian (Xfce) and openSUSE Leap (KDE Plasma) VMs from their cloud images, and
  `e2e_desktops.py VM STEP` tests the `.deb` and `.rpm` packages in any of them, through the VM's own
  screen, keyboard and mouse (`console.py`): install, start from the app launcher, the tray, a power
  cut with startup at sign-in, the reopen, the update from inside the app, and removal. Put two package
  versions in `hyperv/out/pkgs/A` and `B` first (CI's `linux-update-packages` artifact, or
  `update/two_versions.py`). Run `e2e_desktops.py` without arguments for the steps.
- `macos/e2e_macos.py`: runs on GitHub's macOS runners with stand-in CLIs on every push. With `--real`
  it uses the real, signed-in CLIs; that run is started by hand (`gh workflow run ci.yml`) with
  sign-ins from repository secrets. It refuses to run outside CI unless given
  `--i-know-this-is-a-throwaway-mac`.
- `update/`: updates with built programs, against `fake_github.py`, a local stand-in for GitHub's
  release API. `two_versions.py --out e2e` builds and packages version A (this one) and B (the next
  patch version); `e2e_update.py` installs B over A the way a user's copy would (portable, `.deb`,
  `.rpm`) and checks the checksum refusal, the restart of a running watcher and the clean-up. CI runs it
  on Windows, Ubuntu, Fedora (in a container) and macOS; `windows/e2e_msi.py --assets` does the same
  through the installer. The portable kind is safe on your own machine: it uses its own state folder.

## Building the executables

```sh
uv run --python 3.12 --with pyinstaller python packaging/build.py   # into dist/ for the current OS
python packaging/package.py --out pkg                   # the release files, named for the version
python packaging/package.py --out pkg --linux-packages  # Linux: also the .deb and .rpm (dpkg-deb, rpmbuild)
uv run --with pillow python packaging/make_icons.py     # regenerate the icons
uv run python tools/ui_shots.py build/shots             # Windows: screenshots of the window in demo mode
```

## Releasing

1. Update `__version__` in `src/clai_reopen/__init__.py` (the only place the version is kept).
2. Add a `## [X.Y.Z]` section to [CHANGELOG.md](CHANGELOG.md); it becomes the release notes.
3. Commit, then tag and push: `git tag vX.Y.Z && git push origin vX.Y.Z`.

The `ci` workflow tests, builds Windows x64, Linux x64, macOS arm64 and macOS Intel, and publishes a
GitHub Release with the archives (`clai-reopen-X.Y.Z-<platform>.zip`, `.tar.gz` for Linux), the
Windows installer, the Linux `.deb` and `.rpm`, and `clai-reopen-X.Y.Z-SHA256SUMS.txt`. The README links
to the latest release page, so it needs no change. The app's updates look for exactly these file names
(`clai_reopen.update.asset_name`): don't rename them, or older versions can't update.

Build with a current PyInstaller and the Python CI uses (3.12): an old PyInstaller can leave out Tk's
files, and the program then fails at every start.

The Windows installer is built with `python packaging/build.py --msi` and needs WiX Toolset **5.0.2**
(`dotnet tool install --global wix --version 5.0.2`, then
`wix extension add --global WixToolset.UI.wixext/5.0.2`). WiX 6 and later come with a maintenance-fee
EULA, so the project stays on 5.0.2 (MS-RL). The `windows-e2e` job installs, updates (through the app),
repairs and uninstalls two builds on a clean runner; a release waits for it and for the other update
tests. Never change the MSI's `UpgradeCode`:
a new version would then install next to the old one instead of replacing it.

Builds from a branch (run artifacts, not releases) report `X.Y.Z+dev.<commit>` in `--version` and in
Settings, so they can't be mistaken for the release they follow.
