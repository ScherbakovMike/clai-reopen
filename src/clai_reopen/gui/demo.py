"""Made-up sessions for `clai-reopen gui --demo` (screenshots, design review): no real data is read."""

from __future__ import annotations

from pathlib import Path

from clai_reopen.i18n import _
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
from clai_reopen.util import fmt_delta, fmt_time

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

    def cand(env, sid, tool, title, cwd, branch, prompt, ago_ms, state=ST_INTERRUPTED, tier=None, status="",
             reasons=None):
        return Candidate(env=env, session_id=sid, state=state, tier=tier, title=title, cwd=cwd, git_branch=branch,
                         last_prompt=prompt, last_active_ms=end - ago_ms if state != ST_RUNNING else now - ago_ms,
                         status_at_end=status, reasons=reasons or [], tool=tool)

    # the scan's own explanations, so the demo shows them in the window's language
    def listed(agent):
        return _("{agent} still listed it as running at the restart").format(agent=agent)

    snap = _("Seen open at {time}, just before the restart").format(time=fmt_time(end, now))
    w1 = cand(win, "8f0c6a51-58a1-4c0e-9d0b-6f1a2c3d4e01", "claude", "Fix flaky retry logic in payment webhooks",
              "C:\\code\\billing-service", "fix/webhook-retries",
              "Retry should back off exponentially and give up after five attempts", 4 * MIN, tier=TIER_A,
              status="busy", reasons=[listed("Claude"), snap])
    w2 = cand(win, "01a236be-f227-7bc0-99d8-dc107aec757f", "codex", "Add cursor pagination to the invoices API",
              "C:\\code\\billing-service", "feat/pagination", "Keep the old offset parameters working for one release",
              9 * MIN, tier=TIER_A, reasons=[listed("Codex")])
    w3 = cand(win, "8ef6aaed-d991-45a8-860e-ef16a9c4c9f1", "agy", "Redesign the onboarding screens",
              "C:\\code\\mobile-app", "design/onboarding", "Make the second step skippable and keep progress dots",
              22 * MIN, state=ST_CLOSED)
    w4 = cand(win, "1b7e2d90-3c4f-4a5b-8c6d-7e8f9a0b1c02", "claude", "Write the onboarding guide for new hires",
              "C:\\Users\\sam\\Documents\\handbook", "", "Add a section on getting VPN access on day one", 25 * MIN,
              tier=TIER_B, reasons=[_("Seen open at {time}").format(time=fmt_time(end - 30 * MIN, now))])
    w5 = cand(win, "01a1c0d5-5b1b-7883-aa56-88d7e518e833", "codex", "Investigate the memory leak in the export worker",
              "D:\\work\\engine", "main", "Profile a 10k-row export and compare heap snapshots", 2 * HOUR,
              state=ST_CLOSED)
    w6 = cand(win, "3d9a4fb2-5e6b-4c7d-8e8f-9a0b1c2d3e04", "claude", "Speed up the CI cache for Rust builds",
              "D:\\work\\engine", "build/sccache", "Try sccache with the GitHub Actions cache backend", 12 * MIN,
              state=ST_RUNNING, tier=TIER_A, reasons=[snap])
    u1 = cand(wsl, "4e0b5ac3-6f7c-4d8e-9f0a-0b1c2d3e4f05", "claude", "Fix failing CI", "/home/sam/src/api-server",
              "ci/node-22", "The integration job times out on the auth tests — find out why", 2 * MIN,
              tier=TIER_A, status="busy", reasons=[listed("Claude"), snap])
    u2 = cand(wsl, "f019db7c-abe3-4b42-8392-3d5c6bbcce6d", "agy", "Draft the Q3 architecture review",
              "/home/sam/docs/arch-notes", "", "Compare the event bus options and recommend one", 31 * MIN,
              tier=TIER_A, reasons=[snap])
    u3 = cand(wsl, "6a2d7ce5-8b9e-4f0a-9b2c-2d3e4f5a6b07", "claude", "Explain the auth middleware",
              "/home/sam/src/api-server", "main", "Walk me through how refresh tokens are rotated", 3 * HOUR,
              tier=TIER_C, reasons=[_("Last active {time}, {delta} before the restart").format(
                  time=fmt_time(end - 3 * HOUR, now), delta=fmt_delta(3 * HOUR))])

    def ended(env, sid, tool, title, cwd, branch, prompt, ago):
        return Candidate(env=env, session_id=sid, state=ST_CLOSED, title=title, cwd=cwd, git_branch=branch,
                         last_prompt=prompt, last_active_ms=now - ago, tool=tool)

    win_all = [w6, w1, w2, w3, w4, w5,
               ended(win, "7b3e8df6-9c0f-4a1b-8c3d-3e4f5a6b7c08", "claude", "Add CI badge and release notes",
                     "C:\\code\\billing-service", "main", "Generate release notes from the merged PRs since v2.3",
                     DAY + 3 * HOUR),
               ended(win, "8c4f9e07-0d1a-4b2c-9d4e-4f5a6b7c8d09", "agy", "Summarise the Q3 incident reports",
                     "C:\\Users\\sam\\Documents\\ops", "", "Group them by root cause and list the follow-ups",
                     3 * DAY)]
    wsl_all = [u1, u2, u3,
               ended(wsl, "9d5a0f18-1e2b-4c3d-8e5f-5a6b7c8d9e10", "codex", "Rewrite the release script in Python",
                     "/home/sam/src/infra", "tools/release-py", "Keep the dry-run flag and print the tag it would push",
                     DAY + 9 * HOUR)]
    tools = ["claude", "codex", "agy"]
    return [
        # w3 and w5 ended earlier: they are only under All sessions, so "Before restart" (and the README
        # screenshot) fits both the Windows and the WSL group
        EnvScan(env=win, epoch_ms=epoch, prev_epoch_end_ms=end, candidates=[w1, w2, w4, w6],
                sessions=win_all, claude_cmd="claude", tool_cmds={t: t for t in tools}, tools=tools),
        EnvScan(env=wsl, epoch_ms=epoch, prev_epoch_end_ms=end, candidates=[u1, u2, u3], sessions=wsl_all,
                claude_cmd="/home/sam/.local/bin/claude", tool_cmds={"claude": "/home/sam/.local/bin/claude",
                                                                     "codex": "codex", "agy": "agy"}, tools=tools),
    ]


