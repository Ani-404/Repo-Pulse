import asyncio
import json
import math
from datetime import datetime, timedelta, timezone

import pytest

from backend.forecast import ARTIFACTS, ScoreMonitor, artifact, forecast, score, tree_effects, wilson
from backend.services import LookupFailure, RepoPulse


def test_repeated_feature_paths_have_exact_additive_effects():
    # Left subtree tests x again. On the right, y sets the leaf.
    tree = [[10, 0, 2, False, 1, 4], [6, 0, 1, False, 2, 3], [2, 1], [4, 4],
            [4, 1, 1, True, 5, 6], [1, 3], [3, 7]]
    effects = [0., 0.]
    actual = tree_effects(tree, [3, None], effects)
    empty, x, y, both = 4.2, 6, 3, 3
    assert actual == both
    assert effects == pytest.approx([(x-empty + both-y)/2, (y-empty + both-x)/2])
    assert empty + sum(effects) == pytest.approx(actual)


def test_export_and_replay_consistency():
    model = artifact("reply_model.json")
    sample = artifact("replays.json")["fastapi/fastapi"]
    p, effects = score(model, sample["inputs"])

    def expectation(tree, index=0):
        node = tree[index]
        if len(node) == 2:
            return node[1]
        return sum(tree[i][0] * expectation(tree, i) for i in node[-2:]) / node[0]

    baseline = model["base"] + sum(expectation(t) for t in model["trees"])
    assert math.log(p / (1-p)) == pytest.approx(model["slope"] * baseline + model["offset"] + sum(effects.values()))
    demo = json.loads((ARTIFACTS.parent / "static/examples.json").read_text(encoding="utf-8"))
    assert set(artifact("replays.json")) == {row["repo"].lower() for row in demo["compare"]}
    for row in demo["compare"]:
        # Frozen examples preserve the historical model even after a new release.
        assert row["reply"]["replay_pr"] and row["reply"]["as_of"] < "2025-06-01"


def test_small_or_incomplete_history_abstains():
    for total, known in [(4, 4), (10, 7)]:
        assert "probability" not in forecast(
            dict(prior_prs=total, prior_labeled=known, prior_replied=3), "2025-05-01")
    assert wilson(0, 5)[0] == 0 and wilson(5, 5)[1] == 1


def test_monitor_only_counts_live_predictions(caplog):
    monitor = ScoreMonitor()
    monitor.observe({"probability": .4, "replay_pr": 123})
    monitor.observe({"reason": "unavailable"})
    for _ in range(99):
        monitor.observe({"probability": 1.0})
    assert sum(monitor.bins) == 99
    monitor.observe({"probability": .99})
    assert "reply_score_drift n=100" in caplog.text
    assert sum(monitor.bins) == 0


def test_live_timelines_use_team_evidence_and_ignore_bots(monkeypatch):
    monkeypatch.setattr("backend.services.github_token", lambda: None)
    now = datetime.now(timezone.utc)
    opened = now - timedelta(days=14)
    user = lambda name: {"type": "User", "login": name}
    pulls = [dict(number=i, user=user("outside"), author_association="NONE", state="open",
                  created_at=opened.isoformat()) for i in range(6)]
    review = dict(event="reviewed", user=user("dev"), author_association="MEMBER",
                  submitted_at=(opened + timedelta(days=7)).isoformat())
    comment = dict(event="commented", user=user("owner"), author_association="OWNER",
                   created_at=(opened + timedelta(hours=6)).isoformat())
    threads = [[review], [comment], [{**comment, "user": user("outside")}],
               [{**comment, "user": user("app[bot]")}],
               [{**review, "submitted_at": now.isoformat()}], []]
    service = RepoPulse(None)

    async def read(url, **params):
        return pulls if url.endswith("/pulls") else threads[int(url.split("/")[-2])]

    monkeypatch.setattr(service, "_read", read)
    result = asyncio.run(service._forecast("org/repo"))
    assert result["checked"] == 6 and result["replies"] == 2
    assert result["replay_pr"] is None and 0 < result["probability"] < 1
    threads[0] = [review] * 100
    assert asyncio.run(service._forecast("org/repo")) == result
    service.forecasts.clear()
    with pytest.raises(LookupFailure):
        asyncio.run(service._forecast("org/repo"))
    pulls.extend(pulls * 17)
    unavailable = asyncio.run(service._forecast("fastapi/fastapi"))
    assert "probability" not in unavailable and "authenticated" in unavailable["reason"]
