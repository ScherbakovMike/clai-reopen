
---

### Which file do I need?

| Platform | File |
|---|---|
| Windows 10 / 11, x64 | `clai-reopen-{v}-windows-x64.msi`: the installer (for your user, no admin rights; a newer `.msi` updates it) |
| Windows 10 / 11, x64 | `clai-reopen-{v}-windows-x64.zip`: `clai-reopen-gui.exe` (the app), `clai-reopen.exe` (command line) |
| macOS, Apple silicon | `clai-reopen-{v}-macos-arm64.zip`: `clai-reopen.app`, `clai-reopen` (command line) |
| macOS, Intel | `clai-reopen-{v}-macos-x64.zip`: `clai-reopen.app`, `clai-reopen` (command line) |
| Linux x64: Debian, Ubuntu | `clai-reopen-{v}-linux-x64.deb`: `sudo apt install ./clai-reopen-{v}-linux-x64.deb` |
| Linux x64: Fedora, openSUSE | `clai-reopen-{v}-linux-x64.rpm`: `sudo dnf install ./clai-reopen-{v}-linux-x64.rpm` |
| Linux x64: any (glibc 2.35+) | `clai-reopen-{v}-linux-x64.tar.gz`: `clai-reopen` (app and command line) |

Check a download against `clai-reopen-{v}-SHA256SUMS.txt`: `sha256sum -c clai-reopen-{v}-SHA256SUMS.txt --ignore-missing`
(Linux), `shasum -a 256 -c clai-reopen-{v}-SHA256SUMS.txt --ignore-missing` (macOS), or `Get-FileHash <file> -Algorithm SHA256`
(Windows PowerShell).

Each file also carries a build provenance attestation, which proves that GitHub Actions built it from
this release's tag: `gh attestation verify <file> -R ScherbakovMike/clai-reopen`.

The executables and the installer are not code-signed yet. **Windows:** if SmartScreen appears, click **More info → Run
anyway**. **macOS:** Control-click the app and choose **Open** the first time (macOS 15+: System Settings →
Privacy & Security → **Open Anyway**), or run `xattr -dr com.apple.quarantine clai-reopen.app clai-reopen`.

To update: from version 0.3.0 on, clai-reopen offers new versions itself and installs them with one
click. By hand: run the newer `.msi`, install the newer package, or unzip over the previous version (the
folder inside is always `clai-reopen`).

Start it, click **Turn on** to start it at sign-in, and after the next restart it offers to reopen
what was open. See the [README](https://github.com/ScherbakovMike/clai-reopen#readme) for details.
