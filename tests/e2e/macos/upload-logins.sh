#!/bin/bash
# Copy the CLIs' sign-ins from the WSL test distro into this repository's GitHub secrets, for the manual
# macOS test with the real CLIs (gh workflow run ci.yml). Each file goes straight from the distro into
# `gh secret set`; nothing is printed. Run from the repo root on the Windows host (Git Bash):
#   bash tests/e2e/macos/upload-logins.sh [distro] [user]
# Remove them again with:  gh secret delete CLAUDE_CREDENTIALS_JSON   (and CODEX_AUTH_JSON, AGY_OAUTH_TOKEN)
set -uo pipefail
export MSYS_NO_PATHCONV=1
D="${1:-claude-reopen-test}"
U="${2:-tester}"
up() {
  # the file is read relative to the user's own $HOME inside the distro (/root for root)
  if wsl.exe -d "$D" -u "$U" -e sh -c 'cat "$HOME/$1"' sh "$2" | gh secret set "$1" >/dev/null; then
    echo "$1: set"
  else
    echo "$1: FAILED"
  fi
}
up CLAUDE_CREDENTIALS_JSON .claude/.credentials.json
up CODEX_AUTH_JSON .codex/auth.json
up AGY_OAUTH_TOKEN .gemini/antigravity-cli/antigravity-oauth-token
gh secret list
