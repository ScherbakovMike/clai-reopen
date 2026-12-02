import datetime as dt
from pathlib import Path

from clai_reopen.gui.app import (
    day_bucket,
    join_labels,
    matches,
    pill_for,
    plural,
    restart_phrase,
    when_before_restart,
)
from clai_reopen.gui.sessionlist import project_name
from clai_reopen.model import (
    ST_CLOSED,
    ST_INTERRUPTED,
    ST_REOPENED,
    ST_RUNNING,
    TIER_A,
    TIER_B,
    TIER_C,
    Candidate,
    Env,
)

ENV = Env("win:x", "windows", "Windows", Path("."), Path("."))


def cand(**kw):
    base = dict(env=ENV, session_id="0f5b9d6e-1111-4c4c-9a9a-123456789abc", state=ST_INTERRUPTED)
    base.update(kw)
    return Candidate(**base)


def test_pill_labels():
    assert pill_for(cand(tier=TIER_A, status_at_end="busy"))[:2] == ("working", "Was working")
    assert pill_for(cand(tier=TIER_A))[:2] == ("open", "Was open")
    assert pill_for(cand(tier=TIER_B))[2] == "Likely"
    assert pill_for(cand(tier=TIER_C))[1] == "Recently active"
    assert pill_for(cand(state=ST_RUNNING))[1] == "Running now"
    assert pill_for(cand(state=ST_REOPENED))[0] == "reopened"
    assert pill_for(cand(state=ST_CLOSED))[1] == "Ended"


def test_when_before_restart():
    end = 10_000_000
    assert when_before_restart(end - 4 * 60_000, end) == "4 min before restart"
    assert when_before_restart(end - 30_000, end) == "just before restart"
    assert when_before_restart(end - 2 * 3_600_000, end) == "2 h before restart"


def test_day_bucket_and_restart_phrase():
    now = dt.datetime(2026, 12, 2, 15, 0).timestamp() * 1000
    assert day_bucket(int(now - 3_600_000), int(now)) == "Today"
    assert day_bucket(int(now - 24 * 3_600_000), int(now)) == "Yesterday"
    assert day_bucket(int(now - 3 * 24 * 3_600_000), int(now)) == "Earlier this week"
    assert restart_phrase(int(dt.datetime(2026, 12, 2, 9, 12).timestamp() * 1000), int(now)) == "today at 09:12"
    assert restart_phrase(int(dt.datetime(2026, 11, 28, 9, 5).timestamp() * 1000), int(now)) == "on 28 Nov at 09:05"


def test_matches_all_words_across_fields():
    c = cand(title="Fix failing CI", cwd="/home/sam/src/mobile-app", last_prompt="Lint fails on GraphQL",
             git_branch="main")
    assert matches(c, "")
    assert matches(c, "mobile graphql")
    assert matches(c, "0f5b9d6e")  # session id prefix
    assert not matches(c, "api-server")


def test_text_helpers():
    assert join_labels(["Windows"]) == "Windows"
    assert join_labels(["Windows", "WSL · Ubuntu", "Windows"]) == "Windows and WSL · Ubuntu"
    assert plural(1, "session") == "1 session" and plural(3, "session") == "3 sessions"
    assert project_name("C:\\code\\billing-service\\") == "billing-service"
    assert project_name("/home/sam/src/api-server") == "api-server"
