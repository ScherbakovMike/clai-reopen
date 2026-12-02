#!/bin/bash
# Install the Codex and Antigravity CLIs for the test user with the vendors' official installers.
# Run inside the test distro as that user, e.g. from Windows (Git Bash needs MSYS_NO_PATHCONV=1):
#   wsl -d claude-reopen-test -u tester -e bash /mnt/f/Development/Private/claude_restore/tests/e2e/wsl/install-agents.sh
# Then log in once:  codex login   and   agy   (follow the sign-in link)
set -eu
# WSL appends the Windows PATH (/mnt/c/...). Leave it out: the Windows npm shim of `codex` would look
# like an installed Codex, and the installer must never see (or offer to uninstall) Windows copies.
PATH="$HOME/.local/bin:$(printf '%s' "$PATH" | tr ':' '\n' | grep -v '^/mnt/' | paste -sd: -)"
export PATH CODEX_NON_INTERACTIVE=1
if ! command -v codex >/dev/null 2>&1; then
  curl -fsSL https://chatgpt.com/codex/install.sh | sh
fi
if ! command -v agy >/dev/null 2>&1; then
  curl -fsSL https://antigravity.google/cli/install.sh | bash
fi
command -v codex agy
codex --version
agy --version
