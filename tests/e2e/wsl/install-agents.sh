#!/bin/bash
# Install the Codex and Antigravity CLIs for the test user with the vendors' official installers.
# Run inside the test distro as that user, e.g. from Windows:
#   wsl -d claude-reopen-test -u tester -e bash /mnt/f/Development/Private/claude_restore/tests/e2e/wsl/install-agents.sh
# Then log in once:  codex login   and   agy   (follow the sign-in link)
set -eu
export PATH="$HOME/.local/bin:$PATH"
if ! command -v codex >/dev/null 2>&1; then
  curl -fsSL https://chatgpt.com/codex/install.sh | sh
fi
if ! command -v agy >/dev/null 2>&1; then
  curl -fsSL https://antigravity.google/cli/install.sh | bash
fi
codex --version
agy --version
