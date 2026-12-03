"""Put the CLIs' sign-ins on a throwaway macOS runner (CI only; values come from repository secrets).

  CLAUDE_CODE_OAUTH_TOKEN  preferred: a long-lived token from `claude setup-token`. It has no refresh token,
                           so CI can't invalidate the sign-in it came from. Set for later steps ($GITHUB_ENV)
                           and for apps launchd starts (Terminal.app, where sessions are reopened).
  CLAUDE_CREDENTIALS_JSON  fallback: ~/.claude/.credentials.json of a signed-in Claude Code (also stored in the
                           login keychain, where Claude Code looks on macOS). Its refresh token rotates: once
                           CI refreshes it, the copy it came from (and this secret) stop working.
  CODEX_AUTH_JSON          ~/.codex/auth.json of a signed-in Codex
  AGY_OAUTH_TOKEN          ~/.gemini/antigravity-cli/antigravity-oauth-token of a signed-in Antigravity

Never prints a value. Missing ones are skipped (that CLI's sessions then can't start).
"""

from __future__ import annotations

import getpass
import json
import os
import subprocess
from pathlib import Path

HOME = Path.home()
LINE_BREAKS = ("\r", "\n")


def write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def merge_json(path: Path, values: dict) -> None:
    data = json.loads(path.read_text()) if path.exists() else {}
    data.update(values)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))


def skip_claude_onboarding() -> None:
    # skip the first-run screens (theme, tips); the folder-trust prompt is answered by the test
    merge_json(HOME / ".claude.json", {"hasCompletedOnboarding": True, "theme": "dark",
                                       "lastOnboardingVersion": "9.9.9"})


def main() -> int:
    done = []
    token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "").strip()
    claude = os.environ.get("CLAUDE_CREDENTIALS_JSON", "").strip()
    if token:
        if any(ch in token for ch in LINE_BREAKS):
            raise SystemExit("CLAUDE_CODE_OAUTH_TOKEN must be a single line")
        github_env = os.environ.get("GITHUB_ENV")
        if github_env:
            with open(github_env, "a") as f:
                print(f"CLAUDE_CODE_OAUTH_TOKEN={token}", file=f)
        # (on the command line only on this throwaway runner, where nothing else runs)
        subprocess.run(["launchctl", "setenv", "CLAUDE_CODE_OAUTH_TOKEN", token], check=True, capture_output=True)
        skip_claude_onboarding()
        done.append("Claude (long-lived token)")
    elif claude:
        json.loads(claude)  # fail early on a broken secret (the error message holds no value)
        write_private(HOME / ".claude" / ".credentials.json", claude)
        r = subprocess.run(["security", "add-generic-password", "-U", "-A", "-a", getpass.getuser(),
                            "-s", "Claude Code-credentials", "-w", claude], capture_output=True)
        skip_claude_onboarding()
        done.append("Claude" + ("" if r.returncode == 0 else " (file only; keychain refused)"))
    codex = os.environ.get("CODEX_AUTH_JSON", "").strip()
    if codex:
        json.loads(codex)
        write_private(HOME / ".codex" / "auth.json", codex)
        cfg = HOME / ".codex" / "config.toml"
        if "cli_auth_credentials_store" not in (cfg.read_text() if cfg.exists() else ""):
            with open(cfg, "a") as f:
                print('cli_auth_credentials_store = "file"', file=f)
        done.append("Codex")
    agy = os.environ.get("AGY_OAUTH_TOKEN", "").strip()
    if agy:
        json.loads(agy)
        write_private(HOME / ".gemini" / "antigravity-cli" / "antigravity-oauth-token", agy)
        done.append("Antigravity")
    print("sign-ins restored:", ", ".join(done) or "none")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