def demo_backups() -> tuple[list, dict, str]:
    """Made-up backups for the Backups view: this PC (Windows and WSL) and a MacBook. Same shape as
    gui.backupview.load(): (machines, {(tool, id): local file time}, error)."""
    from clai_reopen.backup.engine import MachineBackups

    now = now_ms()

    def entry(env_id, env_label, kind, tool, sid, title, cwd, branch, ago, at_ago, size, versions=1):
        vs = [{"file": f"sessions/x/{tool}/{sid}/v{i}.zip", "at_ms": now - at_ago - i * DAY, "size": size,
               "main": {"mtime_ms": now - ago}} for i in range(versions)]
        return {"tool": tool, "env_id": env_id, "env_label": env_label, "env_kind": kind, "session_id": sid,
                "title": title, "cwd": cwd, "git_branch": branch, "last_active_ms": now - ago, "versions": vs,
                "machine_id": ""}

    pc = [entry("win", "Windows", "windows", "claude", "8f0c6a51-58a1-4c0e-9d0b-6f1a2c3d4e01",
                "Fix flaky retry logic in payment webhooks", "C:\\code\\billing-service", "fix/webhook-retries",
                50 * MIN, 40 * MIN, 2_400_000, 3),
          entry("win", "Windows", "windows", "codex", "01a236be-f227-7bc0-99d8-dc107aec757f",
                "Add cursor pagination to the invoices API", "C:\\code\\billing-service", "feat/pagination",
                56 * MIN, 40 * MIN, 610_000, 2),
          entry("win", "Windows", "windows", "agy", "8ef6aaed-d991-45a8-860e-ef16a9c4c9f1",
                "Redesign the onboarding screens", "C:\\code\\mobile-app", "design/onboarding", 69 * MIN,
                40 * MIN, 5_800_000),
          entry("wsl:Ubuntu:sam", "WSL · Ubuntu", "wsl", "claude", "4e0b5ac3-6f7c-4d8e-9f0a-0b1c2d3e4f05",
                "Fix failing CI", "/home/sam/src/api-server", "ci/node-22", 49 * MIN, 40 * MIN, 1_300_000, 4)]
    mac = [entry("mac", "macOS", "mac", "claude", "9a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d",
                 "Port the CLI installer to Homebrew", "/Users/sam/code/tooling", "brew-formula", 2 * DAY,
                 2 * DAY - HOUR, 940_000, 2),
           entry("mac", "macOS", "mac", "codex", "01a3f0e1-1c2d-7e3f-8a4b-5c6d7e8f9a0b",
                 "Review the release notes for 2.4", "/Users/sam/code/app", "release/2.4", 3 * DAY, 3 * DAY,
                 320_000),
           entry("mac", "macOS", "mac", "claude", "b7c8d9e0-f1a2-4b3c-8d4e-5f6a7b8c9d0e",
                 "Explain the auth middleware", "/Users/sam/src/api-server", "main", 6 * DAY, 6 * DAY, 780_000)]
    pc[1]["source_ms"] = now - 70 * MIN  # the Codex session has been used since its backup
    for e in pc:
        e["machine_id"] = "sam-pc-1a2b3c4d"
    for e in mac:
        e["machine_id"] = "sams-macbook-5e6f7a8b"
    machines = [MachineBackups("sam-pc-1a2b3c4d", {"name": "SAM-PC"}, True, False, pc),
                MachineBackups("sams-macbook-5e6f7a8b", {"name": "Sam's MacBook"}, False, False, mac)]
    # here on this PC: the Windows ones (one changed since), not the agy one or the Mac's
    local = {("claude", pc[0]["session_id"]): now - 50 * MIN, ("codex", pc[1]["session_id"]): now - 3 * HOUR,
             ("claude", pc[3]["session_id"]): now - 49 * MIN}
    return machines, local, ""
