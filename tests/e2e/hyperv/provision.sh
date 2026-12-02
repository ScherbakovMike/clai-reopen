#!/bin/bash
# Install clai-reopen (from a source tarball copied to ~/clai-reopen-src.tgz) into the test VM
# and enable its login autostart. Run as the desktop user (tester) over SSH.
set -eu
export PATH="$HOME/.local/bin:$PATH"
[ -d ~/clai-reopen-src ] && chmod -R u+rwX ~/clai-reopen-src
rm -rf ~/clai-reopen-src && mkdir -p ~/clai-reopen-src
tar --no-same-permissions -xzf ~/clai-reopen-src.tgz -C ~/clai-reopen-src
pipx install --force ~/clai-reopen-src >/dev/null
pipx ensurepath >/dev/null 2>&1 || true
clai-reopen --version
clai-reopen autostart enable
command -v claude && claude --version
echo PROVISIONED
