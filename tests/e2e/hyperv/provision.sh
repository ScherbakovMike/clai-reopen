#!/bin/bash
# Install claude-reopen (from a source tarball copied to ~/claude-reopen-src.tgz) into the test VM
# and enable its login autostart. Run as the desktop user (tester) over SSH.
set -eu
export PATH="$HOME/.local/bin:$PATH"
[ -d ~/claude-reopen-src ] && chmod -R u+rwX ~/claude-reopen-src
rm -rf ~/claude-reopen-src && mkdir -p ~/claude-reopen-src
tar --no-same-permissions -xzf ~/claude-reopen-src.tgz -C ~/claude-reopen-src
pipx install --force ~/claude-reopen-src >/dev/null
pipx ensurepath >/dev/null 2>&1 || true
claude-reopen --version
claude-reopen autostart enable
command -v claude && claude --version
echo PROVISIONED
