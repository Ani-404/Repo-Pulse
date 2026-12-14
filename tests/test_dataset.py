from collections import Counter

import pytest

from ml.dataset import (
    BANDS, DAY, END, HISTORY, PILOT, START, WEEK, examples, select_repos,
)

OPEN = "PullRequestEvent"
REVIEW = "PullRequestReviewEvent"
COMMENT = "IssueCommentEvent"
T = START + HISTORY


def test_selection_reserves_owners_in_every_activity_band():
    pool = [("FASTAPI/other", 1), ("invalid/with'quote", 1)]
    for index in range(6):
        for band in range(1, 5):
            pool.append((f"org-{band}-{index}/project", band))
            pool.append((f"ORG-{band}-{index}/other", band))
    roster = select_repos(pool, per_band=5)
    assert len(roster) == len(PILOT) + 20
    assert "FASTAPI/other" not in roster and "invalid/with'quote" not in roster
    assert Counter(band for band, split in roster.values() if split == "holdout") == dict.fromkeys(BANDS, 1)
    owners = [name.split("/")[0].lower() for name in roster if name not in PILOT]
    assert len(set(owners)) == len(owners)


def test_incomplete_cohort_is_not_published():
    with pytest.raises(ValueError, match="Insufficient"):
        select_repos([("one/repo", 1)], per_band=1)


def test_response_window_and_external_authors():
    events = [
        (T, OPEN, 1, "a", "CONTRIBUTOR"),
        (T, OPEN, 2, "b", "NONE"),
        (T, OPEN, 3, "team", "MEMBER"),
        (T, OPEN, 4, "auto[bot]", "NONE"),
        (T + 1, REVIEW, 1, "a", "MEMBER"),  # self
        (T + 2, REVIEW, 1, "ci[bot]", "MEMBER"),
        (T + 3, REVIEW, 1, "bors", "MEMBER"),
        (T + 4, COMMENT, 1, "cliautomation", "NONE"),
        (T + WEEK, REVIEW, 2, "team", "OWNER"),
        (T + WEEK + 1, REVIEW, 1, "team", "OWNER"),
        (END - WEEK, OPEN, 5, "c", "NONE"),  # right-censored
    ]
    rows = list(examples("a/b", events))
    assert [(r["pr"], r["evidence"]) for r in rows] == [(1, "none"), (2, "review")]


def test_comment_requires_independent_role_evidence():
    events = [
        (T, OPEN, 1, "a", "NONE"),
        (T, OPEN, 2, "b", "NONE"),
        (T, OPEN, 3, "c", "NONE"),
        (T + 1, COMMENT, 1, "pat", "OWNER"),  # thread role cannot be trusted
        (T + 2, COMMENT, 2, "pat", "NONE"),
        (T + 3, REVIEW, 2, "pat", "COLLABORATOR"),
        (T + 4, COMMENT, 3, "pat", "NONE"),
    ]
    rows = list(examples("a/b", events))
    assert [r["evidence"] for r in rows] == ["unknown", "review", "comment"]
    assert [r["team_reply_7d"] for r in rows] == [None, 1, 1]


def test_history_has_no_unfinished_windows_or_future_outcomes():
    events = [
        (START, OPEN, 1, "a", "NONE"),  # expired
        (T - 20 * DAY, OPEN, 2, "b", "NONE"),
        (T - 19 * DAY, REVIEW, 2, "pat", "MEMBER"),
        (T - 15 * DAY, OPEN, 3, "c", "CONTRIBUTOR"),
        (T - 14 * DAY, COMMENT, 3, "new", "NONE"),
        (T - DAY, OPEN, 4, "d", "NONE"),
        (T + 1, OPEN, 5, "e", "NONE"),
        (T + 2, REVIEW, 4, "pat", "MEMBER"),
    ]
    row, = examples("a/b", events)
    assert row["pr"] == 5
    assert (row["prior_prs"], row["prior_labeled"], row["prior_replied"]) == (2, 1, 1)
    assert row["reply_rate_30d"] == 1
    assert row["responders_30d"] == 1
    assert row["awaiting_reply_30d"] == 2


def test_simultaneous_events_and_future_changes_cannot_leak():
    events = [
        (T - DAY, OPEN, 1, "a", "NONE"),
        (T, REVIEW, 1, "team", "MEMBER"),
        (T, OPEN, 2, "b", "NONE"),
        (T, OPEN, 3, "c", "NONE"),
        (T, "merged", 1, "team", "MEMBER"),
    ]
    first, second = examples("a/b", events)
    assert first["arrivals_7d"] == second["arrivals_7d"] == 1
    assert first["awaiting_reply_30d"] == second["awaiting_reply_30d"] == 1
    assert first["responders_30d"] == 0
    assert first["merge_rate_90d"] is first["median_reply_hours_30d"] is None
    future = [(T + 1, REVIEW, 3, "team", "MEMBER"), (T + 2, "closed", 2, "ci[bot]", "NONE")]
    updated = list(examples("a/b", events + future))[1]
    assert updated == {**second, "evidence": "review", "team_reply_7d": 1}


def test_workload_uses_first_replies_and_latest_known_status():
    events = [
        (T - 31 * DAY, OPEN, 1, "a", "NONE"),
        (T - 14 * DAY, OPEN, 2, "b", "NONE"),
        (T - 6 * DAY, REVIEW, 2, "pat", "MEMBER"),  # late, still counts for latency
        (T - 5 * DAY, REVIEW, 2, "sam", "OWNER"),  # second reply
        (T - 4 * DAY, "merged", 1, "ci[bot]", "NONE"),
        (T - 3 * DAY, OPEN, 3, "c", "NONE"),
        (T - 2 * DAY, COMMENT, 3, "sam", "NONE"),
        (T - DAY, "closed", 3, "ci[bot]", "NONE"),
        (T, OPEN, 4, "d", "NONE"),
        (T + 1, "reopened", 3, "c", "NONE"),
        (T + 2, OPEN, 5, "e", "NONE"),
    ]
    row, after = examples("a/b", events)
    assert row["arrivals_7d"] == 1 and row["weekly_volume_change"] == .5
    assert row["responders_30d"] == 2 and row["top_responder_share_30d"] == .5
    assert row["median_reply_hours_30d"] == 108 and row["hours_since_reply_30d"] == 48
    assert row["reply_rate_30d"] == 0
    assert row["merge_rate_90d"] == .5 and after["merge_rate_90d"] == 1
