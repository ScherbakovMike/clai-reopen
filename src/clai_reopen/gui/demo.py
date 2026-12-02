"""Made-up sessions for `clai-reopen gui --demo` (screenshots, design review): no real data is read."""

from __future__ import annotations

from pathlib import Path

from clai_reopen.model import (
    ST_CLOSED,
    ST_INTERRUPTED,
    ST_RUNNING,
    TIER_A,
    TIER_B,
    TIER_C,
    Candidate,
    Env,
    EnvScan,
    now_ms,
)

MIN = 60_000
HOUR = 60 * MIN
DAY = 24 * HOUR


def demo_scans() -> list[EnvScan]:
    now = now_ms()
    epoch = now - 47 * MIN  # "restarted 47 min ago"
    end = epoch - 2 * MIN
    win = Env("win:demo", "windows", "Windows", Path("C:/Users/sam/.claude"), Path("C:/Users/sam"),
              "C:\\Users\\sam")
    wsl = Env("wsl:Ubuntu:sam", "wsl", "WSL · Ubuntu", Path("//wsl/Ubuntu/home/sam/.claude"),
              Path("//wsl/Ubuntu/home/sam"), "/home/sam", distro="Ubuntu", user="sam", login_shell="/bin/bash")

    def cand(env, sid, title, cwd, branch, prompt, ago_ms, state=ST_INTERRUPTED, tier=None, status="", reasons=None):
        return Candidate(env=env, session_id=sid, state=state, tier=tier, title=title, cwd=cwd, git_branch=branch,
                         last_prompt=prompt, last_active_ms=end - ago_ms if state != ST_RUNNING else now - ago_ms,
                         status_at_end=status, reasons=reasons or [])

    reg = "Claude still listed it as running at the restart"
    snap = "Seen open just before the restart"
    w1 = cand(win, "8f0c6a51-58a1-4c0e-9d0b-6f1a2c3d4e01", "Fix flaky retry logic in payment webhooks",
              "C:\\code\\billing-service", "fix/webhook-retries",
              "Retry should back off exponentially and give up after five attempts", 4 * MIN, tier=TIER_A,
              status="busy", reasons=[reg, snap])
    w2 = cand(win, "1b7e2d90-3c4f-4a5b-8c6d-7e8f9a0b1c02", "Write the onboarding guide for new hires",
              "C:\\Users\\sam\\Documents\\handbook", "", "Add a section on getting VPN access on day one", 25 * MIN,
              tier=TIER_A, reasons=[reg])
    w3 = cand(win, "2c8f3ea1-4d5a-4b6c-9d7e-8f9a0b1c2d03", "Migrate charts to the new design tokens",
              "C:\\code\\web-dashboard", "main", "Now do the same for the area and bar charts", HOUR,
              tier=TIER_B, reasons=["Seen open an hour before the restart"])
    w4 = cand(win, "3d9a4fb2-5e6b-4c7d-8e8f-9a0b1c2d3e04", "Speed up the CI cache for Rust builds",
              "D:\\work\\engine", "build/sccache", "Try sccache with the GitHub Actions cache backend", 12 * MIN,
              state=ST_RUNNING, tier=TIER_A, reasons=[snap])
    u1 = cand(wsl, "4e0b5ac3-6f7c-4d8e-9f0a-0b1c2d3e4f05", "Fix failing CI", "/home/sam/src/api-server",
              "ci/node-22", "The integration job times out on the auth tests — find out why", 2 * MIN,
              tier=TIER_A, status="busy", reasons=[reg, snap])
    u2 = cand(wsl, "5f1c6bd4-7a8d-4e9f-8a1b-1c2d3e4f5a06", "Fix failing CI", "/home/sam/src/mobile-app", "main",
              "Lint fails on the generated GraphQL types, exclude them", 38 * MIN, tier=TIER_A, reasons=[reg])
    u3 = cand(wsl, "6a2d7ce5-8b9e-4f0a-9b2c-2d3e4f5a6b07", "Explain the auth middleware",
              "/home/sam/src/api-server", "main", "Walk me through how refresh tokens are rotated", 3 * HOUR,
              tier=TIER_C, reasons=["Last active 3 h before the restart"])

    def ended(env, sid, title, cwd, branch, prompt, ago):
        return Candidate(env=env, session_id=sid, state=ST_CLOSED, title=title, cwd=cwd, git_branch=branch,
                         last_prompt=prompt, last_active_ms=now - ago)

    win_all = [w4, w1, w2, w3,
               ended(win, "7b3e8df6-9c0f-4a1b-8c3d-3e4f5a6b7c08", "Add CI badge and release notes",
                     "C:\\code\\billing-service", "main", "Generate release notes from the merged PRs since v2.3",
                     DAY + 3 * HOUR),
               ended(win, "8c4f9e07-0d1a-4b2c-9d4e-4f5a6b7c8d09", "Summarise the Q3 incident reports",
                     "C:\\Users\\sam\\Documents\\ops", "", "Group them by root cause and list the follow-ups",
                     3 * DAY)]
    wsl_all = [u1, u2, u3,
               ended(wsl, "9d5a0f18-1e2b-4c3d-8e5f-5a6b7c8d9e10", "CircleCI to GitHub Actions migration",
                     "/home/sam/src/infra", "gha", "Port the deploy workflow and keep the manual approval step",
                     DAY + 9 * HOUR)]
    return [
        EnvScan(env=win, epoch_ms=epoch, prev_epoch_end_ms=end, candidates=[w1, w2, w3, w4], sessions=win_all,
                claude_cmd="claude"),
        EnvScan(env=wsl, epoch_ms=epoch, prev_epoch_end_ms=end, candidates=[u1, u2, u3], sessions=wsl_all,
                claude_cmd="/home/sam/.local/bin/claude"),
    ]
