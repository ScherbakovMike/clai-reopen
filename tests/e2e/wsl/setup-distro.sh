#!/bin/sh
# Prepare a fresh WSL distro for the claude-reopen end-to-end test. Run as root:
#   wsl -d claude-reopen-test -u root -e sh /mnt/<path>/setup-distro.sh [user]
set -eu
USER_NAME="${1:-tester}"

if ! id "$USER_NAME" >/dev/null 2>&1; then
  useradd -m -s /bin/bash "$USER_NAME"
  passwd -d "$USER_NAME" >/dev/null
  usermod -aG sudo "$USER_NAME" 2>/dev/null || true
  echo "$USER_NAME ALL=(ALL) NOPASSWD:ALL" > "/etc/sudoers.d/90-$USER_NAME"
fi

# Default user + keep systemd off (faster, closer to a stock WSL distro without systemd services).
cat > /etc/wsl.conf <<EOF
[user]
default=$USER_NAME
[boot]
systemd=false
EOF

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq tmux python3 python3-venv python3-tk curl ca-certificates jq >/dev/null

# Claude Code (native installer) for the test user.
if [ ! -x "/home/$USER_NAME/.local/bin/claude" ]; then
  su - "$USER_NAME" -c 'curl -fsSL https://claude.ai/install.sh | bash' >/dev/null
fi
su - "$USER_NAME" -c 'grep -q "local/bin" ~/.bashrc || echo "export PATH=\$HOME/.local/bin:\$PATH" >> ~/.bashrc'
echo "setup done: $(su - "$USER_NAME" -c '~/.local/bin/claude --version' 2>&1)"
